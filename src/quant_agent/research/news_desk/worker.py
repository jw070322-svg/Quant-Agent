"""Extractive analysis with lease recovery and a local orchestrator inbox."""
import json
from uuid import uuid4

from .official import OFFICIAL
from .store import ANALYSIS_VERSION, LEASE, MAX_ATTEMPTS, RETENTION


def citation(item):
    official = item["source_id"] in OFFICIAL
    excerpt = item["title"] if official else item["content"][:320]
    fields = ("id", "article_id", "title", "url", "revision", "revision_hash", "content_hash",
              "batch", "published", "first_observed", "source_id")
    return {**{field: item[field] for field in fields}, "excerpt": excerpt,
            "basis": "headline" if official else "content_excerpt",
            **({"publisher": OFFICIAL[item["source_id"]]["name"]} if official else {}),
            **({"attribution": item["attribution"]} if "attribution" in item else {}),
            **{field: item[field] for field in ("event_id", "release_id", "language", "publication_zone",
                                               "raw_time", "time_precision") if field in item},
            "span": [0, len(excerpt)]}


def evaluate(store, revision_id, cutoff):
    item = store.detail(revision_id, cutoff)
    official = item["source_id"] in OFFICIAL
    return {
        "version": "headline-v1" if official else ANALYSIS_VERSION,
        "cutoff": cutoff,
        "source": citation(item),
        "related": [citation(other) for other in store.related(item, cutoff)],
        "variants": [citation(other) for other in store.variants(item, cutoff)],
        "assessment": {"section": item["section"], "priority": item["score"],
                       "evidence": item["factors"]["evidence"]},
        "limits": ("Evidence is limited to publisher headlines. Priority is a rules-based estimate. "
                   "Related headlines match wording. Independent corroboration is unavailable."
                   if official else "Extractive assessment. Excerpts are source claims. "
                   "Related items match wording and may not corroborate the event."),
    }


class Worker:
    def __init__(self, store):
        self.store = store

    def claim(self):
        now = self.store.clock()
        with self.store.connection(write=True) as db:
            db.execute("DELETE FROM jobs WHERE requested<=?", (now - RETENTION,))
            db.execute("DELETE FROM saved WHERE saved_at<=?", (now - RETENTION,))
            db.execute("""UPDATE jobs SET status='failed',lease=NULL,lease_until=NULL
                          WHERE status='running' AND lease_until<=? AND attempts>=?""",
                       (now, MAX_ATTEMPTS))
            row = db.execute("""SELECT * FROM jobs WHERE attempts < ? AND
                              ((status='pending' AND ready_at<=?) OR (status='running' AND lease_until<=?))
                              ORDER BY requested,id LIMIT 1""", (MAX_ATTEMPTS, now, now)).fetchone()
            if row is None:
                return None
            lease = uuid4().hex
            db.execute("""UPDATE jobs SET status='running',attempts=attempts+1,lease=?,lease_until=?
                          WHERE id=?""", (lease, now + LEASE, row["id"]))
            return {**dict(row), "lease": lease, "attempts": row["attempts"] + 1}

    def complete(self, job, result):
        payload = json.dumps(result, ensure_ascii=False)
        with self.store.connection(write=True) as db:
            changed = db.execute("""UPDATE jobs SET status='complete',result=?,lease=NULL,lease_until=NULL
                                   WHERE id=? AND lease=? AND status='running'""",
                                 (payload, job["id"], job["lease"])).rowcount
            if changed:
                self.store.outbox(db, "analysis:" + job["id"], job["id"], "analysis", payload)
        return bool(changed)

    def retry(self, job):
        exhausted = job["attempts"] >= MAX_ATTEMPTS
        with self.store.connection(write=True) as db:
            db.execute("""UPDATE jobs SET status=?,ready_at=?,lease=NULL,lease_until=NULL
                          WHERE id=? AND lease=? AND status='running'""",
                       ("failed" if exhausted else "pending", self.store.clock() + 2**job["attempts"],
                        job["id"], job["lease"]))

    def deliver(self):
        # The local orchestrator commits one receipt per event. A crash rolls back the
        # delivery transaction, leaving the event available to the next worker.
        with self.store.connection(write=True) as db:
            db.execute("""INSERT OR IGNORE INTO receipts SELECT o.id,? FROM outbox o
                          WHERE NOT EXISTS (SELECT 1 FROM receipts r WHERE r.id=o.id)
                          ORDER BY o.created,o.id LIMIT 25""", (self.store.clock(),))

    def step(self):
        job = self.claim()
        if job:
            try:
                result = evaluate(self.store, job["revision_id"], job["requested"])
                self.complete(job, result)
            except Exception:
                self.retry(job)
        self.deliver()
