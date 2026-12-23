from copy import deepcopy
import hashlib

import pytest

from quant_agent.research.news_desk.fixtures import collect
from quant_agent.research.news_desk.store import RETENTION, Store
from quant_agent.research.news_desk.worker import Worker, evaluate


@pytest.fixture
def desk(tmp_path):
    clock = [1_796_736_600]
    store = Store(tmp_path / "desk.sqlite3", lambda: clock[0])
    return store, clock


def seed(store, clock, sources=None):
    store.ingest(*collect(sources or ["demo-gov", "demo-fin"]))
    clock[0] += 1
    return store.list_articles()


def test_fixture_selection_scores_blocks_and_multilingual_retrieval(desk, monkeypatch):
    store, clock = desk
    from quant_agent.research.news_desk import fixtures
    with monkeypatch.context() as context:
        def forbidden():
            pytest.fail("Empty refresh accessed fixture configuration")
        context.setattr(fixtures, "load_news_config", forbidden)
        assert collect([]) == ([], {})
        with pytest.raises(ValueError):
            collect(["https://unapproved.example"])
    items = seed(store, clock, ["demo-gov"])
    assert len(items) == 1
    assert items[0]["score"] == 0.78
    assert store.list_articles("government")
    assert store.list_articles(query="电池")
    assert not store.list_articles("companies")
    assert store.sources()[1]["status"] == "not loaded"
    items = seed(store, clock, ["demo-fin"])
    assert len(items) == 3
    assert len(store.list_articles("companies", "rail")) == 2
    assert len(store.list_articles("queue")) == 1


def test_correction_observability_and_duplicate_revision(desk):
    store, clock = desk
    items = seed(store, clock)
    old = next(row for row in items if row["article_id"] == "demo-fin:80")
    focus = next(row for row in items if row["article_id"] == "demo-fin:81")
    assert store.ingest(*collect(["demo-fin"]))["added"] == 0
    cutoff = clock[0]
    amendment = deepcopy(old)
    amendment["content"] += " Correction to the fixture record."
    amendment["content_hash"] = hashlib.sha256(amendment["content"].encode()).hexdigest()
    assert store.ingest([amendment], {})["added"] == 1
    assert store.related(focus, cutoff)[0]["revision"] == 1
    assert store.related(focus, cutoff)[0]["first_observed"] == old["first_observed"]
    clock[0] += 1
    new = store.related(focus, clock[0])[0]
    assert new["revision"] == 2
    assert new["revision_hash"] != old["revision_hash"]
    assert new["batch"] != old["batch"]
    assert store.detail(old["id"])["content"] == old["content"]
    with pytest.raises(LookupError):
        store.detail(new["id"], cutoff)
    assert not store.related(focus, old["first_observed"])


def test_no_implicit_reads_and_explicit_ephemeral_analysis(desk):
    store, clock = desk
    item = seed(store, clock)[1]
    assert store.consent() is False
    store.detail(item["id"])
    result = evaluate(store, item["id"], clock[0])
    assert result["related"]
    assert result["source"]["excerpt"] == item["content"][:320]
    assert not store.list_articles("saved")
    with pytest.raises(PermissionError):
        store.enqueue("read", item["id"])
    with store.connection() as db:
        for table in ("jobs", "outbox", "receipts"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def test_job_recovery_duplicate_delivery_feedback_and_deletion(desk):
    store, clock = desk
    first, second, *_ = seed(store, clock)
    assert store.consent(True)
    store.enqueue("read", first["id"])
    assert store.enqueue("read", first["id"])["status"] == "pending"
    with pytest.raises(ValueError):
        store.enqueue("read", second["id"])
    dead = Worker(store)
    abandoned = dead.claim()
    recovered = Store(store.path, store.clock)
    worker = Worker(recovered)
    assert worker.claim() is None
    clock[0] += 16
    worker.step()
    job = recovered.job("read")
    assert (job["status"], job["attempts"]) == ("complete", 2)
    assert not dead.complete(abandoned, job["result"])
    assert recovered.receipt("analysis:read")["received"] is not None
    for _ in range(2):
        recovered.feedback("feedback", "read", "useful")
        worker.deliver()
    with pytest.raises(ValueError):
        recovered.feedback("feedback", "read", "incorrect")
    with recovered.connection() as db:
        assert db.execute("SELECT count(*) FROM receipts").fetchone()[0] == 2
    recovered.save(first["id"], True)
    recovered.delete_personal()
    worker.step()
    assert not recovered.consent()
    assert not recovered.list_articles("saved")
    for key in ("analysis:read", "feedback"):
        with pytest.raises(LookupError):
            recovered.receipt(key)
    assert recovered.detail(first["id"])["id"] == first["id"]


def test_revocation_and_expiry_fence_worker_completion(desk):
    store, clock = desk
    row = seed(store, clock)[0]
    store.consent(True)
    store.enqueue("read-1", row["id"])
    worker = Worker(store)
    job = worker.claim()
    assert not store.consent(False)
    assert store.job("read-1")["status"] == "canceled"
    result = evaluate(store, row["id"], clock[0])
    assert not worker.complete(job, result)
    store.consent(True)
    store.enqueue("read-2", row["id"])
    worker.step()
    store.save(row["id"], True)
    clock[0] += RETENTION + 1
    worker.step()
    with pytest.raises(LookupError):
        store.job("read-2")
    with pytest.raises(LookupError):
        store.receipt("analysis:read-2")
    assert not store.is_saved(row["article_id"])


def test_retry_is_bounded(desk, monkeypatch):
    store, clock = desk
    row = seed(store, clock)[0]
    store.consent(True)
    store.enqueue("retry", row["id"])
    from quant_agent.research.news_desk import worker as module
    def fail(*args):
        raise RuntimeError("fixture failure")
    monkeypatch.setattr(module, "evaluate", fail)
    worker = Worker(store)
    for attempt in range(1, 4):
        worker.step()
        assert store.job("retry")["attempts"] == attempt
        worker.step()
        assert store.job("retry")["attempts"] == attempt
        clock[0] += 10
    assert store.job("retry")["status"] == "failed"
