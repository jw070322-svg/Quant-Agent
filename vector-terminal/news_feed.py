"""Public official-release projection for Vector Terminal's local dashboard."""
from __future__ import annotations

import importlib
import os
from pathlib import Path
import sys
import threading
import time

MODULE = "quant_agent.research.news_desk"
PROJECT = Path(__file__).resolve().parents[1]
IMPORT_LOCK = threading.Lock()
GAP_WINDOW = 7 * 86400  # Possible gaps are summarised for the last seven days.


def checkout():
    override = os.environ.get("QUANT_NEWS_DESK_ROOT")
    if override:
        return Path(override).resolve()
    if (PROJECT / "src/quant_agent/research/news_desk/store.py").is_file():
        return PROJECT
    # Only use the known worktree layout, never a path supplied by a browser.
    if PROJECT.parent.name == "worktrees":
        return PROJECT.parent / "news-desk"
    return PROJECT


def load_modules(news_root):
    """Load the same trusted checkout for the dashboard and isolated verifier."""
    src = news_root.resolve(strict=True) / "src"
    expectation = src.joinpath(*MODULE.split("."))
    if not (expectation / "server.py").is_file():
        raise FileNotFoundError("No News Desk source in the supplied checkout")
    with IMPORT_LOCK:
        sys.path.insert(0, str(src))
        try:
            modules = tuple(importlib.import_module(MODULE + "." + name)
                            for name in ("official", "refresh", "server", "store"))
            if any(Path(module.__file__).resolve().parent != expectation for module in modules):
                raise ImportError("News Desk was not imported from the specified checkout")
            return modules
        finally:
            sys.path.remove(str(src))


# The collector's own classification, counts and times. Validators, response data and exception text stay out.
SOURCE_FIELDS = ("id", "name", "topic", "language", "region", "coverage", "terms", "status", "last_valid_observation",
                 "next_retry", "next_refresh", "suspended", "policy_disabled", "failure_kind", "stage", "detail",
                 "http_status", "error", "consecutive_failures", "accepted", "rejected", "rejections", "unchanged",
                 "possible_gap", "last_deferred", "latest_publication")
# Every registry source is an official announcement until a company-disclosure or media source is admitted.
KINDS = {"official": "Official announcement", "disclosure": "Company disclosure", "media": "Media report"}


def source_info(source, official, scheduled):
    """Public metadata plus safe diagnostics; the kind comes from the registry, and only reviewed kinds pass."""
    row = {key: source[key] for key in SOURCE_FIELDS if key in source}
    kind = official.OFFICIAL[source["id"]].get("kind", "official")
    row.update(kind=kind if kind in KINDS else "official", scheduled=source["id"] in scheduled)
    return row


class NewsFeed:
    def __init__(self, root, database=None):
        self.root = root
        self.database = database or root / "data/news-desk/official-pilot.sqlite3"
        self.modules = None

    def snapshot(self, *, refresh=False):
        if self.modules is None:
            self.modules = load_modules(self.root)
        official, coordinator, _, store = self.modules
        sync = None
        if refresh:
            # Same lock, due interval, withdrawal policy and backoff as refresh-due; the start summary names this entry point.
            result = coordinator.run_refresh(
                store.Store(self.database), list(coordinator.SCHEDULED_SOURCES), mode="scheduled", origin="dashboard"
            )
            # Sources the round budget put off go first next round; the page says so instead of implying a failure.
            sync = {"status": result["status"], "added": result["added"], "deferred": list(result.get("deferred", []))}
        if not self.database.is_file():
            return {"sources": [], "articles": [], "sync": sync}

        reader = store.Store(self.database, read_only=True)
        # Possible gaps come from the attempt history, so they stay visible after later successful checks.
        gaps = reader.gap_summary(time.time() - GAP_WINDOW)
        sources = [{**source_info(source, official, coordinator.SCHEDULED_SOURCES),
                    **({"gaps": gaps[source["id"]]} if source["id"] in gaps else {})}
                   for source in reader.sources("official")]
        articles = []
        for item in reader.recent_official():
            publisher = official.OFFICIAL[item["source_id"]]
            url = official.release_url(item["url"], publisher)
            if not url or url != item["url"] or item.get("content_basis") != "headline_only":
                continue
            fields = ("title", "url", "source_id", "published", "revision", "language", "attribution")
            article = {key: item[key] for key in fields if key in item}
            article["event_id"] = store.event_key(item)
            if item["source_id"] == "bls-social":
                original = item.get("original_release_url")
                release = official.bls_release_link(original)
                if release and release[0] == item.get("release_family"):
                    article["original_release_url"] = original
            if item["time_precision"] == "date":
                article["publication_date"] = item["raw_time"]
                article["publication_zone"] = item.get("publication_zone")
            articles.append(article)
        return {"sources": sources, "articles": articles, "sync": sync}
