"""Source adapters: turn configured entries into RawItems.

Each adapter knows its wire format only — it never touches the database or
scoring. Adapters paginate within the entry, stop at an empty page / a page
entirely older than the lookback window / max_pages, and deduplicate by the
in-source item id. A list-fetch failure raises SourceFetchError (source-level
failure, cursor untouched); a single detail-fetch failure is recorded on the
item so the pipeline can reject just that item.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET

from .cleaning import html_to_text, parse_time_value
from .http import FetchError, Transport, decode_body

ADAPTERS = {}


def register(name):
    def deco(cls):
        ADAPTERS[name] = cls()
        return cls
    return deco


class SourceFetchError(RuntimeError):
    """List fetch failed after retries — source-level failure."""


@dataclass
class RawItem:
    source_key: str
    url: str | None
    title: str | None
    content: str | None            # None → caller must use detail_url
    raw_time: str | None
    time_precision: str            # full | date | none
    detail_url: str | None = None
    extra: dict = field(default_factory=dict)


@dataclass
class FetchOutcome:
    items: list[RawItem]
    pages_fetched: int = 0
    out_of_window: int = 0
    notes: list[str] = field(default_factory=list)


def _filter_window(items: list[RawItem], window_start: datetime | None,
                   tz: ZoneInfo | None) -> tuple[list[RawItem], int]:
    """Drop items whose parsed full time predates the lookback window.
    Date-only / missing times are kept (they cannot be window-filtered)."""
    if window_start is None:
        return items, 0
    kept, dropped = [], 0
    for it in items:
        dt, precision = parse_time_value(it.raw_time or "")
        if dt is not None and precision == "full":
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=tz or timezone.utc)
            if dt < window_start:
                dropped += 1
                continue
        kept.append(it)
    return kept, dropped


def _source_tz(source) -> ZoneInfo:
    return ZoneInfo(source.timezone)


def _build_url(entry: str, params: dict, extra: dict) -> str:
    merged = {k: str(v) for k, v in (params or {}).items()}
    merged.update({k: str(v) for k, v in extra.items()})
    return f"{entry}?{urlencode(merged)}" if merged else entry


def _stop_page(items: list[RawItem], window_start: datetime | None,
               tz: ZoneInfo | None) -> bool:
    """Stop pagination when every timed item on the page predates the window
    (date-only/missing times never count as 'older')."""
    if not items:
        return True
    if window_start is None:
        return False
    timed = []
    for it in items:
        dt, precision = parse_time_value(it.raw_time or "")
        if dt is not None and precision == "full":
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=tz or timezone.utc)
            timed.append(dt)
    if not timed:
        return False
    return all(dt < window_start for dt in timed)


def _list_json(resp_text: str) -> dict:
    try:
        return json.loads(resp_text)
    except json.JSONDecodeError as exc:
        raise SourceFetchError(f"response is not valid JSON: {exc}") from exc


@register("gov_policy")
class GovPolicyAdapter:
    """gov.cn policy-library search API (JSON). Fields verified live 2026-11-22:
    searchVO.listVO[] with id/title/puborg/pcode/pubtime(epoch ms)/pubtimeStr/
    summary/url. The summary is a truncated lede, NOT full text — with
    fetch_detail the detail page is fetched and the configured content
    container extracted; without it the item carries content=None and the
    pipeline rejects it as list_summary_only."""

    def fetch(self, source, transport: Transport, window_start: datetime | None,
              *, page_size: int, max_pages: int, run_cfg: dict) -> FetchOutcome:
        out: list[RawItem] = []
        seen: set[str] = set()
        pages = 0
        for page in range(1, max_pages + 1):
            url = _build_url(source.entry, source.params, {"p": page, "n": page_size})
            try:
                resp = transport.fetch(url)
            except FetchError as exc:
                raise SourceFetchError(f"list page {page}: {exc}") from exc
            pages += 1
            text, _, mojibake = decode_body(resp, mojibake_ratio=run_cfg.get("decode_mojibake_ratio", 0.02))
            if mojibake:
                raise SourceFetchError(f"list page {page}: response looks like mojibake")
            data = _list_json(text)
            records = ((data.get("searchVO") or {}).get("listVO")) or []
            if not records:
                break
            page_items: list[RawItem] = []
            for rec in records:
                key = str(rec.get("id") or "").strip()
                title = (rec.get("title") or "").strip()
                if not key or not title:
                    continue                  # unusable list entry, skip silently
                if key in seen:
                    continue
                seen.add(key)
                pubtime = rec.get("pubtime")
                if pubtime:
                    raw_time, precision = str(int(pubtime)), "full"
                elif rec.get("pubtimeStr"):
                    raw_time, precision = str(rec["pubtimeStr"]), "date"
                else:
                    raw_time, precision = None, "none"
                detail_url = (rec.get("url") or "").strip() or None
                page_items.append(RawItem(
                    source_key=key,
                    url=detail_url,
                    title=title,
                    content=None,
                    raw_time=raw_time,
                    time_precision=precision,
                    detail_url=detail_url,
                    extra={"puborg": (rec.get("puborg") or "").strip(),
                           "pcode": (rec.get("pcode") or "").strip(),
                           "summary": (rec.get("summary") or "").strip()},
                ))
            out.extend(page_items)
            if _stop_page(page_items, window_start, _source_tz(source)):
                break
        out, dropped = _filter_window(out, window_start, _source_tz(source))
        if source.fetch_detail:
            self._fetch_details(source, transport, out, run_cfg)
        return FetchOutcome(items=out, pages_fetched=pages, out_of_window=dropped)

    def _fetch_details(self, source, transport: Transport, items: list[RawItem],
                       run_cfg: dict) -> None:
        allowed_hosts = set(source.detail_allowed_hosts or [])
        for item in items:
            if not item.detail_url:
                item.extra["detail_error"] = "no detail url in list entry"
                continue
            host = re.match(r"https?://([^/]+)/", item.detail_url)
            if allowed_hosts and (not host or host.group(1) not in allowed_hosts):
                item.extra["detail_error"] = f"detail host not allowed: {item.detail_url}"
                continue
            try:
                resp = transport.fetch(item.detail_url)
            except FetchError as exc:
                item.extra["detail_error"] = f"detail fetch failed: {exc}"
                continue
            text, charset, mojibake = decode_body(resp, mojibake_ratio=run_cfg.get("decode_mojibake_ratio", 0.02))
            if mojibake:
                item.extra["detail_error"] = "detail page looks like mojibake"
                continue
            body = html_to_text(text, source.detail_content_selectors or None)
            if not body:
                item.extra["detail_error"] = "detail page content empty after extraction"
                continue
            item.content = body
            item.extra["detail_charset"] = charset


@register("sina_7x24")
class Sina7x24Adapter:
    """Sina finance 7x24 rolling bulletin (JSON). Verified live 2026-11-22:
    result.data.feed.list[] with id / rich_text (full text) / create_time
    ('YYYY-MM-DD HH:MM:SS', Beijing time without offset — localized via the
    trusted source timezone) / docurl. The bold-lead bracket prefix
    【…】 is used as the item title; items without one get the first sentence
    and a title_derived flag. Some mirrors provide only a 'date' field →
    precision 'date' (timestamp stays null downstream)."""

    def fetch(self, source, transport: Transport, window_start: datetime | None,
              *, page_size: int, max_pages: int, run_cfg: dict) -> FetchOutcome:
        out: list[RawItem] = []
        seen: set[str] = set()
        pages = 0
        for page in range(1, max_pages + 1):
            url = _build_url(source.entry, source.params, {"page": page})
            try:
                resp = transport.fetch(url)
            except FetchError as exc:
                raise SourceFetchError(f"list page {page}: {exc}") from exc
            pages += 1
            text, _, mojibake = decode_body(resp, mojibake_ratio=run_cfg.get("decode_mojibake_ratio", 0.02))
            if mojibake:
                raise SourceFetchError(f"list page {page}: response looks like mojibake")
            data = _list_json(text)
            feed = (((data.get("result") or {}).get("data") or {}).get("feed")) or {}
            records = feed.get("list") or []
            if not records:
                break
            page_items: list[RawItem] = []
            for rec in records:
                key = str(rec.get("id") or "").strip()
                rich = (rec.get("rich_text") or "").strip()
                if not key or not rich:
                    continue
                if key in seen:
                    continue
                seen.add(key)
                title, content, flags = self._split_title(rich)
                if rec.get("create_time"):
                    raw_time, precision = str(rec["create_time"]), "full"
                elif rec.get("date"):
                    raw_time, precision = str(rec["date"]), "date"
                    flags.append("source_date_only")
                else:
                    raw_time, precision = None, "none"
                    flags.append("time_missing")
                page_items.append(RawItem(
                    source_key=key,
                    url=(rec.get("docurl") or "").strip() or None,
                    title=title,
                    content=content,
                    raw_time=raw_time,
                    time_precision=precision,
                    detail_url=None,
                    extra={"flags": flags},
                ))
            out.extend(page_items)
            if _stop_page(page_items, window_start, _source_tz(source)):
                break
        out, dropped = _filter_window(out, window_start, _source_tz(source))
        return FetchOutcome(items=out, pages_fetched=pages, out_of_window=dropped)

    @staticmethod
    def _split_title(rich: str) -> tuple[str, str, list[str]]:
        flags: list[str] = []
        m = re.match(r"^\s*【([^】]+)】\s*(.*)$", rich, re.S)
        if m and m.group(1).strip():
            return m.group(1).strip(), m.group(2).strip() or rich.strip(), flags
        first_sentence = re.split(r"(?<=[。！？.!?)])", rich, maxsplit=1)[0]
        title = first_sentence.strip()[:50] or rich.strip()[:50]
        flags.append("title_derived_from_content")
        return title, rich.strip(), flags


@register("rss")
class RssAdapter:
    """Generic RSS 2.0 / Atom adapter (not enabled by default; extension path).
    pubDate/RFC822 → full precision; description used as content unless
    fetch_detail (then the link page is fetched like gov details)."""

    _NS = {
        "atom": "http://www.w3.org/2005/Atom",
        "dc": "http://purl.org/dc/elements/1.1/",
    }

    def fetch(self, source, transport: Transport, window_start: datetime | None,
              *, page_size: int, max_pages: int, run_cfg: dict) -> FetchOutcome:
        del page_size  # RSS has no pagination in the first version
        url = _build_url(source.entry, source.params, {})
        try:
            resp = transport.fetch(url)
        except FetchError as exc:
            raise SourceFetchError(f"feed fetch: {exc}") from exc
        text, _, mojibake = decode_body(resp, mojibake_ratio=run_cfg.get("decode_mojibake_ratio", 0.02))
        if mojibake:
            raise SourceFetchError("feed looks like mojibake")
        try:
            root = ET.fromstring(text)
        except ET.ParseError as exc:
            raise SourceFetchError(f"feed XML parse failed: {exc}") from exc
        items: list[RawItem] = []
        seen: set[str] = set()
        if root.tag == "rss" or root.tag == "channel":
            entries = root.findall(".//item")
        else:  # Atom
            entries = root.findall("atom:entry", self._NS)
        for entry in entries:
            title = (entry.findtext("title") or "").strip()
            link = (entry.findtext("link") or (entry.findtext("atom:link", namespaces=self._NS) or "")).strip()
            desc = (entry.findtext("description") or entry.findtext("atom:summary", namespaces=self._NS) or "").strip()
            guid = (entry.findtext("guid") or entry.findtext("atom:id", namespaces=self._NS) or link).strip()
            key = guid or link or title
            if not key or key in seen:
                continue
            seen.add(key)
            pub = (entry.findtext("pubDate") or entry.findtext("dc:date", namespaces=self._NS)
                   or entry.findtext("atom:updated", namespaces=self._NS) or "").strip()
            dt, precision = parse_time_value(pub)
            raw_time = pub if pub else None
            precision = precision if precision != "none" else "none"
            content = None
            if desc and not source.fetch_detail:
                content = html_to_text(desc)
            items.append(RawItem(
                source_key=key, url=link or None, title=title or None,
                content=content, raw_time=raw_time, time_precision=precision,
                detail_url=link or None,
                extra={"description_kept": bool(desc and content)},
            ))
        items, dropped = _filter_window(items, window_start, _source_tz(source))
        if source.fetch_detail:
            GovPolicyAdapter()._fetch_details(source, transport, items, run_cfg)
        return FetchOutcome(items=items, pages_fetched=1, out_of_window=dropped)


def run_adapter(source, transport: Transport, window_start: datetime | None,
                run_cfg: dict) -> FetchOutcome:
    adapter = ADAPTERS.get(source.adapter)
    if adapter is None:
        raise SourceFetchError(f"adapter '{source.adapter}' not registered")
    return adapter.fetch(
        source, transport, window_start,
        page_size=int(run_cfg.get("page_size", 20)),
        max_pages=int(run_cfg.get("max_pages_per_source", 3)),
        run_cfg=run_cfg,
    )
