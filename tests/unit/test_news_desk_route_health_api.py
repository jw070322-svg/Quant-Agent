"""Supplemental entry-point smoke test; only loopback and invented data."""
import subprocess
from queue import Queue
from threading import Thread

from quant_agent.research.news_desk import refresh, official
from quant_agent.research.news_desk.store import Store
from test_news_desk_entrypoint import call, command


def test_official_state_exposes_coverage_without_fetching(tmp_path):
    db = tmp_path / "route-health.db"
    store = Store(db)
    refresh.run_refresh(store, ["bls-empsit"], mode="scheduled",
                        fetch=lambda _: (_ for _ in ()).throw(official.FeedError("HTTP 403.", kind="blocked")))
    refresh.run_refresh(store, ["bls-social"], mode="scheduled", fetch=lambda _: b'{"feed":[]}')
    args, env = command(db, "serve", "--port", "0")
    with subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
        try:
            output = Queue()
            Thread(target=lambda: output.put(process.stdout.readline()), daemon=True).start()
            url = output.get(timeout=8).strip()
            assert url.startswith("http://127.0.0.1:")
            state = call(url, "api/v1/state?corpus=official")
            assert len(state["route_matrix"]["routes"]) == 13
            assert len(state["route_matrix"]["publishers"]) == 8
            routes = {route["id"]: route for route in state["sources"]}
            assert routes["bls-empsit"]["route_health"]["availability"] == "suspended"
            assert routes["bls-social"]["route_health"]["availability"] == "empty"
            assert state["route_matrix"]["publishers"]["bls"]["coverage"]["employment"]["release_arrival"] == "unverified"
            assert call(url, "api/v1/articles?corpus=official") == []
            assert "route_matrix" not in call(url, "api/v1/state?corpus=demo")
        finally:
            process.terminate()
            process.wait(timeout=6)

def test_shared_failure_is_one_attempt_per_eligible_route(tmp_path):
    store = Store(tmp_path / "shared-outage.db")
    routes = ["bls-empsit", "fed-monetary", "bls-social"]
    urls = {official.OFFICIAL[r]["feed"] for r in routes}
    attempts = []

    def fetch(url):
        attempts.append(url)
        raise official.FeedError("TLS protocol.", kind="network", stage="tls", detail="protocol")

    report = refresh.run_refresh(store, routes, mode="scheduled", fetch=fetch)
    assert report["status"] == "failed"
    assert set(attempts) == urls and len(attempts) == len(urls)
    assert len(report["sources"]) == len(routes)
    assert refresh.run_refresh(store, routes, mode="scheduled", fetch=fetch)["status"] == "skipped"
    assert len(attempts) == len(urls)


def test_restart_recovery_retains_link_and_labels(tmp_path):
    import json
    from test_news_official_desk import NOW, bls_social_post

    now = [NOW]
    db = tmp_path / "recovery.db"
    store = Store(db, lambda: now[0])
    body = json.dumps({"feed": [bls_social_post("3n3tvlyaxh22z", official.BLS_RELEASE_LINKS["bls-empsit"])]}).encode()
    refresh.run_refresh(store, ["bls-social"], mode="scheduled", fetch=lambda _: body)
    first = store.recent_official(cutoff=NOW + 1)
    assert first[0]["blocks"] == list(official.OFFICIAL["bls-social"]["blocks"])
    now[0] += refresh.REFRESH_INTERVAL + 1
    refresh.run_refresh(store, ["bls-social"], mode="scheduled", fetch=lambda _: b'{malformed')
    assert store.recent_official() == first
    now[0] += refresh.MAX_BACKOFF + 1
    reopened = Store(db, lambda: now[0])
    result = refresh.run_refresh(reopened, ["bls-social"], mode="scheduled", fetch=lambda _: body)
    assert result["status"] == "ok" and result["added"] == 0
    assert reopened.recent_official() == first


def test_deferred_fairness_and_candidate_inventory():
    import json
    from pathlib import Path
    from quant_agent.research.news_desk.resilience import COVERAGE, prioritize_due

    current = {route: {} for route in official.OFFICIAL}
    current["bls-cpi"] = {"status": "failed", "suspended": True}
    current["ecb-press"] = {"last_deferred": 1}
    due = ["fed-monetary", "bls-social", "ecb-press"]
    assert prioritize_due(due, current) == ["ecb-press", "bls-social", "fed-monetary"]
    registry = Path(__file__).resolve().parents[2] / "configs/research/news_desk_route_candidates.json"
    candidates = json.loads(registry.read_text(encoding="utf-8"))
    assert candidates["status"] == "research_only"
    assert {publisher["id"] for publisher in candidates["publishers"]} == set(COVERAGE)
    assert all(publisher["candidates"] for publisher in candidates["publishers"])
