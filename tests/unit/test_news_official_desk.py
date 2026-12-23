from io import BytesIO
import hashlib
import json
from queue import Queue
import subprocess
from threading import Thread
from urllib.error import HTTPError
from uuid import uuid4

import pytest

from quant_agent.research.news_desk import official, refresh
from quant_agent.research.news_desk.fixtures import collect
from quant_agent.research.news_desk.store import Store
from quant_agent.research.news_desk.worker import Worker, evaluate
from test_news_desk_entrypoint import call, command


FED = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261204a.htm"
ECB = "https://www.ecb.europa.eu/press/pr/date/2026/html/ecb.pr261204~feed12.en.html"
STATCAN = "https://www.statcan.gc.ca/daily-quotidien/261204/dq261204a-eng.htm"
RBA = "https://www.rba.gov.au/media-releases/2026/mr-26-34.html"
FAO = "https://www.fao.org/newsroom/detail/fao-food-price-index-declines-in-november/en"
BCREG = "https://www.federalreserve.gov/newsevents/pressreleases/bcreg20261217a.htm"
EMPSIT = "https://www.bls.gov/news.release/archives/empsit_12042026.htm"
ARTICLE = "Example Rail policy release"
NOW = 1_797_000_000
ANCHORS = ("fed-monetary", "ecb-press")


def rss(url, title=ARTICLE, extra=""):
    return (f"<item><title>{title}</title><link>{url}</link><description>discard me</description>"
            f"<pubDate>Fri, 04 Dec 2026 15:05:06 GMT</pubDate>{extra}</item>")


def feed(*entries):
    return ("<rss><channel>" + "".join(entries) + "</channel></rss>").encode()


def official_items():
    payloads = {official.OFFICIAL["fed-monetary"]["feed"]: feed(rss(FED)),
                official.OFFICIAL["ecb-press"]["feed"]: feed(rss(ECB))}
    return official.collect_official(list(ANCHORS), payloads.__getitem__, lambda: NOW)


def wave_payloads():
    def daily_entry(url, title):
        return f"""<entry><title type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml">{title}</div></title>
          <link href="{url}"/><updated>2026-12-07T09:00:00-05:00</updated>
          <summary>discard me</summary></entry>"""

    headline = 'Labour Force Survey, <span class="refper">November 2026</span>'
    return {
        "statcan-labour": ("""<feed xmlns="http://www.w3.org/2005/Atom">"""
                          + daily_entry(STATCAN, headline) * 2
                          + daily_entry(STATCAN + '?track=1', headline)
                          + daily_entry(STATCAN.replace("/dq261204a", "/dq261205a"), headline)
                          + daily_entry(STATCAN, "<script>discard me</script>")
                          + daily_entry("https://www.statcan.gc.ca/cgi-bin/IPS/display", headline)
                          + "</feed>").encode(),
        "rba-media": f"""<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
          xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">
          <channel/><item><title>Payments system review</title><link>{RBA}</link>
          <dc:date>2026-12-09T11:30+10:00</dc:date></item>
          <item><title>Off path</title><link>{RBA.replace('/2026/', '/2025/')}</link></item></rdf:RDF>""".encode(),
        "fao-news": feed(rss(FAO, "Food prices in November"),
                         rss(FAO + "#details"), rss(FAO.replace("/newsroom/", "/stories/")),
                         rss(FAO.replace("www.fao.org", "www.fao.org.example")),
                         rss(FAO, extra='<atom:author xmlns:atom="http://www.w3.org/2005/Atom">'
                                        '<atom:name>Other publisher</atom:name></atom:author>')),
    }


def test_worldwide_feed_adapters_preserve_source_identity_and_attribution(tmp_path):
    from quant_agent.research.news_desk.refresh import run_refresh

    payloads = {official.OFFICIAL[key]["feed"]: value for key, value in wave_payloads().items()}
    clock = [NOW]
    store = Store(tmp_path / "worldwide.db", lambda: clock[0])
    selected = list(wave_payloads())
    result = run_refresh(store, selected, mode="scheduled", fetch=payloads.__getitem__)
    assert result["added"] == 3 and result["status"] == "ok"
    assert [result["sources"][key]["rejected"] for key in selected] == [4, 1, 4]
    clock[0] += 1
    canada = store.list_articles(corpus="official", topic="Labour", region="Canada")[0]
    assert canada["title"] == "Labour Force Survey, November 2026"
    assert canada["url"] == STATCAN and canada["content"] == ""
    assert canada["time_precision"] == "date" and canada["raw_time"] == "2026-12-04"
    citation = evaluate(store, canada["id"], clock[0])["source"]
    assert citation["publisher"] == "Statistics Canada" and citation["url"] == STATCAN
    assert "The Daily, 2026-12-04" in citation["attribution"]
    australia = store.list_articles(corpus="official", region="Australia")[0]
    assert australia["url"] == RBA and australia["published"] == 1796779800
    assert australia["attribution"] == "Source: Reserve Bank of Australia 2026."
    assert store.list_articles("industry", corpus="official", topic="Food and agriculture")[0]["url"] == FAO
    again = run_refresh(store, list(reversed(selected)), fetch=payloads.__getitem__)
    assert again["added"] == 0
    assert store.list_articles(corpus="official", region="Canada") == [canada]


def test_worldwide_filters_apply_before_the_global_limit_and_intersect_search(tmp_path):
    fed_items, fed_statuses = official_items()
    fed = fed_items[0]
    leading_rows = [{**fed, "article_id": f"fed-{i}", "title": ARTICLE + str(i), "score": 1.0}
                    for i in range(105)]
    sources = wave_payloads()
    items, statuses = official.collect_official(list(sources), lambda url: sources["statcan-labour"]
        if "/n1/rss/" in url else feed(), lambda: NOW)
    store = Store(tmp_path / "filters.db", lambda: NOW)
    store.ingest(leading_rows + items, {**fed_statuses, **statuses})
    options = {"corpus": "official", "cutoff": NOW + 1}
    assert len(store.list_articles(**options)) == 100
    assert all(row["source_id"] == "fed-monetary" for row in store.list_articles(**options))
    filters = {"region": "Canada", "source": "statcan-labour", "topic": "Labour", "language": "en"}
    rows = store.list_articles(query="labour", **options, **filters)
    assert [row["url"] for row in rows] == [STATCAN]
    assert store.list_articles(query="rail", **options, **filters) == []
    assert store.list_articles(**options, topic="Labour", region="Australia") == []
    assert store.list_articles(corpus="demo", **filters) == []


def test_official_receives_only_selected_feeds_and_admits_issuer_press_paths():
    atom = f"""<feed xmlns="http://www.w3.org/2005/Atom">
      <entry><title>ECB &amp; its decisions</title><link href="{ECB.replace('/press/', '//press/')}"/>
      <published>2026-12-04</published><summary>discard me</summary></entry>
      <entry><title>Speech</title><link href="{ECB.replace('/press/pr/', '/press/key/')}"/></entry>
      <entry><title>Named paper</title><link href="{ECB.replace('ecb.pr', 'ecb.wp')}"/></entry>
      <entry><title>Outside agency</title><link href="{ECB.replace('www.ecb.europa.eu', 'example.org')}"/></entry>
      <entry><title>Third party</title><link href="{ECB}"/><author>
        <name>Other author</name></author></entry>
    </feed>""".encode()
    requests = []

    def fetch(url):
        requests.append(url)
        return atom

    assert official.collect_official([], fetch) == ([], {})
    with pytest.raises(ValueError):
        official.collect_official(["fed-monetary", "https://example.org"], fetch)
    assert requests == []
    items, status = official.collect_official(["ecb-press", "ecb-press"], fetch, lambda: NOW)
    assert requests == [official.OFFICIAL["ecb-press"]["feed"]]
    assert len(items) == 1
    assert items[0]["title"] == "ECB & its decisions"
    assert items[0]["url"] == ECB
    assert items[0]["content"] == ""
    assert items[0]["published"] is None
    assert items[0]["time_precision"] == "date"
    assert items[0]["score_as_of"] == NOW
    assert status["ecb-press"]["rejected"] == 4
    assert "discard me" not in json.dumps(items)


@pytest.mark.parametrize("bad", [
    b'<!DOCTYPE rss SYSTEM "https://example.org/ignored"><rss><channel /></rss>',
    b"<html><channel /></html>",
    b"<rss><channel></rss>",
    b"<rss><channel>" + b"<item />" * 101 + b"</channel></rss>",
])
def test_bad_xml_and_successful_empty_feed_have_independent_health(bad):
    def fetch(url):
        return bad if "federalreserve.gov" in url else feed()

    items, status = official.collect_official(list(official.OFFICIAL), fetch, lambda: NOW)
    assert not items
    assert status["fed-monetary"]["status"] == "failed"
    assert status["ecb-press"]["status"] == "empty"
    assert status["ecb-press"]["last_valid_observation"] == NOW


def test_transport_does_not_redirect_or_retry_and_caps_body(monkeypatch):
    requested = []

    class Sample(BytesIO):
        status = 200
        headers = {}

    class FakeOpener:
        def open(self, request, timeout):
            requested.append(request.full_url)
            assert timeout == official.TIMEOUT
            if len(requested) == 1:
                raise HTTPError(request.full_url, 302, "Moved", {}, BytesIO())
            return Sample(b"x" * (official.MAX_BYTES + 1))

    def opener(handler):
        assert handler.redirect_request(None, None, 302, "Moved", {}, ECB) is None
        return FakeOpener()

    monkeypatch.setattr(official, "build_opener", opener)
    with pytest.raises(official.FeedError, match="registry"):
        official.fetch_feed(ECB)
    feed_url = official.OFFICIAL["ecb-press"]["feed"]
    with pytest.raises(official.FeedError, match="HTTP 302"):
        official.fetch_feed(feed_url)
    assert requested == [feed_url]
    with pytest.raises(official.FeedError, match="2 MiB"):
        official.fetch_feed(feed_url)
    assert requested == [feed_url, feed_url]


def test_scores_citations_cutoffs_dedupe_failure_history_and_privacy(tmp_path):
    clock = [NOW]
    store = Store(tmp_path / "mixed.db", lambda: clock[0])
    store.ingest(*collect(["demo-fin"]))
    items, statuses = official_items()
    assert store.ingest(items, statuses)["added"] == 2
    assert store.ingest(items, statuses)["added"] == 0
    assert store.list_articles(corpus="official") == []
    clock[0] += 1
    assert len(store.list_articles(query="rail")) == 2
    rows = store.list_articles(query="rail", corpus="official")
    assert len(rows) == 2
    fed = next(row for row in rows if row["source_id"] == "fed-monetary")
    assert fed["published"] < fed["first_observed"]
    result = evaluate(store, fed["id"], clock[0])
    assert result["source"]["basis"] == "headline"
    assert result["source"]["excerpt"] == ARTICLE
    assert result["source"]["publisher"] == "Federal Reserve Board"
    assert result["source"]["url"] == FED
    assert [row["source_id"] for row in result["related"]] == ["ecb-press"]
    demo = store.list_articles()[0]
    assert all(row["source_id"] == "demo-fin" for row in evaluate(store, demo["id"], clock[0])["related"])

    def mixed_fetch(url):
        if "federalreserve.gov" in url:
            return feed(rss(FED, ARTICLE + " corrected"))
        raise official.FeedError("HTTP 429.")

    cutoff = clock[0]
    store.ingest(*official.collect_official(list(official.OFFICIAL), mixed_fetch, lambda: clock[0]))
    assert [row["revision"] for row in store.list_articles(corpus="official", cutoff=cutoff)] == [1, 1]
    clock[0] += 1
    assert {row["revision"] for row in store.list_articles(corpus="official")} == {1, 2}
    ecb = next(row for row in store.sources("official") if row["id"] == "ecb-press")
    assert ecb["status"] == "failed" and ecb["error"] == "HTTP 429."
    assert ecb["last_attempt"] == cutoff and ecb["last_valid_observation"] == NOW
    assert not store.consent()
    assert store.list_articles("saved", corpus="official") == []
    store.consent(True)
    job = str(uuid4())
    store.enqueue(job, fed["id"])
    Worker(store).step()
    assert store.job(job)["result"]["source"]["excerpt"] == ARTICLE
    store.delete_personal()
    assert store.list_articles("saved", corpus="official") == []
    assert len(store.list_articles(corpus="official")) == 2


def test_actual_entrypoint_handles_isolated_corpora_and_empty_sync(tmp_path):
    db = tmp_path / "official.db"
    args, env = command(db, "sync-official")
    empty = subprocess.run(args, env=env, capture_output=True, check=True, timeout=8)
    assert json.loads(empty.stdout) == {"added": 0, "sources": {}}
    assert not db.exists()
    args, env = command(db, "sync-official", "--sources", "https://unapproved.example")
    invalid = subprocess.run(args, env=env, capture_output=True, timeout=8)
    assert invalid.returncode == 2 and not db.exists()
    store = Store(db)
    store.ingest(*official_items())
    store.ingest(*collect(["demo-fin"]))
    args, env = command(db, "serve", "--port", "0", "--corpus", "official")
    with subprocess.Popen(args, env=env, stdout=subprocess.PIPE, text=True) as process:
        try:
            output = Queue()
            Thread(target=lambda: output.put(process.stdout.readline()), daemon=True).start()
            url = output.get(timeout=8).strip()
            assert url.startswith("http://127.0.0.1:")
            state = call(url, "api/v1/state")
            assert state["corpus"] == "official"
            assert not state["consent"]
            assert call(url, "api/v1/refresh", {"sources": []}, state["token"])["added"] == 0
            call(url, "api/v1/refresh", {"sources": ["demo-fin"]}, state["token"], 400)
            rows = call(url, "api/v1/articles")
            assert {row["source_id"] for row in rows} == set(ANCHORS)
            assert call(url, "api/v1/articles?region=Euro+area&topic=Central+banking&source=ecb-press") == [
                row for row in rows if row["source_id"] == "ecb-press"]
            assert call(url, "api/v1/articles?source=ecb-press&region=Canada") == []
            path = f"api/v1/articles/{rows[0]['id']}"
            assert call(url, path)["content_basis"] == "headline_only"
            call(url, path + "?corpus=demo", status=404)
            read = {"revision_id": rows[0]["id"]}
            assert call(url, "api/v1/analyze", read, state["token"])["source"]["basis"] == "headline"
            call(url, "api/v1/analyze", {**read, "corpus": "demo"}, state["token"], 404)
            assert {row["source_id"] for row in call(url, "api/v1/articles?corpus=demo")} == {"demo-fin"}
        finally:
            process.terminate()
            process.wait(timeout=6)


def later(item):
    return item.replace("Fri, 04 Dec 2026 15:05:06 GMT", "Fri, 25 Dec 2026 15:05:06 GMT")


def test_banking_regulatory_feed_uses_its_own_path_and_cannot_repeat_monetary_releases():
    corrected = BCREG.replace("bcreg20261217a", "bcreg20261217b")
    listed = feed(
        rss(BCREG, "Board invites comment on a proposal"),
        rss(BCREG, "Board invites comment on a proposal"),  # the same release listed twice
        rss(corrected, "Agencies issue final rules"),
        rss(FED),  # a monetary release in this list
        rss(BCREG.replace("/pressreleases/", "/pressreleases/other/")),
        rss(BCREG.replace("https://", "http://")),
        rss(BCREG.replace("www.federalreserve.gov", "www.federalreserve.gov.example.org")),
        rss(BCREG, extra='<author><name>Other publisher</name></author>'),
        rss(BCREG, "<script>discard me</script>"))
    items, status = official.collect_official(["fed-bcreg"], lambda url: listed, lambda: NOW)
    assert [item["url"] for item in items] == [BCREG, corrected]
    assert items[0]["published"] == 1796396706 and items[0]["time_precision"] == "full"
    assert {item["section"] for item in items} == {"Official press releases"}
    assert all(tuple(item["blocks"]) == ("macro", "government") for item in items)
    # The Board asks users to cite it as the source; the citation is fixed, not taken from the release.
    assert {item["attribution"] for item in items} == {"Source: Federal Reserve Board."}
    health = status["fed-bcreg"]
    assert (health["status"], health["accepted"], health["rejected"]) == ("ok", 2, 6)
    assert health["rejections"] == {"duplicate": 1, "off_path": 4, "byline": 1, "no_title": 1}
    # A release is accepted by the list whose path rule names it, never by both.
    assert official.release_url(BCREG, official.OFFICIAL["fed-monetary"]) is None
    assert official.release_url(FED, official.OFFICIAL["fed-bcreg"]) is None
    assert "fed-bcreg" in refresh.SCHEDULED_SOURCES


def test_banking_regulatory_feed_empty_broken_first_304_future_and_correction(tmp_path):
    when = [NOW]
    store = Store(tmp_path / "bcreg.db", lambda: when[0])

    def collect(payload, at=NOW):
        return official.collect_official(["fed-bcreg"], lambda url: payload, lambda: at)[1]["fed-bcreg"]

    assert collect(feed())["status"] == "empty"
    broken = collect(b"<html><channel /></html>")
    assert (broken["status"], broken["failure_kind"], broken["stage"]) == ("failed", "invalid_feed", "parse")
    first = collect(official.FeedReply(None, {"etag": '"x"'}))
    assert (first["status"], first["error"]) == ("failed", "Unexpected unchanged response.")
    future = BCREG.replace("20261217a", "20261225a")
    items, status = official.collect_official(["fed-bcreg"], lambda url: feed(rss(BCREG), later(rss(future))), lambda: NOW)
    assert store.ingest(items, status)["added"] == 2
    when[0] += 1
    assert [row["url"] for row in store.list_articles(corpus="official")] == [BCREG]
    when[0] = 1798211107  # 2026-12-25T15:05:07Z, after the later release
    assert sorted(row["url"] for row in store.list_articles(corpus="official")) == sorted([BCREG, future])
    when[0] += 1
    items, status = official.collect_official(
        ["fed-bcreg"], lambda url: feed(rss(BCREG, "Corrected title"), later(rss(future))), lambda: when[0])
    assert store.ingest(items, status)["added"] == 1
    when[0] += 1
    rows = {row["url"]: row for row in store.list_articles(corpus="official")}
    assert (rows[BCREG]["revision"], rows[BCREG]["title"]) == (2, "Corrected title")
    assert rows[future]["revision"] == 1 and rows[future]["article_id"] != rows[BCREG]["article_id"]


def test_banking_regulatory_feed_rate_limit_and_timeout_back_off_like_other_sources(tmp_path):
    when = [NOW]
    store = Store(tmp_path / "bcreg-backoff.db", lambda: when[0])

    def limited(url):
        raise official.FeedError("HTTP 429.", kind="throttled", retry_after=NOW + 5400, stage="http",
                                 detail="status", http_status=429)

    stuck = refresh.run_refresh(store, ["fed-bcreg"], fetch=limited)["sources"]["fed-bcreg"]
    assert (stuck["next_retry"], stuck["http_status"], stuck["stage"]) == (NOW + 5400, 429, "http")
    when[0] = NOW + 100

    def slow(url):
        raise official.FeedError("Connection or response read failed.", kind="transient", stage="connect", detail="timeout")

    assert refresh.run_refresh(store, ["fed-bcreg"], fetch=slow)["skipped"] == {"fed-bcreg": "backoff"}
    when[0] = NOW + 5400
    timed_out = refresh.run_refresh(store, ["fed-bcreg"], fetch=slow)["sources"]["fed-bcreg"]
    assert (timed_out["failure_kind"], timed_out["stage"], timed_out["detail"]) == ("transient", "connect", "timeout")
    assert timed_out["next_retry"] == when[0] + 1800 and timed_out["consecutive_failures"] == 2
    # The source recovers after its backoff has expired.
    when[0] += 1800
    assert refresh.run_refresh(store, ["fed-bcreg"], fetch=lambda url: feed(rss(BCREG)))
    health = next(row for row in store.sources("official") if row["id"] == "fed-bcreg")
    assert not health["consecutive_failures"] and health["suspended"] is False


def atom(url, title="Nov. payroll employment (-6,000) essentially unchanged; jobless rate (4.0%) changes little",
         published="2026-12-04T07:57:35.779-05:00", extra=""):
    return (f'<entry><title>{title}</title><link rel="alternate" href="{url}"/><id>{url}</id>'
            f'<published>{published}</published><updated>{published}</updated>'
            f'<category term="Employment Situation"/><content type="html">discard me</content>{extra}</entry>')


def atom_feed(*entries):
    return ('<feed xmlns="http://www.w3.org/2005/Atom"><title>Employment Situation</title>'
            '<rights>US Bureau of Labor Statistics</rights>'
            '<author><name>Bureau of Labor Statistics Publications</name></author>'
            + "".join(entries) + "</feed>").encode()


@pytest.mark.parametrize("source_id,url,body,citation", [
    ("fed-bcreg", BCREG, feed(rss(BCREG)), "Source: Federal Reserve Board."),
    ("bls-empsit", EMPSIT, atom_feed(atom(EMPSIT)), "Source: U.S. Bureau of Labor Statistics."),
    ("fed-enforcement", BCREG.replace("bcreg", "enforcement"),
     feed(rss(BCREG.replace("bcreg", "enforcement"))), "Source: Federal Reserve Board."),
    ("bls-cpi", "https://www.bls.gov/news.release/archives/cpi_12102026.htm",
     atom_feed(atom("https://www.bls.gov/news.release/archives/cpi_12102026.htm", "Consumer Price Index",
                    "2026-12-10T08:30:00-05:00")), "Source: U.S. Bureau of Labor Statistics."),
])
def test_newly_enrolled_sources_pause_disable_and_recover(tmp_path, source_id, url, body, citation):
    when = [NOW]
    path = tmp_path / "enrolled.db"
    mode = "scheduled" if source_id in refresh.SCHEDULED_SOURCES else "manual"

    def reopen():
        return Store(path, lambda: when[0])

    def fetch(address):
        assert address == official.OFFICIAL[source_id]["feed"]
        return body

    def denied(address):
        raise official.FeedError("HTTP 403.", kind="blocked")

    first = refresh.run_refresh(reopen(), [source_id], mode=mode, fetch=fetch)
    assert first["added"] == 1 and first["status"] == "ok"
    when[0] += refresh.REFRESH_INTERVAL + 1
    cached = reopen().recent_official()
    assert len(cached) == 1 and cached[0]["url"] == url and cached[0]["attribution"] == citation
    assert refresh.run_refresh(reopen(), [source_id], mode=mode, fetch=denied)["status"] == "failed"
    assert refresh.run_refresh(reopen(), [source_id], mode=mode, fetch=fetch)["skipped"] == {
        source_id: "suspended"}
    assert reopen().recent_official() == cached
    policy = path.with_name(path.name + ".disabled-sources.json")
    policy.write_text(json.dumps([source_id]), encoding="utf8")
    assert refresh.run_refresh(reopen(), [source_id], resume=True, fetch=fetch)["skipped"] == {
        source_id: "policy_disabled"}
    policy.write_text("[]", encoding="utf8")
    recovered = refresh.run_refresh(reopen(), [source_id], resume=True, fetch=fetch)
    assert recovered["status"] == "ok" and recovered["added"] == 0
    when[0] += refresh.REFRESH_INTERVAL + 1
    assert refresh.run_refresh(reopen(), [source_id], mode=mode, fetch=fetch)["status"] == "ok"
    assert reopen().recent_official() == cached


@pytest.mark.parametrize("source_id,url,body", [
    ("fed-enforcement", BCREG.replace("bcreg", "enforcement"),
     feed(rss(BCREG.replace("bcreg", "enforcement"), "Original notice"))),
    ("bls-cpi", "https://www.bls.gov/news.release/archives/cpi_12102026.htm",
     atom_feed(atom("https://www.bls.gov/news.release/archives/cpi_12102026.htm", "Original notice",
                    "2026-12-10T08:30:00-05:00"))),
])
def test_admission_unchanged_replay_and_correction(tmp_path, source_id, url, body):
    when = [NOW]
    path = tmp_path / "admission.db"
    validators = {"etag": '"stable"'}
    mode = "scheduled" if source_id in refresh.SCHEDULED_SOURCES else "manual"

    def poll(reply):
        def fetch(address):
            assert address == official.OFFICIAL[source_id]["feed"]
            return reply
        result = refresh.run_refresh(Store(path, lambda: when[0]), [source_id], mode=mode, fetch=fetch)
        when[0] += refresh.REFRESH_INTERVAL + 1
        return result

    first = poll(official.FeedReply(None, validators))
    assert first["status"] == "failed"
    assert poll(official.FeedReply(body, validators))["added"] == 1
    unchanged = poll(official.FeedReply(None, validators))
    assert unchanged["status"] == "ok" and unchanged["added"] == 0
    assert unchanged["sources"][source_id]["unchanged"]
    assert poll(official.FeedReply(body, validators))["added"] == 0
    corrected = body.replace(b"Original notice", b"Corrected notice")
    assert poll(official.FeedReply(corrected, {"etag": '"corrected"'}))["added"] == 1
    rows = Store(path, lambda: when[0], read_only=True).recent_official()
    assert len(rows) == 1 and rows[0]["url"] == url
    assert rows[0]["revision"] == 2 and rows[0]["title"] == "Corrected notice"


def test_enforcement_uses_disjoint_fixed_paths_and_citation():
    enforcement = BCREG.replace("bcreg", "enforcement")
    body = feed(rss(enforcement), rss(enforcement), rss(BCREG), rss(FED),
                rss(enforcement + "?tracking=1"), rss(enforcement.replace("https://", "http://")),
                rss(enforcement, extra="<author>Other publisher</author>"))
    items, statuses = official.collect_official(["fed-enforcement"], lambda url: body, lambda: NOW)
    assert [item["url"] for item in items] == [enforcement]
    assert items[0]["attribution"] == "Source: Federal Reserve Board."
    assert statuses["fed-enforcement"]["rejections"] == {"duplicate": 1, "off_path": 4, "byline": 1}
    assert official.release_url(enforcement, official.OFFICIAL["fed-bcreg"]) is None
    assert "fed-enforcement" in refresh.SCHEDULED_SOURCES


def test_cpi_requires_real_archive_day_and_excludes_other_series():
    cpi = "https://www.bls.gov/news.release/archives/cpi_12102026.htm"
    valid = atom(cpi, "Consumer Price Index", "2026-12-10T08:30:00-05:00")
    body = atom_feed(valid, valid, atom(EMPSIT), atom(cpi.replace("1210", "1211"), published="2026-12-10T08:30:00-05:00"),
                     atom(cpi.replace("1210", "0230"), published="2026-02-28T08:30:00-05:00"),
                     atom(cpi, published="2026-12-10"), atom(cpi.replace("https://", "http://")),
                     atom(cpi, extra="<author><name>Other publisher</name></author>"))
    items, statuses = official.collect_official(["bls-cpi"], lambda url: body, lambda: NOW)
    assert [item["url"] for item in items] == [cpi]
    assert items[0]["attribution"] == "Source: U.S. Bureau of Labor Statistics."
    assert items[0]["time_precision"] == "full" and items[0]["content"] == ""
    assert statuses["bls-cpi"]["rejections"] == {"duplicate": 1, "off_path": 2, "bad_date": 3, "byline": 1}
    assert official.release_url(cpi, official.OFFICIAL["bls-empsit"]) is None
    assert "bls-cpi" in refresh.SCHEDULED_SOURCES


def bls_social_post(key, release, title="National release result", created="2026-12-04T13:31:10Z"):
    stub = " www.bls.gov/news.release..."
    text = title + stub + " #BLSData"
    link_start = len((title + " ").encode("utf-8"))
    link_end = len((title + stub).encode("utf-8"))
    return {"post": {"uri": f"at://{official.BLS_SOCIAL_DID}/app.bsky.feed.post/{key}",
                     "author": {"did": official.BLS_SOCIAL_DID},
                     "record": {"$type": "app.bsky.feed.post", "text": text, "createdAt": created,
                                "facets": [{"index": {"byteStart": link_start, "byteEnd": link_end},
                                            "features": [{"$type": "app.bsky.richtext.facet#link", "uri": release}]},
                                           {"index": {"byteStart": link_end + 1, "byteEnd": len(text.encode("utf-8"))},
                                            "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": "BLSData"}]}]}}}


def test_bls_social_only_accepts_original_national_release_alerts():
    from copy import deepcopy
    key = "3n3tvlyaxh22z"
    employment = bls_social_post(key, official.BLS_RELEASE_LINKS["bls-empsit"], "Employment – latest result")
    cpi_url = "https://www.bls.gov/news.release/archives/cpi_11102026.htm"
    cpi = bls_social_post("3mzxkejqbik2a", cpi_url, "CPI result", "2026-11-10T13:30:29Z")
    forged = deepcopy(employment)
    forged["post"]["author"]["did"] = "did:plc:someoneelse"
    wrong_uri = deepcopy(employment)
    wrong_uri["post"]["uri"] = wrong_uri["post"]["uri"].replace(official.BLS_SOCIAL_DID, "did:plc:someoneelse")
    repost = deepcopy(employment)
    repost["reason"] = {"$type": "app.bsky.feed.defs#reasonRepost"}
    reply = deepcopy(employment)
    reply["post"]["record"]["reply"] = {}
    malformed = deepcopy(employment)
    malformed["post"]["record"]["facets"][0]["index"]["byteEnd"] = 9999
    evil = bls_social_post(key, "https://www.bls.gov.evil.example/news.release/empsit.nr0.htm")
    other = bls_social_post(key, "https://www.bls.gov/news.release/archives/laus_12042026.htm")
    future = bls_social_post(key, official.BLS_RELEASE_LINKS["bls-empsit"], created="2027-01-01T13:31:00Z")
    early = bls_social_post(key, official.BLS_RELEASE_LINKS["bls-empsit"], created="2026-12-04T13:29:00Z")
    misplaced = bls_social_post(key, cpi_url)
    body = json.dumps({"feed": [employment, employment, cpi, forged, wrong_uri, repost, reply,
                                  malformed, evil, other, future, early, misplaced]}).encode()
    items, status = official.collect_official(["bls-social"], lambda url: body, lambda: NOW)
    assert [x["title"] for x in items] == ["Employment – latest result", "CPI result"]
    assert items[0]["url"] == f"https://bsky.app/profile/{official.BLS_SOCIAL_DID}/post/{key}"
    assert items[0]["original_release_url"] == official.BLS_RELEASE_LINKS["bls-empsit"]
    assert items[0]["release_family"] == "bls-empsit" and "event_id" not in items[0]
    assert items[1]["event_id"] == "bls-cpi:" + hashlib.sha256(cpi_url.encode()).hexdigest()
    assert all(x["content"] == "" and x["attribution"] == official.OFFICIAL["bls-social"]["attribution"] for x in items)
    assert status["bls-social"]["rejections"] == {"duplicate": 1, "not_original": 3, "bad_fields": 1,
        "bad_facet": 1, "off_topic": 2, "bad_time": 1, "before_release_time": 1, "bad_date": 1}


def test_bls_social_runs_independently_of_suspended_rss(tmp_path):
    when = [NOW]
    store = Store(tmp_path / "bls-backup.db", lambda: when[0])
    primaries = ["bls-empsit", "bls-cpi"]
    feed_url = official.OFFICIAL["bls-social"]["feed"]
    post = bls_social_post("3n3tvlyaxh22z", official.BLS_RELEASE_LINKS["bls-empsit"])
    body = json.dumps({"feed": [post]}).encode()

    def refused(url):
        raise official.FeedError("HTTP 403.", kind="blocked")

    assert refresh.run_refresh(store, primaries, mode="scheduled", fetch=refused)["status"] == "failed"
    calls = []

    def fetch(url):
        calls.append(url)
        assert url == feed_url
        return body

    result = refresh.run_refresh(store, primaries + ["bls-social"], mode="scheduled", fetch=fetch)
    assert result["status"] == "ok" and result["added"] == 1
    assert result["skipped"] == dict.fromkeys(primaries, "suspended")
    assert calls == [feed_url]
    assert refresh.run_refresh(store, ["bls-social"], mode="scheduled", fetch=fetch)["skipped"] == {
        "bls-social": "not_due"}
    when[0] += refresh.REFRESH_INTERVAL + 1
    assert refresh.run_refresh(store, ["bls-social"], mode="scheduled", fetch=fetch)["added"] == 0
    assert len(store.recent_official()) == 1
    assert refresh.run_refresh(store, ["bls-social"], mode="scheduled", fetch=fetch)["skipped"] == {
        "bls-social": "not_due"}


def test_employment_situation_feed_keeps_its_release_day_and_rejects_other_families():
    november = EMPSIT.replace("12042026", "11062026")
    listed = atom_feed(
        atom(EMPSIT), atom(EMPSIT),  # the same release listed twice
        atom(november, "Payroll employment rises by 165,000 in October", "2026-11-06T07:50:31.965-05:00"),
        atom(EMPSIT.replace("12042026", "12052026")),  # the link day differs from the publication date
        atom(EMPSIT, published="2026-12-04"),  # a day is not a release instant
        atom(EMPSIT.replace("empsit_", "cpi_")),  # another release family
        atom(EMPSIT.replace("/news.release/archives/", "/news.release/")),  # the rolling page, not a dated release
        atom(EMPSIT.replace("https://", "http://")),
        atom(EMPSIT.replace("www.bls.gov", "www.bls.gov.example.org")),
        atom(EMPSIT, extra="<author><name>Other publisher</name></author>"))
    items, status = official.collect_official(["bls-empsit"], lambda url: listed, lambda: NOW)
    # Newest first only because the feed lists it first; the store, not the feed, orders releases.
    assert [item["url"] for item in items] == [EMPSIT, november]
    assert items[0]["published"] == 1796389055.779 and items[0]["time_precision"] == "full"
    assert items[0]["raw_time"] == "2026-12-04T07:57:35.779-05:00"  # the release's own offset is retained
    assert items[0]["content"] == "" and items[0]["attribution"] == "Source: U.S. Bureau of Labor Statistics."
    assert items[0]["section"] == "Official press releases" and tuple(items[0]["blocks"]) == ("macro", "government")
    health = status["bls-empsit"]
    assert (health["status"], health["accepted"], health["rejected"]) == ("ok", 2, 7)
    assert health["rejections"] == {"bad_date": 2, "byline": 1, "duplicate": 1, "off_path": 4}
    assert official.release_url(EMPSIT, official.OFFICIAL["statcan-labour"]) is None
    assert "bls-empsit" in refresh.SCHEDULED_SOURCES


def test_employment_situation_feed_empty_broken_first_304_future_and_correction(tmp_path):
    when = [NOW]
    store = Store(tmp_path / "empsit.db", lambda: when[0])

    def collect(payload, at=NOW):
        return official.collect_official(["bls-empsit"], lambda url: payload, lambda: at)[1]["bls-empsit"]

    assert collect(atom_feed())["status"] == "empty"
    broken = collect(b"<html><channel /></html>")
    assert (broken["status"], broken["failure_kind"], broken["stage"]) == ("failed", "invalid_feed", "parse")
    first = collect(official.FeedReply(None, {"etag": '"x"'}))
    assert (first["status"], first["error"]) == ("failed", "Unexpected unchanged response.")
    future = EMPSIT.replace("12042026", "12182026")
    items, status = official.collect_official(
        ["bls-empsit"], lambda url: atom_feed(atom(EMPSIT), atom(future, published="2026-12-18T08:30:00-05:00")),
        lambda: NOW)
    assert store.ingest(items, status)["added"] == 2
    when[0] += 1
    assert [row["url"] for row in store.list_articles(corpus="official")] == [EMPSIT]
    when[0] = 1797600607  # 2026-12-18T13:30:07Z, after the later release
    assert sorted(row["url"] for row in store.list_articles(corpus="official")) == sorted([EMPSIT, future])
    when[0] += 1
    items, status = official.collect_official(
        ["bls-empsit"], lambda url: atom_feed(atom(EMPSIT, "Corrected title"),
                                              atom(future, published="2026-12-18T08:30:00-05:00")), lambda: when[0])
    assert store.ingest(items, status)["added"] == 1
    when[0] += 1
    rows = {row["url"]: row for row in store.list_articles(corpus="official")}
    assert (rows[EMPSIT]["revision"], rows[EMPSIT]["title"]) == (2, "Corrected title")
    assert rows[future]["revision"] == 1 and rows[future]["article_id"] != rows[EMPSIT]["article_id"]
