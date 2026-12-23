"""Text cleaning and time normalization for the news module.

- HTML → plain text via html.parser (script/style skipped, block tags become
  paragraph breaks). When the source config supplies content-container
  selectors (e.g. gov.cn ``UCAP-CONTENT``), text is captured from inside the
  first matching container; whole-body text is the fallback. Line-level
  boilerplate (nav/ads/repeated footers) is dropped; original language,
  paragraphs, numbers, units and negations are preserved.
- Content rejection: missing title / missing content / unrecoverable mojibake
  raise ContentRejected with a reason recorded by the pipeline.
- Time normalization: offset-aware values pass through; naive values are
  localized ONLY when the source timezone is trusted (recorded as a flag);
  date-only / untrusted / unparseable → published=None with the raw value
  preserved. "Later than as_of" is handled by the pipeline as a future anomaly.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

_SKIP_TAGS = {"script", "style", "head", "noscript", "iframe", "svg", "form"}
_BLOCK_TAGS = {
    "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
    "section", "article", "blockquote", "table", "ul", "ol", "pre", "td", "th",
}

_BOILERPLATE_PATTERNS = [
    "版权所有", "【打印】", "【纠错】", "责任编辑", "相关链接", "扫一扫在手机打开",
    "返回顶部", "网站地图", "站点地图", "无障碍", "字号：", "大中小", "下载打印",
    "分享到", "CopyRight", "Copyright", "All Rights Reserved", "ICP备",
    "window.", "document.", "function(", "$(function", "jQuery", ".css", ".js",
    "京ICP", "政府网站找错", "使用不超过140字", "已结束", "两会热线",
]

# A line that repeats this many times across one document is a page footer.
_REPEAT_LINE_LIMIT = 5


class ContentRejected(ValueError):
    """Item cannot be delivered; `reason` is one of the recorded rejection codes."""

    def __init__(self, reason: str, detail: str):
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


@dataclass
class TimeResult:
    published: datetime | None      # aware datetime or None (unavailable)
    precision: str                  # full | date | none
    flags: list[str] = field(default_factory=list)
    raw_value: str | None = None    # original value, always preserved


class _TextExtractor(HTMLParser):
    """Collects text, skipping script/style, turning block tags into breaks."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag in _BLOCK_TAGS:
            self.parts.append("\n\n")

    def handle_startendtag(self, tag, attrs):
        if tag in _BLOCK_TAGS:
            self.parts.append("\n\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if tag in _BLOCK_TAGS:
            self.parts.append("\n\n")

    def handle_data(self, data):
        if self._skip_depth == 0:
            self.parts.append(data)


_SELECTOR_PREFIX_RE = re.compile(r'^(?:id|class|rel|itemprop)\s*=\s*"?([^"]+)"?$')


def _normalize_selector(selector: str) -> str:
    """'id="UCAP-CONTENT"' → 'UCAP-CONTENT'; 'pages_content' → 'pages_content'."""
    sel = selector.strip()
    m = _SELECTOR_PREFIX_RE.match(sel)
    return m.group(1) if m else sel


def _container_slice(html: str, marker: str) -> str | None:
    """Cut the HTML from the tag carrying `marker` to its matching close tag
    (stack-based over same-name tags; unterminated → rest of document)."""
    plain = _normalize_selector(marker)
    idx = html.find(plain)
    if idx < 0:
        return None
    start = html.rfind("<", 0, idx)
    if start < 0:
        return None
    m = re.match(r"<\s*([a-zA-Z][a-zA-Z0-9]*)", html[start:])
    if not m:
        return None
    tag = m.group(1).lower()
    depth, pos = 1, start + m.end()
    for m2 in re.finditer(rf"<\s*(/?)\s*{tag}\b[^>]*?(/?)>", html[pos:]):
        if m2.group(2):            # self-closing
            continue
        depth += -1 if m2.group(1) else 1
        if depth == 0:
            return html[start:pos + m2.end()]
    return html[start:]


def _plain_text_from_html(html: str) -> str:
    parser = _TextExtractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML must not crash a batch
        return ""
    return "".join(parser.parts)


def _strip_boilerplate(text: str) -> str:
    lines = text.split("\n")
    kept: list[str] = []
    counts: dict[str, int] = {}
    for line in lines:
        s = line.strip()
        counts[s] = counts.get(s, 0) + 1
    for line in lines:
        s = line.strip()
        if not s:
            kept.append("")
            continue
        if any(p in s for p in _BOILERPLATE_PATTERNS):
            continue
        if counts[s] > _REPEAT_LINE_LIMIT and len(s) < 40:
            continue                                   # repeated footer
        if not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", s):
            continue                                   # pure punctuation/decoration
        kept.append(s)
    return "\n".join(kept)


def html_to_text(html: str, selectors: list[str] | None = None) -> str:
    """Extract main text. Tries each configured content-container selector
    first (e.g. gov.cn UCAP-CONTENT), falls back to the whole document.
    Returns cleaned paragraph text (may be empty)."""
    html = re.sub(r"<!--.*?-->", " ", html, flags=re.S)
    for selector in selectors or []:
        region = _container_slice(html, selector)
        if region:
            text = _plain_text_from_html(region)
            if text.strip():
                break
    else:
        text = _plain_text_from_html(html)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return _strip_boilerplate(text).strip()


def clean_title(raw: str | None) -> str:
    title = (raw or "").strip()
    title = re.sub(r"<[^>]+>", "", title)
    title = re.sub(r"\s+", " ", title).strip()
    if not title or all(not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", c) for c in title):
        raise ContentRejected("missing_title", f"title empty or non-textual: {raw!r}")
    return title


def clean_content(raw: str | None) -> str:
    content = (raw or "").strip()
    if not content:
        raise ContentRejected("missing_content", "content empty after cleaning")
    if content.count("\ufffd") / max(len(content), 1) > 0.1:
        raise ContentRejected("mojibake", "too many replacement characters")
    return content


_DATE_FORMATS = [
    "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z",   # RFC3339 with offset
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",           # naive common
    "%Y/%m/%d %H:%M:%S", "%Y.%m.%d %H:%M:%S",
    "%Y-%m-%d", "%Y.%m.%d", "%Y年%m月%d日",
]


def parse_time_value(raw: str) -> tuple[datetime | None, str]:
    """Parse a raw time string → (datetime, precision). Aware input keeps its
    offset; naive input stays naive (caller decides localization); date-only
    returns midnight-naive with precision 'date'."""
    s = (raw or "").strip()
    if not s:
        return None, "none"
    if re.fullmatch(r"\d{12,13}", s):                     # epoch ms (gov.cn pubtime)
        dt = datetime.fromtimestamp(int(s) / 1000, tz=timezone.utc)
        return dt, "full"
    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(s, fmt)
        except ValueError:
            continue
        if fmt in ("%Y-%m-%d", "%Y.%m.%d", "%Y年%m月%d日"):
            return dt, "date"
        return dt, "full"
    return None, "none"


def normalize_time(raw_time: str | None, precision_hint: str, *,
                   source_tz: str, timezone_trusted: bool,
                   as_of: datetime) -> TimeResult:
    """Normalize an item time against the batch basis.

    - aware values pass through unchanged;
    - naive full values are localized to the source timezone only when
      ``timezone_trusted`` (flag ``naive_time_tz_assumed``), else unavailable
      (flag ``timezone_untrusted``);
    - date-only → published None, raw preserved (flag ``date_only``);
    - unparseable → published None (flag ``time_unparseable``);
    - later than as_of → flag ``future_publish`` and treated as unavailable
      for this batch (pipeline nulls the output timestamp).
    """
    if precision_hint == "none" or not raw_time:
        return TimeResult(None, "none", ["time_missing"], raw_time)
    dt, precision = parse_time_value(raw_time)
    if dt is None:
        return TimeResult(None, "none", ["time_unparseable"], raw_time)
    flags: list[str] = []
    if dt.tzinfo is not None and re.fullmatch(r"\d{12,13}", raw_time.strip()):
        # absolute epoch (gov.cn pubtime): render in the source timezone to
        # keep the publisher's local context
        dt = dt.astimezone(ZoneInfo(source_tz))
        flags.append("epoch_time_to_source_tz")
    if dt.tzinfo is None:
        if precision == "date":
            flags.append("date_only")
            return TimeResult(None, "date", flags, raw_time)
        if timezone_trusted:
            dt = dt.replace(tzinfo=ZoneInfo(source_tz))
            flags.append("naive_time_tz_assumed")
        else:
            flags.append("timezone_untrusted")
            return TimeResult(None, "full", flags, raw_time)
    if dt > as_of:
        flags.append("future_publish")
        return TimeResult(None, precision, flags, raw_time)
    return TimeResult(dt, precision, flags, raw_time)
