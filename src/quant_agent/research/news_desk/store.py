"""Revisioned fixture corpus and durable, local reader records."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4

from .fixtures import BLOCKS, SOURCES
from .official import OFFICIAL

CATALOG = {
    "demo": SOURCES,
    "official": {key: {field: source[field] for field in
                       ("name", "region", "language", "languages", "topic", "coverage", "feed", "directory", "terms")
                       if field in source}
                 for key, source in OFFICIAL.items()},
}

CONSENT_VERSION = "read-v1"
ANALYSIS_VERSION = "extract-v1"
RETENTION = 30 * 86400
START_RETENTION = 180 * 86400  # Per-start summaries keep the same horizon as ingestion attempts.
TRACE_SUFFIX = ".refresh-trace"
LEASE = 15
MAX_ATTEMPTS = 3
SCHEMA = """
CREATE TABLE IF NOT EXISTS revisions (
    id INTEGER PRIMARY KEY, article TEXT NOT NULL, revision INTEGER NOT NULL,
    digest TEXT NOT NULL, first_observed REAL NOT NULL, published REAL, batch TEXT NOT NULL,
    item TEXT NOT NULL, UNIQUE(article, revision)
);
CREATE INDEX IF NOT EXISTS revisions_visible ON revisions(article, first_observed DESC, id DESC);
CREATE VIRTUAL TABLE IF NOT EXISTS fulltext USING fts5(tokens);
CREATE TABLE IF NOT EXISTS sources (
    source TEXT PRIMARY KEY, updated REAL NOT NULL, status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_runs (
    id TEXT PRIMARY KEY, mode TEXT NOT NULL, started REAL NOT NULL, finished REAL,
    outcome TEXT NOT NULL, selected TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_attempts (
    run_id TEXT NOT NULL REFERENCES sync_runs(id) ON DELETE CASCADE,
    source TEXT NOT NULL, observed REAL NOT NULL, status TEXT NOT NULL, added INTEGER NOT NULL,
    PRIMARY KEY(run_id, source)
);
CREATE TABLE IF NOT EXISTS refresh_starts (
    id TEXT PRIMARY KEY, started REAL NOT NULL, finished REAL, origin TEXT NOT NULL, mode TEXT NOT NULL,
    outcome TEXT NOT NULL, run_id TEXT, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS consent (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), version TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, revision_id INTEGER NOT NULL REFERENCES revisions(id),
    requested REAL NOT NULL, consent_version TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0, ready_at REAL NOT NULL, lease_until REAL, lease TEXT,
    result TEXT
);
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(status, ready_at);
CREATE TABLE IF NOT EXISTS saved (
    article TEXT PRIMARY KEY, saved_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
    id TEXT PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS receipts (
    id TEXT PRIMARY KEY REFERENCES outbox(id) ON DELETE CASCADE, received REAL NOT NULL
);
"""
VISIBLE = """
r.first_observed < ? AND (r.published IS NULL OR r.published <= ?)
AND NOT EXISTS (
    SELECT 1 FROM revisions later WHERE later.article = r.article
      AND later.first_observed < ? AND (later.published IS NULL OR later.published <= ?)
      AND (later.first_observed > r.first_observed OR
           (later.first_observed = r.first_observed AND later.id > r.id))
)
"""
HAN = re.compile(r"[\u3400-\u9fff]")
STOP = {"the", "and", "for", "from", "with", "this", "that", "into", "its", "has"}


def tokens(text):
    for word in re.findall(r"[\u3400-\u9fff]+|(?:(?![\u3400-\u9fff])[^\W_])+", text.lower()):
        if HAN.match(word):
            yield from (word[i:i + 2] for i in range(max(1, len(word) - 1)))
        elif len(word) > 1 and word not in STOP:
            yield word


def match_query(text):
    words = list(dict.fromkeys(tokens(text)))[:24]
    return " OR ".join('"' + word + '"' for word in words)


def decode(row):
    result = json.loads(row["item"])
    result.update(id=row["id"], revision=row["revision"], first_observed=row["first_observed"],
                  batch=row["batch"], revision_hash=row["digest"])
    return result


def source_filter(corpus, *, source="", region="", language="", topic=""):
    if corpus not in CATALOG:
        raise ValueError("Unknown news corpus.")
    source_ids = tuple(sid for sid, data in CATALOG[corpus].items()
                       if (not source or sid == source)
                       and (not region or data["region"] == region)
                       and (not language or language in data.get("languages", (data["language"],)))
                       and (not topic or data.get("topic") == topic))
    if not source_ids:
        return "0", ()
    placeholders = ",".join("?" for _ in source_ids)
    condition = f"json_extract(r.item, '$.source_id') IN ({placeholders})"
    if language:
        # Single-language legacy records have no per-record language field.
        condition += " AND (json_extract(r.item, '$.language') IS NULL OR json_extract(r.item, '$.language')=?)"
        return condition, (*source_ids, language)
    return condition, source_ids


def rank_key(item):
    return -item["score"], -(item["published"] or 0), item["article_id"]


def event_key(item):
    """Only explicit publisher release identity groups documents; never use titles."""
    return item.get("event_id") or item["article_id"]


class Store:
    def __init__(self, path, clock=time.time, *, read_only=False):
        self.path = Path(path).resolve()
        self.clock = clock
        self.read_only = read_only
        if read_only:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def connection(self, write=False):
        if self.read_only and write:
            raise ValueError("This connection is read-only.")
        target = self.path.as_uri() + "?mode=ro" if self.read_only else self.path
        db = sqlite3.connect(target, timeout=5, uri=self.read_only)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def begin_sync(self, mode, selected):
        run = uuid4().hex
        now = self.clock()
        with self.connection(write=True) as db:
            # The process lock guarantees these unfinished runs have no owner.
            db.execute("UPDATE sync_runs SET outcome='interrupted', finished=? WHERE finished IS NULL",
                       (now,))
            db.execute("DELETE FROM sync_runs WHERE started < ?", (now - 180 * 86400,))
            db.execute("INSERT INTO sync_runs VALUES(?,?,?,NULL,'running',?)",
                       (run, mode, now, json.dumps(selected)))
        return run

    def finish_sync(self, run, outcome):
        with self.connection(write=True) as db:
            db.execute("UPDATE sync_runs SET finished=?, outcome=? WHERE id=?",
                       (self.clock(), outcome, run))

    def automation_status(self):
        with self.connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='sync_runs'").fetchone():
                return None
            row = db.execute("SELECT * FROM sync_runs ORDER BY started DESC, rowid DESC LIMIT 1").fetchone()
            return {**dict(row), "selected": json.loads(row["selected"])} if row else None

    def begin_start(self, origin, mode, selected):
        """One bounded summary per start, however it ends: result, skip, busy lock or a lost process."""
        start = uuid4().hex
        with self.connection(write=True) as db:
            db.execute("INSERT INTO refresh_starts VALUES(?,?,NULL,?,?, 'running',NULL,?)",
                       (start, self.clock(), origin, mode, json.dumps({"selected": selected})))
        return start

    def finish_start(self, start, outcome, *, run=None, skipped=None, deferred=None, problem=None):
        with self.connection(write=True) as db:
            row = db.execute("SELECT detail FROM refresh_starts WHERE id=?", (start,)).fetchone()
            if not row:
                return
            detail = {**json.loads(row["detail"]), **{key: value for key, value in
                      (("skipped", skipped), ("deferred", deferred), ("problem", problem)) if value}}
            db.execute("UPDATE refresh_starts SET finished=?, outcome=?, run_id=?, detail=? WHERE id=?",
                       (self.clock(), outcome, run, json.dumps(detail), start))

    def close_stale_starts(self, keep):
        """Under the refresh lock, any other open start belongs to a process that can no longer finish it."""
        now = self.clock()
        with self.connection(write=True) as db:
            db.execute("UPDATE refresh_starts SET finished=?, outcome='interrupted' WHERE finished IS NULL AND id<>?",
                       (now, keep))
            db.execute("DELETE FROM refresh_starts WHERE started < ?", (now - START_RETENTION,))

    def starts(self, since=0):
        with self.connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='refresh_starts'").fetchone():
                return []
            return [{**dict(row), "detail": json.loads(row["detail"])} for row in db.execute(
                "SELECT * FROM refresh_starts WHERE started>=? ORDER BY started, rowid", (since,))]

    def defer(self, run, source):
        """The round budget put this source off before any request; its health and cache stay as they were."""
        now = self.clock()
        with self.connection(write=True) as db:
            row = db.execute("SELECT status FROM sources WHERE source=?", (source,)).fetchone()
            status = {**(json.loads(row["status"]) if row else {"status": "not loaded"}),
                      "last_deferred": now}
            db.execute("INSERT OR REPLACE INTO sources VALUES(?,?,?)", (source, now, json.dumps(status)))
            db.execute("INSERT INTO source_attempts VALUES(?,?,?,?,?)",
                       (run, source, now, json.dumps({"status": "deferred", "last_attempt": now}), 0))

    def runs(self, since, until):
        with self.connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='sync_runs'").fetchone():
                return []
            return [{**dict(row), "selected": json.loads(row["selected"])} for row in db.execute(
                "SELECT * FROM sync_runs WHERE started>=? AND started<? ORDER BY started, rowid",
                (since, until))]

    def run_attempts(self, run):
        with self.connection() as db:
            row = db.execute("SELECT * FROM sync_runs WHERE id=?", (run,)).fetchone()
            attempts = [{"source": a["source"], "added": a["added"], **json.loads(a["status"])} for a in
                        db.execute("SELECT * FROM source_attempts WHERE run_id=? ORDER BY rowid", (run,))]
        return ({**dict(row), "selected": json.loads(row["selected"])} if row else None), attempts

    def attempts(self, since, until):
        with self.connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='source_attempts'").fetchone():
                return []
            return [{"source": row["source"], "observed": row["observed"], "added": row["added"],
                     **json.loads(row["status"])} for row in db.execute(
                "SELECT * FROM source_attempts WHERE observed>=? AND observed<? ORDER BY observed, rowid",
                (since, until))]

    def gap_summary(self, since, minimum=3 * 3600):
        """Gaps between valid observations that ended at or after `since`, per source.

        A failed attempt is not an observation. The attempt rows are the only source, so the summary
        survives any number of later successful checks; nothing is carried in the status text.
        """
        with self.connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='source_attempts'").fetchone():
                return {}
            rows = db.execute("""
                WITH valid AS (
                    SELECT source, observed,
                           LAG(observed) OVER (PARTITION BY source ORDER BY observed, rowid) AS prior
                    FROM source_attempts WHERE json_extract(status, '$.status') IN ('ok', 'empty'))
                SELECT source, COUNT(*), MAX(observed - prior), MAX(observed) FROM valid
                WHERE prior IS NOT NULL AND observed - prior > ? AND observed >= ? GROUP BY source""",
                (minimum, since))
            return {source: {"count": count, "longest": longest, "ended": ended}
                    for source, count, longest, ended in rows}

    @property
    def trace_path(self):
        return self.path.with_name(self.path.name + TRACE_SUFFIX)

    def begin_trace(self, run, start, due, supervisor=None):
        """Stage markers for one run, each written before the call that may block."""
        try:
            with self.trace_path.open("w", encoding="utf-8") as trace:
                trace.write(json.dumps({"run": run, "start": start, "due": due, "supervisor": supervisor}) + "\n")
        except OSError:
            pass  # Markers are diagnostic; the next run overwrites the file.

    def mark(self, source, stage, elapsed):
        try:
            with self.trace_path.open("a", encoding="utf-8") as trace:
                trace.write(json.dumps({"source": source, "stage": stage, "elapsed": round(elapsed, 3)}) + "\n")
        except OSError:
            pass

    def end_trace(self, run):
        try:
            if self.read_trace().get("run") == run:
                self.trace_path.unlink()
        except OSError:
            pass

    def read_trace(self):
        rows = []
        if self.trace_path.exists():
            for line in self.trace_path.read_text(encoding="utf-8").splitlines():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    break  # The process ended while writing this line.
        return {**rows[0], **rows[-1]} if len(rows) > 1 else (rows[0] if rows else {})

    def ingest(self, items, statuses, *, run=None):
        batch = uuid4().hex
        added = 0
        by_source = {}
        saved_statuses = {}
        with self.connection(write=True) as db:
            observed = self.clock()
            for item in items:
                article = item["article_id"]
                identity = [item[key] for key in ("content_hash", "published", "raw_time", "url")]
                digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
                previous = db.execute(
                    "SELECT revision,digest FROM revisions WHERE article=? ORDER BY revision DESC LIMIT 1",
                    (article,),
                ).fetchone()
                if previous and previous["digest"] == digest:
                    continue
                revision = previous["revision"] + 1 if previous else 1
                row = db.execute(
                    """INSERT INTO revisions(article,revision,digest,first_observed,published,batch,item)
                       VALUES(?,?,?,?,?,?,?)""",
                    (article, revision, digest, observed, item["published"], batch,
                     json.dumps(item, ensure_ascii=False)),
                )
                db.execute("INSERT INTO fulltext(rowid,tokens) VALUES(?,?)",
                           (row.lastrowid, " ".join(tokens(item["title"] + " " + item["content"]))))
                added += 1
                source_id = item["source_id"]
                by_source[source_id] = by_source.get(source_id, 0) + 1
            for source, status in statuses.items():
                if source in OFFICIAL:
                    previous = db.execute("SELECT status FROM sources WHERE source=?", (source,)).fetchone()
                    prior = json.loads(previous["status"]) if previous else {}
                    # A slow request completing late must not overwrite a newer attempt or observation.
                    if prior.get("last_attempt", 0) > status["last_attempt"]:
                        status = {**status, **{key: prior[key] for key in
                                  ("status", "accepted", "rejected", "last_attempt")}}
                        if prior.get("error"):
                            status["error"] = prior["error"]
                        else:
                            status.pop("error", None)
                    if prior.get("last_valid_observation", 0) > status.get("last_valid_observation", 0):
                        status.update(last_valid_observation=prior["last_valid_observation"],
                                      latest_publication=prior["latest_publication"])
                db.execute("INSERT OR REPLACE INTO sources VALUES(?,?,?)",
                           (source, observed, json.dumps(status)))
                if run is not None:
                    db.execute("INSERT INTO source_attempts VALUES(?,?,?,?,?)",
                               (run, source, observed, json.dumps(status), by_source.get(source, 0)))
                saved_statuses[source] = status
        return {"batch": batch, "added": added, "sources": saved_statuses}

    def sources(self, corpus="demo"):
        source_filter(corpus)
        disabled = self.disabled_sources() if corpus == "official" else set()
        with self.connection() as db:
            updates = {row["source"]: {"updated": row["updated"], **json.loads(row["status"])}
                       for row in db.execute("SELECT * FROM sources")}
        return [{"id": sid, **source, **updates.get(sid, {"status": "not loaded"}),
                 **({"policy_disabled": True} if sid in disabled else {})}
                for sid, source in CATALOG[corpus].items()]

    def disabled_sources(self):
        """Local rights-withdrawal stop file, independent of scheduler and retry state."""
        policy = self.path.with_name(self.path.name + ".disabled-sources.json")
        if not policy.exists():
            return set()
        try:
            with policy.open("rb") as stream:
                raw = stream.read(4097)
            if len(raw) > 4096:
                raise ValueError("Oversized source policy.")
            values = json.loads(raw)
            if not isinstance(values, list) or any(not isinstance(value, str) or value not in OFFICIAL
                                                   for value in values):
                raise ValueError("Invalid source selection.")
        except (OSError, ValueError, RecursionError) as exc:
            raise ValueError("Invalid local disabled-sources policy; refresh is blocked.") from exc
        return set(values)

    def review_inputs(self, cutoffs, since):
        condition, source_ids = source_filter("official")
        with self.connection() as db:
            # All observations and ranks in one consistent SQLite snapshot.
            db.execute("BEGIN")
            snapshots = {}
            for cutoff in cutoffs:
                rows = db.execute(f"SELECT r.* FROM revisions r WHERE {VISIBLE} AND {condition}",
                                  (cutoff,) * 4 + source_ids)
                snapshots[cutoff] = sorted(map(decode, rows), key=rank_key)
            attempts = []
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='source_attempts'").fetchone():
                rows = db.execute("""SELECT source, observed, status, added FROM source_attempts
                                     WHERE observed>=? AND observed<? ORDER BY observed, source, run_id""",
                                  (since, cutoffs[-1]))
                attempts = [{**dict(row), "status": json.loads(row["status"])} for row in rows]
            return snapshots, attempts

    def factual_sample(self, cutoff, quotas):
        """Public, visible revision metadata only, in stable ingestion order (never rank order)."""
        if not quotas or not set(quotas) <= OFFICIAL.keys():
            raise ValueError("Factual sample must select enrolled official sources.")
        source_ids = tuple(quotas)
        placeholders = ",".join("?" for _ in source_ids)
        fields = ("article_id", "revision_hash", "revision", "source_id", "url",
                  "first_observed", "published", "raw_time", "time_precision",
                  "content_hash", "attribution")
        day = datetime.fromtimestamp(cutoff, timezone.utc).date().isoformat()
        with self.connection() as db:
            # Respect date-only publication without inventing an instant or
            # allowing a future-dated correction to hide an eligible revision.
            rows = db.execute(f"""WITH eligible AS (
                SELECT r.* FROM revisions r
                WHERE r.first_observed<? AND (r.published IS NULL OR r.published<=?)
                AND (json_extract(r.item,'$.time_precision')!='date'
                     OR json_extract(r.item,'$.raw_time')<=?)
                AND json_extract(r.item,'$.source_id') IN ({placeholders})
            )
            SELECT r.* FROM eligible r
            WHERE NOT EXISTS (SELECT 1 FROM eligible later WHERE later.article=r.article
                AND (later.first_observed>r.first_observed OR
                    (later.first_observed=r.first_observed AND later.id>r.id)))
            ORDER BY r.id""", (cutoff, cutoff, day, *source_ids))
            counts = {source: 0 for source in quotas}
            result = []
            for row in rows:
                item = decode(row)
                source = item["source_id"]
                if counts[source] < quotas[source]:
                    counts[source] += 1
                    result.append({field: item.get(field) for field in fields})
        return result

    def list_articles(self, block="global", query="", cutoff=None, corpus="demo",
                      *, source="", region="", language="", topic="", group_events=False):
        if block not in BLOCKS:
            raise ValueError("Unknown news block.")
        cutoff = self.clock() if cutoff is None else cutoff
        match = match_query(query)
        if query.strip() and not match:
            return []
        join = "JOIN fulltext ON fulltext.rowid=r.id" if match else ""
        match_filter = "AND fulltext MATCH ?" if match else ""
        condition, source_ids = source_filter(corpus, source=source, region=region, language=language, topic=topic)
        params = (cutoff,) * 4 + source_ids + ((match,) if match else ())
        with self.connection() as db:
            rows = db.execute(f"""SELECT r.* FROM revisions r {join}
                                  WHERE {VISIBLE} AND {condition} {match_filter}""", params)
            items = [decode(row) for row in rows]
            if block == "saved":
                saved = {row[0] for row in db.execute("SELECT article FROM saved")}
                read = {row[0] for row in db.execute(
                    "SELECT r.article FROM jobs j JOIN revisions r ON r.id=j.revision_id")}
                items = [item for item in items if item["article_id"] in saved | read]
            elif block == "queue":
                items = [item for item in items if item["score"] >= 0.6]
            elif block != "global":
                items = [item for item in items if block in item["blocks"]]
        ordered = sorted(items, key=rank_key)
        if group_events and corpus == "official":
            # An opt-in presentation projection; the ranker and revision API are unchanged.
            groups = {}
            for item in ordered:
                groups.setdefault(event_key(item), item)
            ordered = list(groups.values())
        return ordered[:100]

    def recent_official(self, *, per_source=25, cutoff=None):
        """Newest visible releases per feed, before the reader's priority cap.

        Keep language editions separate so clients can filter before grouping.
        Day-only releases follow timed releases on their calendar day. Unknown
        publication dates sort last, without substituting ingestion time.
        """
        if type(per_source) is not int or not 1 <= per_source <= 100:
            raise ValueError("Expected 1 to 100 releases per source.")
        cutoff = self.clock() if cutoff is None else cutoff
        condition, sources = source_filter("official")
        with self.connection() as db:
            rows = db.execute(f"""
                WITH visible AS (
                    SELECT r.id, r.published, json_extract(r.item, '$.source_id') AS source,
                           CASE WHEN json_extract(r.item, '$.time_precision') = 'date'
                                THEN json_extract(r.item, '$.raw_time')
                                ELSE date(r.published, 'unixepoch') END AS day
                    FROM revisions r WHERE {VISIBLE} AND {condition}
                    AND (json_extract(r.item, '$.time_precision') IS NOT 'date'
                         OR json_extract(r.item, '$.raw_time') <= date(?, 'unixepoch',
                            CASE json_extract(r.item, '$.publication_zone')
                                WHEN 'Asia/Hong_Kong' THEN '+8 hours' ELSE '+0 hours' END))
                ), recent AS (
                    SELECT *, row_number() OVER (
                        PARTITION BY source ORDER BY day DESC, published DESC, id DESC
                    ) AS position FROM visible
                )
                SELECT r.* FROM recent JOIN revisions r ON r.id = recent.id
                WHERE recent.position <= ?
                ORDER BY recent.day DESC, r.published DESC, r.id DESC
            """, (cutoff,) * 4 + sources + (cutoff, per_source))
            return list(map(decode, rows))

    def detail(self, revision_id, cutoff=None):
        cutoff = self.clock() if cutoff is None else cutoff
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM revisions WHERE id=? AND first_observed<? AND (published IS NULL OR published<=?)",
                (revision_id, cutoff, cutoff),
            ).fetchone()
        if not row:
            raise LookupError("Article revision unavailable.")
        return decode(row)

    def related(self, item, cutoff):
        match = match_query(item["title"])
        if not match:
            return []
        corpus = "official" if item["source_id"] in OFFICIAL else "demo"
        condition, source_ids = source_filter(corpus)
        with self.connection() as db:
            rows = db.execute(f"""SELECT r.* FROM fulltext JOIN revisions r ON r.id=fulltext.rowid
                WHERE {VISIBLE} AND {condition} AND fulltext MATCH ? AND r.article<>?
                ORDER BY r.article""",
                (cutoff,) * 4 + source_ids + (match, item["article_id"]))
            candidates = [decode(row) for row in rows]
        # Language editions are not independent evidence or separate related events.
        candidates = [other for other in candidates if event_key(other) != event_key(item)]
        terms = set(tokens(item["title"]))
        return sorted(candidates, key=lambda other: (
            -len(terms.intersection(tokens(other["title"] + " " + other["content"]))),
            -(other["published"] or 0), other["article_id"],
        ))[:3]

    def variants(self, item, cutoff):
        """Exact current language-edition revisions at an explicit observation cutoff."""
        if item["source_id"] not in {"hkma-en", "hkma-tc"} or not item.get("event_id"):
            return []
        with self.connection() as db:
            rows = db.execute(f"""SELECT r.* FROM revisions r WHERE {VISIBLE}
                AND json_extract(r.item,'$.event_id')=?
                AND json_extract(r.item,'$.source_id') IN ('hkma-en','hkma-tc')
                AND r.article<>? ORDER BY r.article""", (cutoff,) * 4 + (item["event_id"], item["article_id"]))
            return list(map(decode, rows))

    @staticmethod
    def _consented(db):
        return db.execute("SELECT 1 FROM consent WHERE version=?", (CONSENT_VERSION,)).fetchone() is not None

    def consent(self, allowed=None):
        with self.connection(write=allowed is not None) as db:
            if allowed is True:
                db.execute("INSERT OR REPLACE INTO consent VALUES(1,?)", (CONSENT_VERSION,))
            elif allowed is False:
                db.execute("DELETE FROM consent")
                db.execute("""UPDATE jobs SET status='canceled',lease=NULL,lease_until=NULL
                              WHERE status IN ('pending','running')""")
            return self._consented(db)

    def delete_personal(self):
        with self.connection(write=True) as db:
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM saved")
            db.execute("DELETE FROM consent")

    def save(self, revision_id, saved):
        article = self.detail(revision_id)["article_id"]
        with self.connection(write=True) as db:
            if saved:
                db.execute("INSERT OR REPLACE INTO saved VALUES(?,?)", (article, self.clock()))
            else:
                db.execute("DELETE FROM saved WHERE article=?", (article,))

    def is_saved(self, article):
        with self.connection() as db:
            return db.execute("SELECT 1 FROM saved WHERE article=?", (article,)).fetchone() is not None

    def enqueue(self, event_id, revision_id):
        now = self.clock()
        self.detail(revision_id, now)
        with self.connection(write=True) as db:
            if not self._consented(db):
                raise PermissionError("Reading history is off.")
            db.execute("""INSERT OR IGNORE INTO jobs(id,revision_id,requested,consent_version,ready_at)
                          VALUES(?,?,?,?,?)""", (event_id, revision_id, now, CONSENT_VERSION, now))
            row = db.execute("SELECT revision_id FROM jobs WHERE id=?", (event_id,)).fetchone()
            if row["revision_id"] != revision_id:
                raise ValueError("Event identifier already belongs to another article.")
        return self.job(event_id)

    def job(self, job_id):
        with self.connection() as db:
            row = db.execute("SELECT id,status,attempts,result FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise LookupError("Analysis job unavailable.")
        return {**dict(row), "result": json.loads(row["result"]) if row["result"] else None}

    def feedback(self, event_id, job_id, rating):
        if rating not in ("useful", "incorrect"):
            raise ValueError("Unknown feedback rating.")
        with self.connection(write=True) as db:
            if not self._consented(db):
                raise PermissionError("Turn on reading history to send feedback.")
            job = db.execute("SELECT result FROM jobs WHERE id=? AND status='complete'", (job_id,)).fetchone()
            if not job:
                raise LookupError("Completed reading analysis required.")
            result = json.loads(job["result"])
            payload = json.dumps({"rating": rating, "analysis_version": ANALYSIS_VERSION,
                                  "article": result["source"]["article_id"],
                                  "revision": result["source"]["revision"]})
            self.outbox(db, event_id, job_id, "feedback", payload)

    def outbox(self, db, event_id, job, kind, payload):
        db.execute("INSERT OR IGNORE INTO outbox VALUES(?,?,?,?,?)",
                   (event_id, job, kind, payload, self.clock()))
        row = db.execute("SELECT job,kind,payload FROM outbox WHERE id=?", (event_id,)).fetchone()
        if tuple(row) != (job, kind, payload):
            raise ValueError("Event identifier already used.")

    def receipt(self, event_id):
        with self.connection() as db:
            row = db.execute("""SELECT o.id,o.kind,r.received FROM outbox o
                                LEFT JOIN receipts r ON o.id=r.id WHERE o.id=?""", (event_id,)).fetchone()
        if not row:
            raise LookupError("Feedback event unavailable.")
        return dict(row)
