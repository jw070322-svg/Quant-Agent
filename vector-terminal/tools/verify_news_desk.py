"""Offline task adapter for the Quant Agent News Desk (Python 3.10+).

Use a trusted, separate source checkout/export. This drives the real loopback
HTTP handler on a temporary database and passes in synthetic publisher feeds.
It never contacts publishers, opens the live database or launches a scheduler.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
from threading import Thread
from unittest.mock import patch
from uuid import uuid4


TERMINAL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TERMINAL_ROOT))
from news_feed import load_modules  # noqa: E402
from task_reports import MAX_BYTES, OUTCOMES, TASK_ID, validate  # noqa: E402

SOURCES = ("fed-monetary", "ecb-press")
RELEASES = {
    "fed-monetary": ("Fixture Fed release", "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261204a.htm"),
    "ecb-press": ("Fixture ECB release", "https://www.ecb.europa.eu/press/pr/date/2026/html/ecb.pr261204~feed12.en.html"),
}
CHECK_IDS = ("publisher-filter", "publisher-link-reload", "failed-refresh-retention", "stale-marking")


def check(check_id, passed, yes, no):
    return {"id": check_id, "outcome": "passed" if passed else "failed",
            "detail": yes if passed else no}


def blocked(check_ids, detail):
    return [{"id": check_id, "outcome": "blocked", "detail": detail} for check_id in check_ids]


def rss(source):
    title, url = RELEASES[source]
    return (
        f"<rss><channel><item><title>{title}</title><link>{url}</link>"
        "<pubDate>Fri, 04 Dec 2026 15:05:06 GMT</pubDate>"
        "</item></channel></rss>"
    ).encode("ascii")


def request(port, path, *, body=None, token=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        if body is None:
            connection.request("GET", path)
        else:
            connection.request("POST", path, json.dumps(body),
                               {"Content-Type": "application/json", "X-News-Token": token})
        response = connection.getresponse()
        data = response.read(1_048_577)
        if response.status != 200 or len(data) > 1_048_576:
            raise RuntimeError("Unexpected HTTP status or response size")
        return json.loads(data)
    finally:
        connection.close()


class FixtureHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request_socket, client_address):
        if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionAbortedError, ConnectionResetError)):
            super().handle_error(request_socket, client_address)


@contextmanager
def fixture_server(news_root, db):
    official, refresh, desk_server, store_module = load_modules(news_root)
    clock = [1_797_000_000]
    store = store_module.Store(db, lambda: clock[0])
    by_feed = {official.OFFICIAL[source]["feed"]: source for source in SOURCES}
    failing = [False]
    calls = []

    def deny_live(*_args, **_kwargs):
        raise AssertionError("The fixture may not request an external connection")

    def fetch(url):
        source = by_feed[url]  # No fallback to a real provider, even on unexpected input.
        calls.append(source)
        if failing[0]:
            raise official.FeedError("Fixture transport unavailable.")
        return rss(source)

    def refresh_fixture(target, selected):
        if target is not store:
            raise AssertionError("The fixture refresh used a different database")
        return refresh.run_refresh(target, selected, fetch=fetch)

    with (patch.object(official, "fetch_feed", deny_live),
          patch.object(official, "build_opener", deny_live),
          patch.object(desk_server, "run_refresh", refresh_fixture)):
        seeded = refresh_fixture(store, list(SOURCES))
        if seeded["status"] != "ok" or seeded["added"] != 2 or calls != list(SOURCES):
            raise RuntimeError("Could not seed both fixture publishers")
        clock[0] += refresh.REFRESH_INTERVAL + 1
        failing[0] = True
        with FixtureHTTPServer(("127.0.0.1", 0), desk_server.Handler) as server:
            server.store = store
            server.initial_corpus = "official"
            server.host = f"127.0.0.1:{server.server_port}"
            server.token = secrets.token_urlsafe(24)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield server.server_port, calls
            finally:
                server.shutdown()
                thread.join(timeout=5)


def verify_api(port, calls):
    original = request(port, "/api/v1/articles?corpus=official")
    filtered = request(port, "/api/v1/articles?corpus=official&source=ecb-press")
    mismatch = request(port, "/api/v1/articles?corpus=official&source=ecb-press&region=Canada")
    filter_ok = (
        len(original) == 2 and {row["source_id"] for row in original} == set(SOURCES)
        and len(filtered) == 1 and filtered[0]["source_id"] == "ecb-press" and mismatch == []
    )
    yield check("publisher-filter", filter_ok,
                "The real News Desk API returned two publishers, exactly the selected publisher when filtered, and zero results for an incompatible region.",
                "The News Desk API did not isolate the requested publisher and region correctly.")

    if not filter_ok:
        yield from blocked(CHECK_IDS[1:], "A valid fixture article is required for the remaining checks.")
        return
    path = f"/api/v1/articles/{int(filtered[0]['id'])}?corpus=official"
    first = request(port, path)
    reloaded = request(port, path)   # Each call is a fresh HTTP connection.
    wanted = RELEASES["ecb-press"][1]
    same_link = (first["url"] == reloaded["url"] == wanted
                 and first["revision_hash"] == reloaded["revision_hash"])
    yield check("publisher-link-reload", same_link,
                "Two separate HTTP reads returned the exact canonical fixture publisher URL and revision hash.",
                "Separate HTTP reads did not preserve the exact canonical fixture publisher URL and revision hash.")

    initial = request(port, "/api/v1/state?corpus=official")
    previous_ecb = next(source for source in initial["sources"] if source["id"] == "ecb-press")
    result = request(port, "/api/v1/refresh", body={"corpus": "official", "sources": ["ecb-press"]},
                     token=initial["token"])
    refreshed = request(port, "/api/v1/state?corpus=official")
    after_ecb = next(source for source in refreshed["sources"] if source["id"] == "ecb-press")
    retained = request(port, "/api/v1/articles?corpus=official&source=ecb-press")
    retention_ok = (result["status"] == "failed" and result["added"] == 0 and retained == filtered
                    and request(port, path)["url"] == wanted and calls == [*SOURCES, "ecb-press"]
                    and after_ecb["status"] == "failed"
                    and after_ecb["last_valid_observation"] == previous_ecb["last_valid_observation"]
                    and after_ecb["last_attempt"] > after_ecb["last_valid_observation"])
    yield check("failed-refresh-retention", retention_ok,
                "A fixture refresh failed through the real API. The previous release, canonical URL, and last valid observation stayed intact; the failed attempt was recorded.",
                "The failed fixture refresh did not preserve the previous article and required source health evidence.")
    yield from blocked(("stale-marking",),
                       "The API exposes a failed attempt and the prior successful observation. This run did not drive a browser, so explicit stale marking remains unverified.")


def build_report(checks, now=None, run_id=None):
    now = now or datetime.now(timezone.utc)
    failed = sum(entry["outcome"] == "failed" for entry in checks)
    waiting = sum(entry["outcome"] == "blocked" for entry in checks)
    report = {"schema_version": 1, "task_id": TASK_ID,
              "run_id": run_id or ("news-" + uuid4().hex),
              "finished_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
              "outcome": max((entry["outcome"] for entry in checks), key=OUTCOMES.index),
              "summary": (f"Isolated offline fixture replay: {len(checks) - failed - waiting} passed, "
                          f"{failed} failed, {waiting} blocked. Not a live feed check."),
              "checks": checks}
    validate(report, now)
    return report


def publish(report, root):
    """Write immutable-by-convention history and atomically replace the latest snapshot."""
    validate(report, datetime.now(timezone.utc))
    root = root.absolute()
    latest = root / f"{TASK_ID}.json"
    history = root / "history" / TASK_ID
    target = history / (report["run_id"] + ".json")
    for path in (root, history, latest, target):
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("Redirected report path")
    history.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(report, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    if len(data) > MAX_BYTES:
        raise ValueError("Report too large")
    def stage(directory):
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".task-run-", delete=False) as stream:
            tmp = Path(stream.name)
            try:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                stream.close()
                tmp.unlink(missing_ok=True)
                raise
        return tmp

    run_tmp = stage(history)
    try:
        if os.name == "nt":
            os.rename(run_tmp, target)  # On Windows, rename fails if the target exists.
        else:
            os.link(run_tmp, target)    # POSIX link is exclusive; rename would overwrite.
    finally:
        run_tmp.unlink(missing_ok=True)
    latest_tmp = stage(root)
    try:
        os.replace(latest_tmp, latest)
    finally:
        latest_tmp.unlink(missing_ok=True)


def verify_browser(checks, news_root, browser, directory):
    from news_desk_browser import BrowserMismatch, BrowserUnavailable, inspect_journey, isolated_page

    try:
        with fixture_server(news_root, directory / "browser.sqlite3") as (port, calls):
            with isolated_page(browser, directory / "browser-profile", port) as page:
                seen = inspect_journey(page, RELEASES["ecb-press"][0], RELEASES["fed-monetary"][0],
                                       RELEASES["ecb-press"][1])
                if seen["retention"] and calls != [*SOURCES, "ecb-press"]:
                    seen["retention"] = False
                    seen["stale"] = None
    except (BrowserUnavailable, BrowserMismatch, OSError, RuntimeError, ValueError):
        checks[-1] = blocked(("stale-marking",), "The isolated browser did not complete; explicit stale marking remains unverified.")[0]
        return checks

    details = (
        ("filter", "The real API and News Desk page showed only the selected publisher.",
         "The real browser did not show only the selected fixture publisher."),
        ("link", "The real News Desk reader showed the exact publisher URL before and after browser reload and reopening the article.",
         "The browser did not preserve the exact publisher link after reloading and reopening the article."),
        ("retention", "After a failed fixture refresh, the real page retained the last good article and showed Unavailable and the prior last-valid timestamp.",
         "The browser did not show both the retained article and the expected failed refresh evidence."),
        ("stale", "The browser explicitly marked the retained data as stale or carried forward.",
         "The browser showed the refresh failure and prior last-valid time, but did not explicitly mark the retained data as stale or carried forward.")
    )
    for i, (key, yes, no) in enumerate(details):
        if seen[key] is not None and (i == 3 or checks[i]["outcome"] == "passed"):
            checks[i] = check(CHECK_IDS[i], seen[key], yes, no)
    return checks


def browser_workspace():
    # Edge may finish writing profile files after its launcher exits. Keep those
    # files in the ignored local artifacts area, outside the report history.
    folder = TERMINAL_ROOT / "artifacts" / "tasks"
    folder.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=folder, prefix="news-browser-fixture-", ignore_cleanup_errors=True)


def exercise(news_root, browser=None):
    checks = []
    with tempfile.TemporaryDirectory(prefix="quant-news-task-fixture-") as tmp:
        try:
            with fixture_server(news_root, Path(tmp) / "isolated.sqlite3") as (port, calls):
                checks.extend(verify_api(port, calls))
        except (ImportError, FileNotFoundError, PermissionError):
            checks.extend(blocked((i for i in CHECK_IDS if i not in {c["id"] for c in checks}),
                                  "Could not start the isolated News Desk fixture in this environment."))
        except (OSError, RuntimeError, ValueError, KeyError, LookupError, TypeError, AssertionError):
            checks.extend(blocked((i for i in CHECK_IDS if i not in {c["id"] for c in checks}),
                                  "The isolated fixture stopped before this check could be completed."))
    if browser is not None and all(entry["outcome"] == "passed" for entry in checks[:-1]):
        with browser_workspace() as tmp:
            verify_browser(checks, news_root, browser, Path(tmp))
    return build_report(checks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--news-desk-root", type=Path, required=True,
                        help="Trusted, separate News Desk source checkout or export; no database is read")
    parser.add_argument("--browser", type=Path,
                        help="Chromium-family executable for isolated UI replay (requires websocket-client)")
    args = parser.parse_args()
    report = exercise(args.news_desk_root, args.browser)
    publish(report, TERMINAL_ROOT / "artifacts" / "tasks")
    print(report["summary"])
    return {"passed": 0, "failed": 1, "blocked": 2}[report["outcome"]]


if __name__ == "__main__":
    raise SystemExit(main())
