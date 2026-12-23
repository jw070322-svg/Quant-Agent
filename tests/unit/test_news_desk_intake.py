"""Structured source gates: synthetic metadata only; no live services in tests."""
from datetime import datetime, timezone
import json
from queue import Queue
import subprocess
from threading import Thread
import time

import pytest

from quant_agent.research.news_desk import official, refresh
from quant_agent.research.news_desk.ranking_review import coverage
from quant_agent.research.news_desk.store import Store, event_key
from quant_agent.research.news_desk.worker import evaluate
from test_news_desk_entrypoint import call, command
from test_news_official_desk import FED, feed, rss

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc).timestamp()
NEW = ("hkma-en", "hkma-tc", "ons-published")
ONS_URI = "/releases/example-uk-statistics"


def hkma(lang="eng", release_id="20261209-1", title="Example Policy Announcement", date="2026-12-09"):
    return {"title": title, "date": date, "link":
            f"https://www.hkma.gov.hk/{lang}/news-and-media/press-releases/2026/12/{release_id}/"}


def hkma_feed(*entries):
    return json.dumps({"header": {"success": True, "err_code": "0000"},
                       "result": {"datasize": len(entries), "records": entries}}).encode()


def ons(**changes):
    uri = changes.pop("uri", ONS_URI)
    return {"uri": uri, "description": {"title": "Example Office Statistics", "published": True,
            "cancelled": False, "postponed": False, "language": "English",
            "release_date": "2026-12-09T09:30:00.000Z", "summary": "MUST NOT RETAIN", **changes}}


def ons_feed(*entries):
    return json.dumps({"releases": entries}).encode()


def collect(source_id, payload, when=NOW):
    return official.collect_official([source_id], lambda _: payload, lambda: when)


def test_hkma_language_release_identity_and_exact_citations(tmp_path):
    shared_title = "Example Policy Announcement"
    en, status = collect("hkma-en", hkma_feed(hkma(), hkma(release_id="20261209-2"), hkma()))
    tc, status2 = collect("hkma-tc", hkma_feed(hkma("chi", title="示例政策公告")))
    fed, status3 = collect("fed-monetary", feed(rss(FED, shared_title)))
    assert len(en) == 2 and len(tc) == 1 and en[0]["title"] == en[1]["title"]
    assert event_key(en[0]) == event_key(tc[0]) != event_key(en[1])
    assert event_key(fed[0]) != event_key(en[0])
    assert en[0]["article_id"] != tc[0]["article_id"]
    assert en[0]["published"] is None and en[0]["raw_time"] == "2026-12-09"
    assert en[0]["time_precision"] == "date" and en[0]["publication_zone"] == "Asia/Hong_Kong"
    assert tc[0]["title"] == "示例政策公告" and tc[0]["language"] == "zh-Hant"
    assert all(row["content"] == "" for row in en + tc)
    clock = [NOW]
    store = Store(tmp_path / "editions.db", lambda: clock[0])
    store.ingest(en + tc + fed, {**status, **status2, **status3})
    clock[0] += 1
    options = {"corpus": "official"}
    assert len(store.list_articles(**options)) == 4  # unchanged document API
    assert len(store.list_articles(**options, group_events=True)) == 3
    assert len(store.list_articles(**options, group_events=True, language="en")) == 3
    zh = store.list_articles(**options, language="zh-Hant", query="政策")[0]
    assert zh["source_id"] == "hkma-tc"
    variants = store.variants(zh, clock[0])
    assert [item["url"] for item in variants] == [hkma()["link"]]
    result = evaluate(store, zh["id"], clock[0])
    assert result["source"]["url"] == hkma("chi")["link"]
    assert result["variants"][0]["url"] == hkma()["link"]
    assert result["variants"][0]["event_id"] == result["source"]["event_id"]
    assert result["source"]["time_precision"] == "date" and "HKMA" in result["source"]["attribution"]
    assert not any(row.get("event_id") == zh["event_id"] for row in result["related"])
    assert store.list_articles(corpus="demo") == []


def test_recent_official_is_bounded_after_visibility_and_before_priority_cap(tmp_path):
    when = [NOW]
    store = Store(tmp_path / "recent.db", lambda: when[0])
    old, statuses = collect("ons-published", ons_feed(ons()))
    # Over 100 higher-scored releases must not crowd a new publication out of the desk.
    older = [dict(old[0], article_id=f"old-{i}", score=1, published=NOW - 86400 - i)
             for i in range(101)]
    future = dict(old[0], article_id="future", published=NOW + 60)
    tomorrow = dict(old[0], article_id="tomorrow", published=None,
                    time_precision="date", raw_time="2026-12-10")
    demo = dict(old[0], source_id="demo-gov", article_id="demo", published=NOW)
    en, english = collect("hkma-en", hkma_feed(hkma()))
    tc, chinese = collect("hkma-tc", hkma_feed(hkma("chi")))
    store.ingest(older + [future, tomorrow, demo] + old + en + tc, {**statuses, **english, **chinese})
    assert store.recent_official() == []
    when[0] += 1
    assert len(store.list_articles(corpus="official")) == 100
    assert all(row["article_id"].startswith("old-") for row in store.list_articles(corpus="official"))
    before = store.recent_official(per_source=1)
    assert [row["source_id"] for row in before] == ["ons-published", "hkma-tc", "hkma-en"]
    assert before[1]["published"] is None and before[1]["raw_time"] == "2026-12-09"
    assert event_key(before[1]) == event_key(before[2])
    updated, statuses = collect("ons-published", ons_feed(ons(title="Correction")))
    store.ingest(updated, statuses)
    when[0] += 1
    assert store.recent_official(per_source=1, cutoff=NOW + 1) == before
    reader = Store(store.path, lambda: when[0], read_only=True)
    assert reader.recent_official(per_source=1)[0]["title"] == "Correction"
    assert reader.recent_official(per_source=2)[-1]["article_id"] == "old-0"
    for limit in [True, 0, 101]:
        with pytest.raises(ValueError):
            reader.recent_official(per_source=limit)


def test_hkma_revision_history_and_cutoff(tmp_path):
    when = [NOW]
    store = Store(tmp_path / "revisions.db", lambda: when[0])
    items, statuses = collect("hkma-en", hkma_feed(hkma()))
    assert store.ingest(items, statuses)["added"] == 1
    when[0] += 1
    before = store.list_articles(corpus="official")[0]
    assert store.ingest(items, statuses)["added"] == 0
    translated, statuses2 = collect("hkma-tc", hkma_feed(hkma("chi", title="示例")))
    changed, statuses3 = collect("hkma-en", hkma_feed(hkma(title="Correction")))
    store.ingest(translated + changed, {**statuses2, **statuses3})
    assert store.variants(before, when[0]) == []
    assert store.detail(before["id"], when[0])["revision_hash"] == before["revision_hash"]
    when[0] += 1
    current = store.list_articles(corpus="official", source="hkma-en")[0]
    assert current["revision"] == 2 and current["article_id"] == before["article_id"]
    assert current["first_observed"] > before["first_observed"]
    assert current["revision_hash"] != before["revision_hash"] and event_key(current) == event_key(before)
    assert len(store.variants(current, when[0])) == 1


@pytest.mark.parametrize("entry", [hkma("chi"), hkma(date="2026-12-10"), hkma(date="2026-12-08"),
    hkma(release_id="20261299-4", date="2026-12-99"), hkma(title="<html>"), hkma(title="bad\u202eid"),
    hkma(title="bad\u200btitle"), hkma(title="bad\u0007title"), hkma(title=" \u3000 "),
    {**hkma(), "link": hkma()["link"] + "?tracking=1"},
    {**hkma(), "link": hkma()["link"].replace("https:", "http:")},
    {**hkma(), "link": hkma()["link"].replace("www.hkma.gov.hk", "www.hkma.gov.hk.example.org")},
    {**hkma(), "date": None}, None])
def test_hkma_rejects_unverified_rows(entry):
    items, status = collect("hkma-en", hkma_feed(entry))
    assert items == [] and status["hkma-en"]["rejected"] == 1


def test_ons_published_metadata_and_unknown_language(tmp_path):
    entries = (ons(), ons(uri="/releases/second-uk-statistics", language=None), ons(published=False),
               ons(cancelled=True), ons(postponed=True), ons(release_date="2026-12-09T13:30:00Z"),
               ons(release_date="2026-12-09"), ons(language="Welsh"))
    items, status = collect("ons-published", ons_feed(*entries))
    assert status["ons-published"]["rejected"] == 6
    assert [row["language"] for row in items] == ["en", "und"]
    assert items[0]["published"] == datetime(2026, 12, 9, 9, 30, tzinfo=timezone.utc).timestamp()
    assert items[0]["raw_time"] == "2026-12-09T09:30:00.000Z"
    assert items[0]["time_precision"] == "full" and items[0]["url"] == "https://www.ons.gov.uk" + ONS_URI
    assert "MUST NOT RETAIN" not in json.dumps(items) and "Open Government Licence" in items[0]["attribution"]
    store = Store(tmp_path / "ons.db", lambda: NOW)
    store.ingest(items, status)
    opts = {"corpus": "official", "cutoff": NOW + 1, "region": "United Kingdom"}
    assert len(store.list_articles(**opts)) == 2
    assert [row["language"] for row in store.list_articles(**opts, language="en")] == ["en"]
    assert [row["language"] for row in store.list_articles(**opts, language="und")] == ["und"]


@pytest.mark.parametrize("entry", [ons(published="true"), ons(cancelled=None), ons(postponed=0),
    ons(uri="https://www.ons.gov.uk/releases/elsewhere"), ons(uri="/releases/safe?q=x"),
    ons(uri="/releases/../something"), ons(uri="/release/other"), ons(release_date="2026-12-09T09:30:00"),
    ons(title=17), {"uri": ONS_URI, "description": []}, None])
def test_ons_rejects_unsafe_or_ambiguous_rows(entry):
    rows, status = collect("ons-published", ons_feed(entry))
    assert rows == [] and status["ons-published"]["rejected"] == 1


@pytest.mark.parametrize("source,payload", [
    ("hkma-en", b'{"header":{"success":false,"err_code":"0000"},"result":{"datasize":0,"records":[]}}'),
    ("hkma-en", b'{"header":{"success":true,"err_code":"0000"},"result":{"datasize":3,"records":[]}}'),
    ("hkma-en", hkma_feed(*[hkma()] * 51)), ("ons-published", ons_feed(*[ons()] * 51)),
    ("ons-published", b'{"releases":[],"releases":[]}'), ("ons-published", b'{"releases":{}}'),
    ("ons-published", b'{"releases":[],"took":NaN}'),
    ("ons-published", b'<!doctype html>'), ("hkma-tc", b'\x80')])
def test_schema_failures_do_not_mark_source_valid(source, payload):
    rows, status = collect(source, payload)
    assert rows == [] and status[source]["status"] == "failed"
    assert "last_valid_observation" not in status[source]


def test_new_sources_have_fixed_endpoints_and_manual_budget(tmp_path):
    when = [NOW]
    store = Store(tmp_path / "budget.db", lambda: when[0])
    calls = []

    def get(url):
        calls.append(url)
        return hkma_feed(hkma())

    assert refresh.run_refresh(store, ["hkma-en", "hkma-en"], fetch=get)["added"] == 1
    assert refresh.run_refresh(store, ["hkma-en"], fetch=get)["skipped"] == {"hkma-en": "not_due"}
    when[0] += refresh.REFRESH_INTERVAL
    assert refresh.run_refresh(store, ["hkma-en"], fetch=get)["added"] == 0
    assert calls == ["https://api.hkma.gov.hk/public/press-releases?lang=en&pagesize=50"] * 2
    for url in [calls[0] + "&offset=50", calls[0].replace("https", "http"),
                "https://www.ons.gov.uk/releases/example"]:
        with pytest.raises(official.FeedError):
            official.fetch_feed(url)


def test_rights_stop_blocks_manual_scheduled_and_resume(tmp_path):
    store = Store(tmp_path / "policy.db", lambda: NOW)
    policy = store.path.with_name(store.path.name + ".disabled-sources.json")
    policy.write_text('["hkma-en", "hkma-tc"]', encoding="utf-8")
    def fetch(url):
        pytest.fail("A disabled source must not make a request")

    for mode in ("manual", "scheduled"):
        result = refresh.run_refresh(store, ["hkma-en", "hkma-tc"], mode=mode, resume=True, fetch=fetch)
        assert result["skipped"] == {"hkma-en": "policy_disabled", "hkma-tc": "policy_disabled"}
    policy.write_text('invalid', encoding="utf-8")
    with pytest.raises(ValueError, match="refresh is blocked"):
        refresh.run_refresh(store, ["hkma-en"], fetch=fetch)


def test_coverage_counts_events_and_precision_not_translation_rows(tmp_path):
    en, a = collect("hkma-en", hkma_feed(hkma()))
    tc, b = collect("hkma-tc", hkma_feed(hkma("chi", title="示例")))
    published, c = collect("ons-published", ons_feed(ons(language=None)))
    s = Store(tmp_path / "coverage.db", lambda: NOW)
    s.ingest(en + tc + published, {**a, **b, **c})
    rows, _ = s.review_inputs([NOW + 1], NOW - 1)
    cov = coverage(rows[NOW + 1], [], NOW - 1, NOW + 1)
    assert cov["newly_observed"] == 3 and cov["distinct_events_observed"] == 2
    assert cov["additional_language_editions"] == 1
    assert cov["languages"] == ["en", "und", "zh-Hant"]
    assert cov["event_publication_precision"] == {"date": 1, "full": 1}
    assert cov["event_median_observation_lag_seconds"] == 9000


def test_http_event_projection_and_citation_variants(tmp_path):
    p = tmp_path / "http.db"
    en, a = collect("hkma-en", hkma_feed(hkma()))
    tc, b = collect("hkma-tc", hkma_feed(hkma("chi", title="示例")))
    Store(p, lambda: time.time() - 1).ingest(en + tc, {**a, **b})
    args, env = command(p, "serve", "--port", "0", "--corpus", "official")
    with subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
        try:
            output = Queue()
            Thread(target=lambda: output.put(process.stdout.readline()), daemon=True).start()
            url = output.get(timeout=8).strip()
            rows = call(url, "api/v1/articles")
            assert len(rows) == 2
            grouped = call(url, "api/v1/articles?group=events")
            assert len(grouped) == 1
            data = call(url, "api/v1/articles/" + str(grouped[0]["id"]))
            assert len(data["variants"]) == 1 and data["variants"][0]["event_id"] == data["event_id"]
            assert data["variants"][0]["url"] != data["url"]
            assert call(url, "api/v1/articles?corpus=demo&group=events") == []
        finally:
            process.terminate()
            process.wait(timeout=6)


def test_titles_keep_space_separators_and_lose_only_edge_whitespace():
    # A publisher's title with an ideographic space or a no-break space inside is a real release.
    tc, status = collect("hkma-tc", hkma_feed(hkma("chi", title="金管局\u3000發表\u3000政策聲明")))
    assert [row["title"] for row in tc] == ["金管局\u3000發表\u3000政策聲明"] and status["hkma-tc"]["rejected"] == 0
    rows, status = collect("ons-published", ons_feed(ons(title="  Real household\u00a0incomes \u3000")))
    assert [row["title"] for row in rows] == ["Real household\u00a0incomes"] and status["ons-published"]["rejected"] == 0
    padded, status = collect("hkma-en", hkma_feed(hkma(title=" \u3000Example Policy Announcement\n")))
    assert padded[0]["title"] == "Example Policy Announcement"
    # The RSS path applies the same rule.
    items, status = official.collect_official(["fed-monetary"], lambda url: feed(
        rss(FED, " Food\u00a0prices\u3000in November "), rss(FED, "bad\u202etitle"), rss(FED, "bad\u200btitle"),
        rss(FED, " \u3000 ")), lambda: NOW)
    assert [item["title"] for item in items] == ["Food\u00a0prices\u3000in November"]
    assert status["fed-monetary"]["rejections"] == {"no_title": 3}
    # Edge whitespace alone never makes a new revision of an already stored title.
    assert official.clean_title("Example Policy Announcement") == official.clean_title(" \u3000Example Policy Announcement\u00a0")
