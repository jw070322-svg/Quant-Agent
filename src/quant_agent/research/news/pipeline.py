"""Batch orchestration: fetch → clean → classify → score → store → export.

One command serves both the daily schedule and manual reruns. Each run fixes
its ``as_of`` first, then processes every selected source independently: a
source's articles/revisions/judgments/cursor commit atomically, and a failed
source keeps its old cursor while other sources continue. stdout always gets
exactly one UTF-8 JSON array; diagnostics go to stderr and the run log.
"""
from __future__ import annotations

import hashlib
import json
import sys
import traceback
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from .adapters import RawItem, SourceFetchError, run_adapter
from .cleaning import ContentRejected, TimeResult, clean_content, clean_title, normalize_time
from .classify import Classification, OffTopic, classify
from .http import FixtureTransport, FetchResponse, LiveTransport, Transport, decode_body
from .scoring import Factors, compute_factors
from .serialize import build_item, render_reasoning, sort_items
from .store import LockHeld, RunLock, Store, upsert_article


class NewsInitError(RuntimeError):
    """Initialization failure (config/lock/db) — exit code 1."""


@dataclass
class RunResult:
    exit_code: int
    items: list[dict] = field(default_factory=list)
    batch_id: str | None = None
    diagnostics: list[str] = field(default_factory=list)

    def write_stdout(self) -> None:
        out = sys.stdout
        try:
            out.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001 - non-tty streams may not support it
            pass
        out.write(json.dumps(self.items, ensure_ascii=False, indent=2))
        out.write("\n")

    def write_stderr(self) -> None:
        err = sys.stderr
        try:
            err.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        for line in self.diagnostics:
            err.write(line + "\n")


# --------------------------------------------------------------------------
# time helpers
# --------------------------------------------------------------------------

def parse_rfc3339(value: str, *, what: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise NewsInitError(f"{what} must carry a timezone offset: {value!r}")
    return dt


def resolve_as_of(as_of_arg: str | None, cfg) -> tuple[datetime, str]:
    """Batch basis. A naive --as-of is rejected: reproducibility requires an
    explicit offset. Default: now in the configured default timezone."""
    if as_of_arg is None:
        dt = datetime.now(ZoneInfo(cfg.default_timezone))
        return dt, dt.isoformat(timespec="seconds")
    dt = datetime.fromisoformat(as_of_arg)
    if dt.tzinfo is None:
        raise NewsInitError(
            f"--as-of must be timezone-aware RFC3339 (e.g. 2026-06-15T12:00:00+08:00), got {as_of_arg!r}")
    return dt, dt.isoformat(timespec="seconds")


def window_start_for(as_of: datetime, overlap_hours: float,
                     since_arg: str | None) -> tuple[datetime, str | None]:
    if since_arg:
        dt = parse_rfc3339(since_arg, what="--since")
        return dt, dt.isoformat(timespec="seconds")
    dt = as_of - timedelta(hours=float(overlap_hours))
    return dt, dt.isoformat(timespec="seconds")


# --------------------------------------------------------------------------
# transports
# --------------------------------------------------------------------------

class _PerSourceTransportFactory:
    """One LiveTransport per source (per-source rate limiting) or a shared
    FixtureTransport built from --fixture-dir (offline replay)."""

    def __init__(self, cfg, fixture_dir: str | None):
        self.cfg = cfg
        self.fixture_dir = fixture_dir
        self._fixture_transport: FixtureTransport | None = None
        self._live: dict[str, LiveTransport] = {}

    def for_source(self, source) -> Transport:
        if self.fixture_dir:
            return self._load_fixtures()
        run = self.cfg.run
        return LiveTransport(
            timeout_s=float(run["request_timeout_s"]),
            max_retries=int(run["max_retries"]),
            retry_base_wait_s=float(run.get("retry_base_wait_s", 2.0)),
            min_interval_s=float(source.min_interval_s),
        )

    def _load_fixtures(self) -> FixtureTransport:
        if self._fixture_transport is not None:
            return self._fixture_transport
        index_path = Path(self.fixture_dir) / "index.json"
        with open(index_path, encoding="utf-8") as f:
            index = json.load(f)
        mapping = {}
        for url, filename in index.items():
            with open(Path(self.fixture_dir) / filename, "rb") as fh:
                mapping[url] = fh.read()
        self._fixture_transport = FixtureTransport(mapping)
        return self._fixture_transport


# --------------------------------------------------------------------------
# per-item processing
# --------------------------------------------------------------------------

@dataclass
class ProcessedItem:
    raw: RawItem
    title: str
    content: str
    content_hash: str
    time_result: TimeResult
    classification: Classification
    factors: Factors
    article_id: str


def process_raw_item(item: RawItem, source, cfg, as_of: datetime) -> ProcessedItem:
    """Clean → normalize → classify → score. Raises ContentRejected/OffTopic
    (recorded by the caller as a rejection with the reason)."""
    title = clean_title(item.title)
    if item.content is None:
        raise ContentRejected(
            "list_summary_only",
            item.extra.get("detail_error") or "no full content available from source")
    content = clean_content(item.content)
    time_result = normalize_time(
        item.raw_time, item.time_precision,
        source_tz=source.timezone, timezone_trusted=source.timezone_trusted,
        as_of=as_of)
    classification = classify(title, content, cfg)
    factors = compute_factors(
        title=title, content=content, section=classification.section,
        text=f"{title}\n{content}", time_result=time_result,
        as_of=as_of, cfg=cfg)
    article_id = f"{source.source_id}:{item.source_key}"
    content_hash = hashlib.sha256(f"{title}\n{content}".encode("utf-8")).hexdigest()
    return ProcessedItem(
        raw=item, title=title, content=content, content_hash=content_hash,
        time_result=time_result, classification=classification,
        factors=factors, article_id=article_id)


def _serialize(processed: ProcessedItem, source, cfg, as_of_text: str,
               reasoning: str) -> dict:
    score_float = float(processed.factors.score)
    return build_item(
        article_id=processed.article_id,
        source_display=source.display_name,
        url=processed.raw.url,
        timestamp_text=(processed.time_result.published.isoformat(timespec="seconds")
                        if processed.time_result.published else None),
        title=processed.title,
        content=processed.content,
        rules_version=cfg.rules_version,
        as_of_text=as_of_text,
        reasoning=reasoning,
        score=score_float,
        section=processed.classification.section,
        category=cfg.category,
    )


# --------------------------------------------------------------------------
# update run
# --------------------------------------------------------------------------

@dataclass
class SourceOutcome:
    source_id: str
    status: str                    # ok | failed
    fetched: int = 0
    accepted: int = 0
    rejected: int = 0
    error: str | None = None
    cursor_before: dict | None = None
    cursor_after: str | None = None
    items: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def run_update(cfg, *, sources: list[str] | None = None, as_of_arg: str | None = None,
               since_arg: str | None = None, overlap_hours: float | None = None,
               fixture_dir: str | None = None, db_path: str | Path | None = None) -> RunResult:
    """Incremental (or explicit) batch. Returns RunResult; the CLI prints it."""
    diags: list[str] = []

    def note(line: str) -> None:
        diags.append(line)

    try:
        as_of, as_of_text = resolve_as_of(as_of_arg, cfg)
        oh = float(overlap_hours if overlap_hours is not None else cfg.run["overlap_hours"])
        win_start, win_text = window_start_for(as_of, oh, since_arg)
    except (NewsInitError, ValueError) as exc:
        result = RunResult(exit_code=1, diagnostics=[f"[news] init error: {exc}"])
        return result

    selected = _select_sources(cfg, sources, note)
    if selected is None:
        return RunResult(exit_code=1, diagnostics=diags)

    lock = RunLock(cfg.lock_path(), stale_seconds=int(cfg.run["lock_stale_seconds"]))
    try:
        if not _lock_acquired(lock, note):
            return RunResult(exit_code=1, diagnostics=diags)
    except OSError as exc:
        return RunResult(exit_code=1, diagnostics=[f"[news] init error: lock unavailable: {exc}"])

    try:
        store = Store(db_path or cfg.db_path())
    except Exception as exc:  # noqa: BLE001
        lock.release()
        return RunResult(exit_code=1, diagnostics=[f"[news] init error: db open failed: {exc}"])

    factory = _PerSourceTransportFactory(cfg, fixture_dir)
    now_text = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    batch_id = f"{as_of.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
    store.create_batch(batch_id, as_of_text, cfg.rules_version, int(oh),
                       cfg.fingerprint, now_text)
    note(f"[news] batch {batch_id} as_of={as_of_text} window_start={win_text} "
         f"rules={cfg.rules_version} config={cfg.fingerprint} db={store.db_path}")

    outcomes: list[SourceOutcome] = []
    try:
        for source in selected:
            outcome = _process_source(source, cfg, store, batch_id, as_of, as_of_text,
                                      win_start, factory, note)
            outcomes.append(outcome)
        items = _collect_export(outcomes, note)
        items = sort_items(items)
        store.store_export(batch_id, [json.dumps(it, ensure_ascii=False) for it in items])
        failed = [o for o in outcomes if o.status == "failed"]
        if not failed:
            status, exit_code = "ok", 0
        elif len(failed) == len(outcomes):
            status, exit_code = "failed", 1
        else:
            status, exit_code = "partial", 2
        counts = {
            "sources": [{"source_id": o.source_id, "status": o.status,
                         "fetched": o.fetched, "accepted": o.accepted,
                         "rejected": o.rejected, "notes": o.notes,
                         "error": o.error}
                        for o in outcomes],
            "exported": len(items),
        }
        finished = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        store.finish_batch(batch_id, status, exit_code, finished, counts)
        log_path = _write_run_log(cfg, batch_id, as_of_text, win_text, outcomes,
                                  items, exit_code, diags)
        if log_path:
            note(f"[news] run log: {log_path}")
    except Exception as exc:  # noqa: BLE001 - top-level guard: stdout must stay parseable
        traceback.print_exc(file=sys.stderr)
        try:
            store.finish_batch(batch_id, "error", 1,
                               datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                               {"error": str(exc)})
        except Exception:  # noqa: BLE001
            pass
        note(f"[news] batch error: {exc}")
        result = RunResult(exit_code=1, items=[], batch_id=batch_id, diagnostics=diags)
        return result
    finally:
        lock.release()
        store.close()

    note(f"[news] exported {len(items)} item(s); exit={exit_code}")
    for o in outcomes:
        note(f"[news] source {o.source_id}: {o.status} fetched={o.fetched} "
         f"accepted={o.accepted} rejected={o.rejected}"
         + (f" {o.notes}" if o.notes else "")
         + (f" error={o.error}" if o.error else ""))
    return RunResult(exit_code=exit_code, items=items, batch_id=batch_id,
                     diagnostics=diags)


def _lock_acquired(lock: RunLock, note) -> bool:
    """Acquire with stale-lock takeover; False + diagnostic if still held."""
    ok, info = lock.acquire()
    if ok:
        return True
    note(f"[news] init error: {info}")
    if lock.break_if_stale():
        note("[news] stale lock broken, retrying acquire")
        ok, info = lock.acquire()
        if ok:
            return True
        note(f"[news] init error: {info}")
    return False


def _select_sources(cfg, sources: list[str] | None, note) -> list | None:
    if not sources:
        return [s for s in cfg.sources if s.enabled]
    wanted = [x.strip() for x in sources if x.strip()]
    known = {s.source_id: s for s in cfg.sources}
    unknown = [x for x in wanted if x not in known]
    if unknown:
        note(f"[news] init error: unknown source_id(s): {unknown}")
        return None
    chosen = [known[x] for x in wanted]
    disabled = [s.source_id for s in chosen if not s.enabled]
    if disabled:
        note(f"[news] init error: source(s) disabled in config: {disabled}")
        return None
    return chosen


def _process_source(source, cfg, store: Store, batch_id: str, as_of: datetime,
                    as_of_text: str, win_start: datetime, factory,
                    note) -> SourceOutcome:
    outcome = SourceOutcome(source_id=source.source_id, status="ok")
    now_text = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cursor_before = store.get_cursor(source.source_id)
    outcome.cursor_before = cursor_before
    try:
        transport = factory.for_source(source)
        fetch = run_adapter(source, transport, win_start, run_cfg=cfg.run)
    except SourceFetchError as exc:
        outcome.status = "failed"
        outcome.error = f"{type(exc).__name__}: {exc}"
        store.record_source(batch_id, source.source_id, status="failed",
                            cursor_before=(cursor_before or {}).get("cursor_value"),
                            cursor_after=None, fetched=0, accepted=0, rejected=0,
                            error=outcome.error, committed_at=now_text)
        return outcome

    outcome.fetched = len(fetch.items)
    outcome.notes = fetch.notes + ([
        f"{fetch.out_of_window} item(s) outside lookback window"
    ] if fetch.out_of_window else [])
    accepted_rows: list[tuple] = []
    accepted_items: list[dict] = []
    for raw in fetch.items:
        try:
            processed = process_raw_item(raw, source, cfg, as_of)
            reasoning = render_reasoning(
                classification=processed.classification,
                factors=processed.factors,
                time_result=processed.time_result,
                source_tz=source.timezone,
                content_basis="full")
        except ContentRejected as exc:
            outcome.rejected += 1
            store.record_rejection(batch_id, source.source_id, raw.source_key,
                                   exc.reason, exc.detail, now_text)
            continue
        except OffTopic as exc:
            outcome.rejected += 1
            store.record_rejection(batch_id, source.source_id, raw.source_key,
                                   "off_topic", str(exc), now_text)
            continue
        except Exception as exc:  # noqa: BLE001 - one bad item must not kill the source
            outcome.rejected += 1
            store.record_rejection(batch_id, source.source_id, raw.source_key,
                                   "processing_error", f"{type(exc).__name__}: {exc}", now_text)
            continue
        item_json = _serialize(processed, source, cfg, as_of_text, reasoning)
        accepted_rows.append((processed, raw, reasoning))
        accepted_items.append(item_json)
    outcome.accepted = len(accepted_items)

    # per-source transaction: articles + revisions + judgments + cursor
    try:
        conn = store._conn
        conn.execute("BEGIN IMMEDIATE")
        store.upsert_source_meta(source, cfg.fingerprint, now_text)
        for processed, raw, reasoning in accepted_rows:
            upsert_article(
                conn, article_id=processed.article_id,
                source_id=source.source_id, source_key=raw.source_key,
                url=raw.url, title=processed.title, content=processed.content,
                content_hash=processed.content_hash,
                time_result=processed.time_result, fetched_at=now_text)
            _insert_judgment(conn, batch_id, processed, reasoning, cfg, as_of_text, now_text)
        cursor_after = _advance_cursor(cursor_before, win_start, accepted_rows)
        store.set_cursor(source.source_id, cursor_after.isoformat(timespec="seconds"),
                         _last_item_time(accepted_rows), now_text)
        conn.execute("COMMIT")
        outcome.cursor_after = cursor_after.isoformat(timespec="seconds")
    except Exception as exc:  # noqa: BLE001 - source-level rollback
        store._conn.execute("ROLLBACK")
        outcome.status = "failed"
        outcome.error = f"db commit failed: {type(exc).__name__}: {exc}"
        store.record_source(batch_id, source.source_id, status="failed",
                            cursor_before=(cursor_before or {}).get("cursor_value"),
                            cursor_after=None, fetched=fetch.pages_fetched,
                            accepted=0, rejected=0, error=outcome.error,
                            committed_at=now_text)
        return outcome

    store.record_source(batch_id, source.source_id, status="ok",
                        cursor_before=(cursor_before or {}).get("cursor_value"),
                        cursor_after=outcome.cursor_after, fetched=fetch.pages_fetched,
                        accepted=outcome.accepted, rejected=outcome.rejected,
                        error=None, committed_at=now_text)
    outcome.items = accepted_items
    return outcome


def _insert_judgment(conn, batch_id: str, processed: ProcessedItem, reasoning: str,
                     cfg, as_of_text: str, now_text: str) -> None:
    f = processed.factors
    conn.execute(
        "INSERT OR REPLACE INTO judgments (batch_id, article_id, rules_version, as_of,"
        " factor_i, factor_q, factor_f, score, score_text, section, category,"
        " reasoning, conclusion, evidence, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (batch_id, processed.article_id, cfg.rules_version, as_of_text,
         str(f.i), str(f.q), str(f.f), float(f.score), str(f.score),
         processed.classification.section, cfg.category,
         reasoning,
         f"归入{processed.classification.section}，评分{float(f.score):.2f}，类别为{cfg.category}。",
         json.dumps({"evidence": f.evidence, "q_checks": {k: (str(v) if v else None)
                                                           for k, v in f.q_checks.items()},
                     "classification": processed.classification.evidence,
                     "time_flags": processed.time_result.flags,
                     "raw_time": processed.time_result.raw_value,
                     "revision_no": None},
                    ensure_ascii=False),
         now_text))


def _advance_cursor(cursor_before: dict | None, win_start: datetime,
                    accepted_rows) -> datetime:
    """Coverage marker: min(previous coverage, this batch's window start)."""
    new = win_start
    if cursor_before and cursor_before.get("cursor_value"):
        try:
            old = datetime.fromisoformat(cursor_before["cursor_value"])
            if old < new:
                new = old
        except ValueError:
            pass
    return new


def _last_item_time(accepted_rows) -> str | None:
    times = []
    for processed, _, _reasoning in accepted_rows:
        if processed.time_result.published:
            times.append(processed.time_result.published)
    return max(times).isoformat(timespec="seconds") if times else None


def _collect_export(outcomes: list[SourceOutcome], note) -> list[dict]:
    """One item per article_id per batch (latest revision wins if the same key
    appeared twice)."""
    merged: dict[str, dict] = {}
    for outcome in outcomes:
        for item in outcome.items:
            aid = item["article_id"]
            if aid in merged:
                note(f"[news] duplicate article_id within batch, kept latest: {aid}")
            merged[aid] = item
    return list(merged.values())


def _write_run_log(cfg, batch_id, as_of_text, win_text, outcomes, items,
                   exit_code, diags) -> str | None:
    try:
        log_dir = cfg.run_log_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / f"{batch_id}.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump({
                "batch_id": batch_id,
                "as_of": as_of_text,
                "window_start": win_text,
                "exit_code": exit_code,
                "diagnostics": diags,
                "sources": [{"source_id": o.source_id, "status": o.status,
                             "fetched": o.fetched, "accepted": o.accepted,
                             "rejected": o.rejected, "error": o.error,
                             "cursor_before": (o.cursor_before or {}).get("cursor_value"),
                             "cursor_after": o.cursor_after}
                            for o in outcomes],
                "exported_article_ids": [it["article_id"] for it in items],
            }, f, ensure_ascii=False, indent=2)
        return str(path)
    except OSError:
        return None


# --------------------------------------------------------------------------
# query / status / rebuild
# --------------------------------------------------------------------------

def latest_exported_items(store: Store) -> list[dict]:
    rows = store._conn.execute(
        "SELECT be.item_json, b.started_at FROM batch_export be"
        " JOIN batches b ON b.batch_id = be.batch_id ORDER BY b.started_at DESC").fetchall()
    latest: dict[str, dict] = {}
    for row in rows:
        item = json.loads(row["item_json"])
        latest.setdefault(item["article_id"], item)
    return list(latest.values())


def run_query(store: Store, *, section: str | None = None, category: str | None = None,
              min_score: float | None = None, since: str | None = None,
              until: str | None = None, limit: int | None = None) -> list[dict]:
    items = latest_exported_items(store)
    since_dt = parse_rfc3339(since, what="--query-since") if since else None
    until_dt = parse_rfc3339(until, what="--query-until") if until else None
    out = []
    for item in items:
        if section and item.get("section") != section:
            continue
        if category and item.get("category") != category:
            continue
        if min_score is not None and float(item.get("score", 0)) < float(min_score):
            continue
        ts = item.get("timestamp")
        if (since_dt or until_dt) and not ts:
            continue
        if ts:
            dt = datetime.fromisoformat(ts)
            if since_dt and dt < since_dt:
                continue
            if until_dt and dt > until_dt:
                continue
        out.append(item)
    out = sort_items(out)
    if limit is not None:
        out = out[:limit]
    return out


def run_status(store: Store) -> list[dict]:
    return store.status_rows()


def rebuild_batch(store: Store, batch_id: str) -> list[dict]:
    rows = store.rebuild_batch(batch_id)
    if not rows:
        raise NewsInitError(f"batch '{batch_id}' has no stored export")
    return [json.loads(r) for r in rows]
