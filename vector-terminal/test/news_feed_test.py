"""Real News Desk modules and loopback handler, isolated database and publishers."""
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import serve_dashboard as dashboard
from news_feed import NewsFeed, checkout, load_modules
from verify_news_desk import RELEASES, SOURCES, rss


@contextmanager
def local_server(feed):
    with (patch.object(dashboard, "NEWS", feed),
          patch.object(dashboard, "snapshot", return_value=[]),
          ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Dashboard) as server):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join(timeout=5)


@contextmanager
def seeded_feed(folder):
    root = checkout()
    official, coordinator, _, store = load_modules(root)
    path = folder / "fixture.sqlite3"
    policy = path.with_name(path.name + ".disabled-sources.json")
    policy.write_text(json.dumps([k for k in coordinator.SCHEDULED_SOURCES if k not in SOURCES]))
    by_feed = {official.OFFICIAL[k]["feed"]: k for k in SOURCES}

    def initial(url):
        return rss(by_feed[url]).replace(b"04 Dec 2026", b"04 Dec 2020")

    def failed(url, validators):
        if url not in by_feed:
            raise AssertionError("Attempted a disabled feed")
        raise official.FeedError("Test publisher offline")

    # Both feeds are due, but still within two hours of a valid observation.
    db = store.Store(path, lambda: time.time() - 3600)
    with (patch.object(official, "build_opener", side_effect=AssertionError("External request")),
          patch.object(official, "fetch_feed", side_effect=failed) as fetch):
        seeded = coordinator.run_refresh(db, list(SOURCES), fetch=initial)
        assert seeded["added"] == 2
        yield NewsFeed(root, path), fetch


class NewsTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)

    def request(self, port, method="GET", *, headers=None, body=None, status=200):
        client = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            path = "/api/news" if method == "GET" else "/api/news/refresh"
            client.request(method, path, body, headers or {})
            response = client.getresponse()
            self.assertEqual(response.status, status)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return json.load(response)
        finally:
            client.close()

    def test_homepage_reads_public_metadata_only(self):
        with seeded_feed(self.folder) as (feed, fetch), local_server(feed) as port:
            data = self.request(port)
            self.assertEqual({a["url"] for a in data["articles"]}, {v[1] for v in RELEASES.values()})
            for row in data["articles"]:
                self.assertEqual(set(row), {"title", "published", "revision", "event_id", "url", "source_id"})
            self.assertNotIn("validators", json.dumps(data))
            self.assertNotIn("/feeds/", json.dumps(data))  # Feed addresses are not part of the public projection.
            self.assertIsNone(data["sync"])
            rows = {row["id"]: row for row in data["sources"]}
            self.assertEqual({row["kind"] for row in rows.values()}, {"official"})
            official, coordinator, _, _ = load_modules(feed.root)
            self.assertEqual(set(rows), set(official.OFFICIAL))
            self.assertEqual({key for key, row in rows.items() if row["scheduled"]},
                             set(coordinator.SCHEDULED_SOURCES))
            # Future trial registrations may exist even when every current feed is enrolled.
            trial = [row for row in rows.values() if not row["scheduled"]]
            self.assertTrue(all(row["status"] == "not loaded" and "last_valid_observation" not in row
                                for row in trial))
            with patch.object(coordinator, "SCHEDULED_SOURCES", tuple(
                    key for key in coordinator.SCHEDULED_SOURCES if key != "bls-cpi")):
                simulated_trial = next(row for row in self.request(port)["sources"] if row["id"] == "bls-cpi")
                self.assertFalse(simulated_trial["scheduled"])
                self.assertEqual(simulated_trial["status"], "not loaded")
                self.assertNotIn("last_valid_observation", simulated_trial)
            self.request(port, headers={"Host": "wrong.test"}, status=403)
            fetch.assert_not_called()

    def test_refresh_checks_origin_token_and_policy_then_retains_failed_feeds(self):
        with seeded_feed(self.folder) as (feed, fetch), local_server(feed) as port:
            previous = self.request(port)
            headers = {"Origin": f"http://127.0.0.1:{port}", "X-News-Token": previous["token"]}
            for bad in [{}, {**headers, "Origin": "https://wrong.test"}, {**headers, "X-News-Token": "wrong"}]:
                self.request(port, "POST", headers=bad, status=403)
            self.request(port, "POST", headers=headers, body="{}", status=400)
            fetch.assert_not_called()
            after = self.request(port, "POST", headers=headers)
            self.assertEqual(after["sync"], {"status": "failed", "added": 0, "deferred": []})
            self.assertEqual(after["articles"], previous["articles"])
            for row in after["sources"]:
                if row["id"] in SOURCES:
                    self.assertEqual(row["status"], "failed")
                    self.assertGreater(row["next_retry"], time.time())
                    self.assertTrue(row["last_valid_observation"])
                    # The page explains the failure from a classification, a count and times.
                    self.assertEqual((row["error"], row["consecutive_failures"]), ("Test publisher offline", 1))
                    self.assertIn(row["failure_kind"], {"invalid_feed", "transient", "throttled", "blocked", "deadline"})
                    self.assertFalse(row.get("http_status"))
                elif row["status"] != "not loaded":  # Trial sources are neither collected nor disabled here.
                    self.assertTrue(row["policy_disabled"])
            self.assertEqual(self.request(port, "POST", headers=headers)["sync"]["status"], "skipped")
            self.assertEqual(fetch.call_count, 2)
            # Every start leaves a bounded summary that names the entry point, here the dashboard.
            _, coordinator, _, store = load_modules(feed.root)
            last = store.Store(feed.database, read_only=True).starts()[-1]
            self.assertEqual((last["origin"], last["mode"], last["outcome"]), ("dashboard", "scheduled", "skipped"))
            self.assertNotIn("token", json.dumps(last))

    def test_empty_install_requires_explicit_refresh_and_honors_due_window(self):
        root = checkout()
        official, coordinator, _, _ = load_modules(root)
        path = self.folder / "fresh.db"
        disabled = [key for key in coordinator.SCHEDULED_SOURCES if key != SOURCES[0]]
        path.with_name(path.name + ".disabled-sources.json").write_text(json.dumps(disabled))
        feed = NewsFeed(root, path)
        with (patch.object(official, "fetch_feed", return_value=rss(SOURCES[0]).replace(
                b"04 Dec 2026", b"04 Dec 2020")) as fetch, local_server(feed) as port):
            empty = self.request(port)
            self.assertEqual(empty["articles"], [])
            self.assertFalse(path.exists())
            headers = {"Origin": f"http://127.0.0.1:{port}", "X-News-Token": empty["token"]}
            data = self.request(port, "POST", headers=headers)
            self.assertEqual(data["sync"], {"status": "ok", "added": 1, "deferred": []})
            self.assertEqual(data["articles"][0]["title"], RELEASES[SOURCES[0]][0])
            self.assertEqual(self.request(port, "POST", headers=headers)["sync"]["status"], "skipped")
            fetch.assert_called_once()

    def test_paused_and_all_rejected_states_are_classified_without_private_text(self):
        with seeded_feed(self.folder) as (feed, fetch), local_server(feed) as port:
            official, _, _, _ = load_modules(feed.root)
            previous = self.request(port)
            headers = {"Origin": f"http://127.0.0.1:{port}", "X-News-Token": previous["token"]}

            def blocked_or_off_path(url, validators=None):
                if "federalreserve.gov" in url:
                    raise official.FeedError("HTTP 403.", kind="blocked", stage="http", detail="status", http_status=403)
                return rss("ecb-press").replace(b"/press/pr/date/", b"/speeches/")  # Listed, but off the release path.

            fetch.side_effect = blocked_or_off_path
            after = self.request(port, "POST", headers=headers)
            self.assertEqual(after["articles"], previous["articles"])  # Failure and an empty list both keep the cache.
            rows = {row["id"]: row for row in after["sources"]}
            paused = rows["fed-monetary"]
            self.assertEqual((paused["suspended"], paused["error"], paused["http_status"], paused["stage"],
                              paused["failure_kind"]), (True, "HTTP 403.", 403, "http", "blocked"))
            self.assertNotIn("next_retry", paused)  # A paused source waits for an explicit resume.
            rejected = rows["ecb-press"]
            self.assertEqual((rejected["status"], rejected["accepted"], rejected["rejected"]), ("empty", 0, 1))
            self.assertEqual(rejected["rejections"], {"off_path": 1})
            before = {row["id"]: row for row in previous["sources"]}
            self.assertGreater(rejected["last_valid_observation"], before["ecb-press"]["last_valid_observation"])
            self.assertEqual(paused["last_valid_observation"], before["fed-monetary"]["last_valid_observation"])
            self.assertEqual(self.request(port, "POST", headers=headers)["sync"]["status"], "skipped")
            self.assertEqual(fetch.call_count, 2)  # One request per feed; the paused feed is not asked again.
            self.assertNotIn("gaps", paused)  # Under three hours between valid observations is not a gap.

    def test_possible_gaps_are_read_from_the_attempt_history(self):
        root = checkout()
        _, _, _, store = load_modules(root)
        path = self.folder / "gaps.db"
        when = [time.time() - 5 * 3600]
        db = store.Store(path, lambda: when[0])

        def observe(source_id):
            run = db.begin_sync("manual", [source_id])
            db.ingest([], {source_id: {"last_attempt": when[0], "accepted": 0, "rejected": 0, "status": "ok"}}, run=run)
            db.finish_sync(run, "ok")

        for hour in (0, 1, 4, 5):
            when[0] = time.time() - (5 - hour) * 3600
            observe("fed-monetary")
            if hour == 0:
                observe("ecb-press")  # Only one observation: nothing to compare it with.
        rows = {row["id"]: row for row in NewsFeed(root, path).snapshot()["sources"]}
        gap = rows["fed-monetary"]["gaps"]
        self.assertEqual(gap["count"], 1)
        self.assertAlmostEqual(gap["longest"], 3 * 3600, delta=5)
        self.assertAlmostEqual(gap["ended"], time.time() - 3600, delta=5)
        self.assertNotIn("gaps", rows["ecb-press"])

    def test_no_demo_content_or_unapproved_publisher_links(self):
        with seeded_feed(self.folder) as (feed, fetch):
            _, _, _, store = load_modules(feed.root)
            db = store.Store(feed.database)
            sample = db.recent_official()[0]
            db.ingest([dict(sample, article_id="demo", source_id="demo-gov", title="Private fixture"),
                       dict(sample, article_id="poison", url="https://wrong.test/news"),
                       dict(sample, article_id="script", url="javascript:alert(1)")], {})
            result = feed.snapshot()
            self.assertEqual(len(result["articles"]), 2)
            self.assertNotIn("Private fixture", json.dumps(result))
            fetch.assert_not_called()

    def test_bls_backup_keeps_stable_post_and_validated_publisher_link(self):
        with seeded_feed(self.folder) as (feed, fetch):
            official, _, _, store = load_modules(feed.root)
            db = store.Store(feed.database)
            sample = db.recent_official()[0]
            post_root = f"https://bsky.app/profile/{official.BLS_SOCIAL_DID}/post/"
            original = official.BLS_RELEASE_LINKS["bls-cpi"]
            common = dict(sample, source_id="bls-social", title="Official backup alert",
                          release_family="bls-cpi", attribution=official.OFFICIAL["bls-social"]["attribution"])
            db.ingest([dict(common, article_id="backup-good", url=post_root + "3n4cyhc2zg22w",
                            original_release_url=original),
                       dict(common, article_id="backup-bad", url=post_root + "3n3tvlyaxh22z",
                            original_release_url="https://www.bls.gov.example.test/news.release/cpi.nr0.htm")], {})
            with local_server(feed) as port:
                data = self.request(port)
                rows = {item["url"]: item for item in data["articles"] if item["source_id"] == "bls-social"}
                self.assertEqual(rows[post_root + "3n4cyhc2zg22w"]["original_release_url"], original)
                self.assertNotIn("original_release_url", rows[post_root + "3n3tvlyaxh22z"])
                self.assertNotIn("www.bls.gov.example.test", json.dumps(data))
            fetch.assert_not_called()

    def test_missing_checkout_and_bad_database_fail_without_breaking_dashboard(self):
        path = self.folder / "broken.db"
        path.write_bytes(b"not a database")
        for root in [self.folder, checkout()]:
            with local_server(NewsFeed(root, path)) as port:
                result = self.request(port, status=503)
                self.assertIn("error", result)
                self.assertNotIn(str(self.folder), result["error"])
                client = HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    client.request("GET", "/api/identity")
                    self.assertEqual(json.load(client.getresponse()), dashboard.IDENTITY)
                finally:
                    client.close()
