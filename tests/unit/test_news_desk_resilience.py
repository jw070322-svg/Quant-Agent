import json

from quant_agent.research.news_desk import official, refresh
from quant_agent.research.news_desk.store import Store
from test_news_official_desk import FED, NOW, bls_social_post, feed, rss

URL = {name: row["feed"] for name, row in official.OFFICIAL.items()}
PRIMARY = ["bls-empsit", "bls-cpi"]
BACKUP = "bls-social"
POST = bls_social_post("3n3tvlyaxh22z", official.BLS_RELEASE_LINKS["bls-empsit"])
BODY = json.dumps({"feed": [POST]}).encode()


def blocked(_):
    raise official.FeedError("HTTP 403.", kind="blocked")


def test_budget_prioritizes_due_verified_backup(tmp_path):
    store = Store(tmp_path / "pilot.db", lambda: NOW)
    refresh.run_refresh(store, PRIMARY, mode="scheduled", fetch=blocked)
    ticks, calls = [0], []

    def fetch(url):
        calls.append(url)
        ticks[0] += 20
        return BODY if url == URL[BACKUP] else feed(rss(FED))

    result = refresh.run_refresh(store, ["fed-monetary", *PRIMARY, BACKUP], mode="scheduled",
                                 fetch=fetch, budget=20, round_budget=20, monotonic=lambda: ticks[0])
    assert calls == [URL[BACKUP]]
    assert result["added"] == 1
    assert result["skipped"] == dict.fromkeys(PRIMARY, "suspended")
    assert result["deferred"] == ["fed-monetary"]
    rows = store.recent_official(cutoff=NOW + 1)
    assert len(rows) == 1 and rows[0]["original_release_url"] == official.BLS_RELEASE_LINKS["bls-empsit"]


def test_same_round_primary_failure_prioritizes_backup(tmp_path):
    store = Store(tmp_path / "pilot.db", lambda: NOW)
    ticks, calls = [0], []

    def fetch(url):
        calls.append(url)
        ticks[0] += 20
        if url == URL[PRIMARY[0]]:
            raise official.FeedError("Temporary TLS failure.", kind="network", stage="tls", detail="protocol")
        return BODY if url == URL[BACKUP] else feed(rss(FED))

    result = refresh.run_refresh(store, [PRIMARY[0], "fed-monetary", BACKUP], mode="scheduled",
                                 fetch=fetch, budget=20, round_budget=40, monotonic=lambda: ticks[0])
    assert calls == [URL[PRIMARY[0]], URL[BACKUP]]
    assert result["added"] == 1 and result["deferred"] == ["fed-monetary"]


def test_manually_selected_routes_not_expanded(tmp_path):
    store = Store(tmp_path / "pilot.db", lambda: NOW)
    calls = []

    def fetch(url):
        calls.append(url)
        raise official.FeedError("HTTP 403.", kind="blocked")

    refresh.run_refresh(store, PRIMARY[:1], fetch=fetch)
    assert calls == [URL[PRIMARY[0]]]


def test_backup_backoff_and_retained_link(tmp_path):
    now = [NOW]
    store = Store(tmp_path / "pilot.db", lambda: now[0])
    refresh.run_refresh(store, [BACKUP], mode="scheduled", fetch=lambda _: BODY)
    initial = store.recent_official(cutoff=NOW + 1)
    now[0] += refresh.REFRESH_INTERVAL + 1
    calls = []

    def fetch(url):
        calls.append(url)
        raise official.FeedError("HTTP 429.", kind="throttled", retry_after=now[0] + 7200)

    refresh.run_refresh(store, [BACKUP], mode="scheduled", fetch=fetch)
    refresh.run_refresh(store, PRIMARY, mode="scheduled", fetch=blocked)
    result = refresh.run_refresh(store, [*PRIMARY, BACKUP], mode="scheduled", fetch=fetch)
    assert result["skipped"] == {**dict.fromkeys(PRIMARY, "suspended"), BACKUP: "backoff"}
    assert calls == [URL[BACKUP]]
    assert store.recent_official() == initial

def test_route_matrix_distinguishes_reachability_from_releases(tmp_path):
    from quant_agent.research.news_desk.resilience import route_matrix

    store = Store(tmp_path / "pilot.db", lambda: NOW)
    refresh.run_refresh(store, PRIMARY, mode="scheduled", fetch=blocked)
    refresh.run_refresh(store, [BACKUP], mode="scheduled", fetch=lambda _: b'{"feed":[]}')
    matrix = route_matrix(store.sources("official"), NOW)
    assert len(matrix["publishers"]) == 8 and len(matrix["routes"]) == 13
    assert matrix["routes"][BACKUP]["availability"] == "empty"
    assert matrix["routes"][BACKUP]["observation"] == "recent"
    bls = matrix["publishers"]["bls"]["coverage"]
    assert bls["employment"]["reachable_routes"] == [BACKUP]
    assert bls["inflation"]["reachable_routes"] == [BACKUP]
    assert bls["inflation"]["release_arrival"] == "unverified"
    later = route_matrix(store.sources("official"), NOW + 3 * 3600 + 1)
    assert later["routes"][BACKUP]["observation"] == "stale"
    assert not later["publishers"]["bls"]["coverage"]["inflation"]["reachable_routes"]
    assert later["routes"]["bls-cpi"]["availability"] == "suspended"


def test_operator_disabled_backup_never_requested(tmp_path):
    store = Store(tmp_path / "pilot.db", lambda: NOW)
    refresh.run_refresh(store, PRIMARY, mode="scheduled", fetch=blocked)
    store.path.with_name(store.path.name + ".disabled-sources.json").write_text(json.dumps([BACKUP]))
    calls = []

    def fetch(url):
        calls.append(url)
        return feed(rss(FED))

    result = refresh.run_refresh(store, ["fed-monetary", *PRIMARY, BACKUP], mode="scheduled", fetch=fetch)
    assert calls == [URL["fed-monetary"]]
    assert result["skipped"][BACKUP] == "policy_disabled"
