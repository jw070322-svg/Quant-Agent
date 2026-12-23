"""SQLite persistence for the news module.

Tables: sources / articles (current version) / article_revisions (history) /
judgments (per-batch scoring + section) / batches / batch_sources (per-source
status incl. cursor before/after) / cursors / rejections / batch_export
(serialized items, so any batch can be rebuilt offline).

Per-source transactions: a source's articles+revisions+judgments+cursor commit
atomically; on failure its writes roll back and the old cursor survives, while
the batch_sources status row is committed separately to keep the evidence.
A cross-process file lock (O_EXCL) prevents concurrent manual/scheduled runs.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
  source_id TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  adapter TEXT,
  entry TEXT,
  timezone TEXT,
  language TEXT,
  enabled INTEGER NOT NULL DEFAULT 1,
  config_fingerprint TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS articles (
  article_id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  source_key TEXT NOT NULL,
  canonical_url TEXT,
  title TEXT NOT NULL,
  content TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  raw_time_value TEXT,
  time_precision TEXT,
  timestamp TEXT,
  ts_epoch INTEGER,
  time_flags TEXT,
  fetched_at TEXT NOT NULL,
  revision_no INTEGER NOT NULL DEFAULT 1,
  UNIQUE (source_id, source_key)
);
CREATE INDEX IF NOT EXISTS idx_articles_ts ON articles(ts_epoch);
CREATE TABLE IF NOT EXISTS article_revisions (
  article_id TEXT NOT NULL,
  revision_no INTEGER NOT NULL,
  title TEXT NOT NULL,
  content TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  raw_time_value TEXT,
  timestamp TEXT,
  fetched_at TEXT NOT NULL,
  change_note TEXT,
  PRIMARY KEY (article_id, revision_no)
);
CREATE TABLE IF NOT EXISTS judgments (
  batch_id TEXT NOT NULL,
  article_id TEXT NOT NULL,
  rules_version TEXT NOT NULL,
  as_of TEXT NOT NULL,
  factor_i TEXT NOT NULL,
  factor_q TEXT NOT NULL,
  factor_f TEXT NOT NULL,
  score REAL NOT NULL,
  score_text TEXT NOT NULL,
  section TEXT NOT NULL,
  category TEXT NOT NULL,
  reasoning TEXT NOT NULL,
  conclusion TEXT NOT NULL,
  evidence TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (batch_id, article_id)
);
CREATE INDEX IF NOT EXISTS idx_judgments_section ON judgments(section);
CREATE INDEX IF NOT EXISTS idx_judgments_score ON judgments(score);
CREATE TABLE IF NOT EXISTS batches (
  batch_id TEXT PRIMARY KEY,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  as_of TEXT NOT NULL,
  rules_version TEXT NOT NULL,
  status TEXT NOT NULL,
  exit_code INTEGER,
  overlap_hours INTEGER,
  config_fingerprint TEXT,
  counts TEXT
);
CREATE TABLE IF NOT EXISTS batch_sources (
  batch_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  status TEXT NOT NULL,
  cursor_before TEXT,
  cursor_after TEXT,
  fetched INTEGER NOT NULL DEFAULT 0,
  accepted INTEGER NOT NULL DEFAULT 0,
  rejected INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  committed_at TEXT,
  PRIMARY KEY (batch_id, source_id)
);
CREATE TABLE IF NOT EXISTS cursors (
  source_id TEXT PRIMARY KEY,
  cursor_value TEXT,
  last_item_time TEXT,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rejections (
  batch_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  article_key TEXT NOT NULL,
  reason TEXT NOT NULL,
  detail TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (batch_id, source_id, article_key)
);
CREATE TABLE IF NOT EXISTS batch_export (
  batch_id TEXT NOT NULL,
  article_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  item_json TEXT NOT NULL,
  PRIMARY KEY (batch_id, article_id)
);
"""


class Store:
    def __init__(self, db_path: str | Path, *, readonly: bool = False):
        self.db_path = Path(db_path)
        if readonly:
            # Read-only consumers (review queue etc.) must never create or
            # migrate the database. Missing file → sqlite3.OperationalError.
            import urllib.request
            uri = "file:" + urllib.request.pathname2url(str(self.db_path)) + "?mode=ro"
            self._conn = sqlite3.connect(uri, uri=True, timeout=30.0, isolation_level=None)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA busy_timeout=30000")
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=30.0, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=30000")
        self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        self._conn.close()

    # ---------------- batches & run state ----------------

    def create_batch(self, batch_id: str, as_of: str, rules_version: str,
                     overlap_hours: int, fingerprint: str, started_at: str) -> None:
        self._conn.execute(
            "INSERT INTO batches (batch_id, started_at, as_of, rules_version, status,"
            " overlap_hours, config_fingerprint) VALUES (?,?,?,?, 'running', ?,?)",
            (batch_id, started_at, as_of, rules_version, overlap_hours, fingerprint))

    def finish_batch(self, batch_id: str, status: str, exit_code: int,
                     finished_at: str, counts: dict) -> None:
        self._conn.execute(
            "UPDATE batches SET status=?, exit_code=?, finished_at=?, counts=? WHERE batch_id=?",
            (status, exit_code, finished_at, json.dumps(counts, ensure_ascii=False), batch_id))

    def record_source(self, batch_id: str, source_id: str, *, status: str,
                      cursor_before: str | None, cursor_after: str | None,
                      fetched: int, accepted: int, rejected: int,
                      error: str | None, committed_at: str) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO batch_sources (batch_id, source_id, status,"
            " cursor_before, cursor_after, fetched, accepted, rejected, error, committed_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (batch_id, source_id, status, cursor_before, cursor_after,
             fetched, accepted, rejected, error, committed_at))

    def record_rejection(self, batch_id: str, source_id: str, article_key: str,
                         reason: str, detail: str, created_at: str) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO rejections (batch_id, source_id, article_key,"
            " reason, detail, created_at) VALUES (?,?,?,?,?,?)",
            (batch_id, source_id, article_key, reason, detail, created_at))

    def get_cursor(self, source_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT cursor_value, last_item_time, updated_at FROM cursors WHERE source_id=?",
            (source_id,)).fetchone()
        return dict(row) if row else None

    def set_cursor(self, source_id: str, cursor_value: str, last_item_time: str | None,
                   updated_at: str) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO cursors (source_id, cursor_value, last_item_time, updated_at)"
            " VALUES (?,?,?,?)", (source_id, cursor_value, last_item_time, updated_at))

    def upsert_source_meta(self, source, fingerprint: str, now: str) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO sources (source_id, display_name, adapter, entry,"
            " timezone, language, enabled, config_fingerprint, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (source.source_id, source.display_name, source.adapter, source.entry,
             source.timezone, source.language, 1 if source.enabled else 0,
             fingerprint, now))

    def store_export(self, batch_id: str, items_json: list[str]) -> None:
        self._conn.execute("DELETE FROM batch_export WHERE batch_id=?", (batch_id,))
        self._conn.executemany(
            "INSERT INTO batch_export (batch_id, article_id, seq, item_json) VALUES (?,?,?,?)",
            [(batch_id, str(json.loads(j)["article_id"]), i, j)
             for i, j in enumerate(items_json)])

    def rebuild_batch(self, batch_id: str) -> list[str]:
        rows = self._conn.execute(
            "SELECT item_json FROM batch_export WHERE batch_id=? ORDER BY seq",
            (batch_id,)).fetchall()
        return [r["item_json"] for r in rows]

    def batch_exists(self, batch_id: str) -> bool:
        return self._conn.execute("SELECT 1 FROM batches WHERE batch_id=?",
                                  (batch_id,)).fetchone() is not None

    def status_rows(self) -> list[dict]:
        cursors = {r["source_id"]: dict(r) for r in
                   self._conn.execute("SELECT * FROM cursors")}
        last_batches = {}
        for r in self._conn.execute(
                "SELECT bs.*, b.started_at FROM batch_sources bs JOIN batches b"
                " ON b.batch_id = bs.batch_id ORDER BY b.started_at"):
            sid = r["source_id"]
            if sid not in last_batches:
                last_batches[sid] = dict(r)
        sources = [dict(r) for r in self._conn.execute("SELECT * FROM sources")]
        out = []
        for s in sources:
            sid = s["source_id"]
            out.append({
                "source_id": sid,
                "display_name": s["display_name"],
                "enabled": bool(s["enabled"]),
                "cursor": cursors.get(sid),
                "last_batch": last_batches.get(sid),
            })
        return out


class ArticleUpsertResult:
    __slots__ = ("article_id", "revision_no", "is_new", "revision_added")

    def __init__(self, article_id, revision_no, is_new, revision_added):
        self.article_id = article_id
        self.revision_no = revision_no
        self.is_new = is_new
        self.revision_added = revision_added


def upsert_article(conn: sqlite3.Connection, *, article_id: str, source_id: str,
                   source_key: str, url: str | None, title: str, content: str,
                   content_hash: str, time_result, fetched_at: str) -> ArticleUpsertResult:
    """Insert a new article or update to a newer revision. Re-fetching the
    same content only refreshes fetched_at (no new revision). Returns the
    resulting revision number and whether a revision was added."""
    existing = conn.execute(
        "SELECT revision_no, content_hash, title FROM articles WHERE article_id=?",
        (article_id,)).fetchone()
    ts_text = time_result.published.isoformat() if time_result.published else None
    ts_epoch = int(time_result.published.timestamp()) if time_result.published else None
    change_note = None
    if existing is None:
        conn.execute(
            "INSERT INTO articles (article_id, source_id, source_key, canonical_url,"
            " title, content, content_hash, raw_time_value, time_precision, timestamp,"
            " ts_epoch, time_flags, fetched_at, revision_no)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
            (article_id, source_id, source_key, url, title, content, content_hash,
             time_result.raw_value, time_result.precision, ts_text, ts_epoch,
             json.dumps(time_result.flags, ensure_ascii=False), fetched_at))
        conn.execute(
            "INSERT INTO article_revisions (article_id, revision_no, title, content,"
            " content_hash, raw_time_value, timestamp, fetched_at, change_note)"
            " VALUES (?,1,?,?,?,?,?,?,?)",
            (article_id, title, content, content_hash, time_result.raw_value,
             ts_text, fetched_at, "initial version"))
        return ArticleUpsertResult(article_id, 1, True, False)
    rev = existing["revision_no"]
    if existing["content_hash"] == content_hash and existing["title"] == title:
        conn.execute("UPDATE articles SET fetched_at=? WHERE article_id=?",
                     (fetched_at, article_id))
        return ArticleUpsertResult(article_id, rev, False, False)
    new_rev = rev + 1
    if existing["content_hash"] != content_hash:
        change_note = "content changed"
    else:
        change_note = "title changed"
    conn.execute(
        "UPDATE articles SET title=?, content=?, content_hash=?, raw_time_value=?,"
        " time_precision=?, timestamp=?, ts_epoch=?, time_flags=?, fetched_at=?,"
        " revision_no=? WHERE article_id=?",
        (title, content, content_hash, time_result.raw_value, time_result.precision,
         ts_text, ts_epoch, json.dumps(time_result.flags, ensure_ascii=False),
         fetched_at, new_rev, article_id))
    conn.execute(
        "INSERT INTO article_revisions (article_id, revision_no, title, content,"
        " content_hash, raw_time_value, timestamp, fetched_at, change_note)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (article_id, new_rev, title, content, content_hash, time_result.raw_value,
         ts_text, fetched_at, change_note))
    return ArticleUpsertResult(article_id, new_rev, False, True)


class RunLock:
    """Cross-process lock via O_EXCL file creation. A lock older than
    ``stale_seconds`` is treated as leftover from a crashed run and can be
    safely taken over."""

    def __init__(self, path: str | Path, *, stale_seconds: int = 3600):
        self.path = Path(path)
        self.stale_seconds = int(stale_seconds)
        self._fd: int | None = None

    def acquire(self) -> tuple[bool, str]:
        """Returns (acquired, holder_description)."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
            os.write(self._fd, json.dumps({
                "pid": os.getpid(),
                "acquired_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            }).encode("utf-8"))
            return True, ""
        except FileExistsError:
            holder = self._holder()
            age = self._age_seconds()
            return False, (f"run lock held by {holder} (age {age:.0f}s): {self.path}")

    def _holder(self) -> str:
        try:
            raw = self.path.read_text(encoding="utf-8")
            data = json.loads(raw)
            return f"pid {data.get('pid')} acquired {data.get('acquired_at')}"
        except (OSError, ValueError):
            return "unknown holder"

    def _age_seconds(self) -> float:
        try:
            return max(0.0, time.time() - self.path.stat().st_mtime)
        except OSError:
            return 0.0

    def break_if_stale(self) -> bool:
        if not self.path.exists():
            return False
        if self._age_seconds() < self.stale_seconds:
            return False
        try:
            self.path.unlink()
            return True
        except OSError:
            return False

    def release(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            finally:
                self._fd = None
        try:
            self.path.unlink()
        except OSError:
            pass

    def __enter__(self):
        ok, info = self.acquire()
        if not ok:
            if self.break_if_stale():
                ok, info = self.acquire()
            if not ok:
                raise LockHeld(info)
        return self

    def __exit__(self, *exc):
        self.release()
        return False


class LockHeld(RuntimeError):
    pass
