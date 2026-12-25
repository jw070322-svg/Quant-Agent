"""Exercise the actual Dashboard handler in a private, loopback-only Edge profile."""
import argparse
import base64
from contextlib import ExitStack
import json
from pathlib import Path
import time
from unittest.mock import patch

from news_feed_test import local_server, seeded_feed
from verify_news_desk import RELEASES, browser_workspace
from news_feed import NewsFeed, checkout, load_modules
from news_desk_browser import isolated_page


def inspect(page, screenshots, local):
    def check(label, expression):
        if not page.wait(expression):
            raise AssertionError(f"{label}: {page.read('document.body.innerText.slice(0, 1800)')}")
        print("PASS", label)

    def viewport(width, height):
        page.call("Emulation.setDeviceMetricsOverride", width=width, height=height,
                  deviceScaleFactor=1, mobile=False)

    def capture(name):
        if screenshots:
            screenshots.mkdir(parents=True, exist_ok=True)
            data = page.call("Page.captureScreenshot", format="png")
            (screenshots / (name + ".png")).write_bytes(base64.b64decode(data["data"]))

    def click(selector):
        page.read(f"document.querySelector({json.dumps(selector)}).click()")

    def change(control, value):
        page.read(f"""(() => {{
            const n = document.getElementById('news-{control}');
            n.value = {json.dumps(value)};
            n.dispatchEvent(new Event('input'));
        }})()""")

    overview = "document.querySelector('#news-highlights .news-headline')?.offsetWidth > 0"
    active = """location.hash === '#news' && document.querySelector('h1').textContent === 'News Desk'
        && document.querySelector('#news-list .news-headline')?.offsetWidth > 0
        && document.querySelector('#lower').hidden && document.querySelector('#overview').hidden"""
    viewport(1440, 1000)
    check("Headlines visible directly on Overview", overview)
    first = page.read("document.querySelector('#news-highlights .news-headline').href")
    capture("overview")
    click('nav [data-nav="News Desk"]')
    check("Primary News Desk navigation", active)
    check("Same publisher URL on both surfaces",
          f"document.querySelector('#news-list .news-headline').href === {json.dumps(first)}")
    check("External links are HTTPS and isolated", """[...document.querySelectorAll('#news-list a')]
        .every(a => a.protocol === 'https:' && a.target === '_blank' && a.rel.includes('noreferrer'))""")
    page.read("history.back()")
    check("Back restores overview", overview)
    click('#news-preview [data-nav]')
    check("Overview opens the same desk", active)
    page.call("Page.reload")
    check("Direct News Desk link survives reload", active)
    capture("news-desk")
    if local:
        print("Local status:", page.read("document.querySelector('#news-summary').textContent"))
        print("Distinct visible releases:", page.read("document.querySelector('#news-count').textContent"))
        print("Sources:", page.read("[...document.querySelectorAll('.news-source')].map(n=>n.innerText)"))
        print("Source states:", page.read("""Array.from(document.querySelectorAll('.news-source .news-state'),
            n => n.dataset.state).reduce((count, state) => ({...count, [state]: (count[state] || 0) + 1}), {})"""))
        print("First publisher:", first)
        if page.read("!document.getElementById('news-more').hidden"):
            click('#news-more')
            check("Pagination exposes older releases", "document.querySelectorAll('#news-list article').length > 20")
        if page.read("document.querySelector('#news-publisher option[value=hkma-tc]') !== null"):
            change("publisher", "hkma-tc")
            check("Traditional Chinese edition and date-only precision",
                  """document.querySelector('#news-list a')?.href.includes('hkma.gov.hk/chi/')
            && document.getElementById('news-list').textContent.includes('date only')""")
            change("publisher", "")
        if page.read("document.querySelector('#news-publisher option[value=bls-social]') !== null"):
            change("publisher", "bls-social")
            if page.read("!!document.querySelector('#news-list .news-headline')"):
                check("BLS backup identifies the official post and publication time",
                      """document.querySelector('#news-list .news-headline').href.startsWith('https://bsky.app/profile/')
                         && document.querySelector('#news-list article').innerText.includes('post time')
                         && document.querySelector('#news-list .news-credit a').href.startsWith('https://www.bls.gov/news.release/')""")
                capture("bls-social-backup")
            change("publisher", "")
    else:
        change("publisher", "ecb-press")
        title, url = RELEASES["ecb-press"]
        filtered = f"""document.querySelectorAll('#news-list article').length === 1
            && document.querySelector('#news-list .news-headline').textContent === {json.dumps(title)}
            && document.querySelector('#news-list a').href === {json.dumps(url)}"""
        check("Publisher filter and exact original link", filtered)
        change("search", "not a match")
        check("Search has a genuine empty state", "document.querySelector('#news-list .empty') !== null")
        change("search", "ECB")
        check("Search recovery", filtered)
        click('#news-refresh')
        check("Failed sync keeps and marks the last good article", filtered + """
            && document.querySelector('#news-list .news-cached')?.textContent === 'Cached'
            && document.getElementById('news-status').textContent.includes('failed')
            && document.querySelector('.news-state[data-state="Backoff"]') !== null""")
        click('#news-refresh')
        check("Backoff skips a second refresh and shows the next check",
              "document.getElementById('news-status').textContent.includes('No feeds due. Next check available')")
        page.call("Page.reload")
        check("Cache marker survives restart", active + " && document.querySelectorAll('#news-list .news-cached').length === 2")
    for width in [960, 821, 720, 390, 320]:
        viewport(width, 844)
        check(f"Fits {width}px", "document.documentElement.scrollWidth <= innerWidth && "
              "[...document.querySelectorAll('nav button')].every(n => n.getBoundingClientRect().right <= innerWidth)")
        if width == 390:
            capture("news-mobile")
    click('nav [data-nav="Strategies"]')
    check("Strategies and Tasks still reachable", "!!document.querySelector('#tasks-entry').offsetWidth")
    click('nav [data-nav="Activity"]')
    check("Trading activity intact", "!!document.querySelector('#table').offsetWidth")
    click('nav [data-nav="Overview"]')
    check("Overview recovers", overview)


def canned(now):
    """Isolated samples for every state and kind the page can show; no collector, database or publisher."""
    hour = 3600
    base = {"kind": "official", "scheduled": True, "language": "en", "region": "Example", "topic": "Central banking",
            "suspended": False, "consecutive_failures": 0, "accepted": 0, "rejected": 0}

    def source(source_id, name, coverage, **state):
        row = {**base, "id": source_id, "name": name, "coverage": coverage, **state}
        return {key: value for key, value in row.items() if value is not None}

    sources = [
        # Normal, with no new release: the publisher answered "not modified".
        source("alpha-official", "Example Central Bank", "Monetary policy press releases", status="ok",
               last_valid_observation=now - 600, next_refresh=now + 2700, unchanged=True, accepted=15,
               latest_publication=now - 3 * 86400, gaps={"count": 6, "longest": 15.9 * 3600, "ended": now - 5 * hour}),
        source("beta-paused", "Example Statistics Office", "Labour releases", topic="Labour", status="failed",
               suspended=True, failure_kind="blocked", stage="http", detail="status", http_status=403,
               error="HTTP 403.", consecutive_failures=1, last_valid_observation=now - 11 * 86400, possible_gap=True,
               gaps={"count": 1, "longest": 11 * 86400, "ended": now - 30 * 60}),
        source("bls-empsit", "Example Bureau", "Monthly releases", topic="Official statistics", status="failed",
               failure_kind="transient", stage="connect", detail="timeout", consecutive_failures=2,
               next_retry=now + 1500, last_valid_observation=now - 3 * hour),
        source("delta-stale", "Example Authority", "Press releases", status="ok",
               last_valid_observation=now - 5 * hour, accepted=10),
        source("epsilon-empty", "Example Agency", "Newsroom releases", topic="Food and agriculture", status="empty",
               last_valid_observation=now - 300, rejected=4, rejections={"off_path": 4}),
        source("zeta-trial", "Example Regulator", "Regulatory policy press releases", topic="Financial regulation",
               status="not loaded", scheduled=False),
        source("lambda-enrolled", "Example Central Bank", "Bank supervision press releases", topic="Bank regulation",
               status="not loaded"),
        source("eta-deferred", "Example Bank", "Media releases", status="ok", last_valid_observation=now - 700,
               last_deferred=now - 120, accepted=1),
        source("theta-filing", "Example Registrant", "8-K filings", kind="disclosure", topic="Company disclosures",
               status="ok", last_valid_observation=now - 2400, accepted=2, latest_publication=now - 6 * hour),
        source("iota-media", "Example Newswire", "Press feed", kind="media", topic="Market flashes", status="ok",
               last_valid_observation=now - 120, accepted=40, latest_publication=now - 900),
    ]
    stories = [("alpha-official", "Example Central Bank keeps its policy rate unchanged", now - 3 * 86400),
               ("bls-empsit", "Example Bureau releases the monthly figures", now - 4 * hour),
               ("delta-stale", "Example Authority announces a measure", now - 6 * hour),
               ("theta-filing", "Example Registrant files a current report", now - 6 * hour + 60),
               ("iota-media", "Example Newswire: markets open mixed", now - 900)]
    articles = [{"title": title, "url": f"https://example.test/releases/{index}", "source_id": source_id,
                 "published": published, "revision": 1, "event_id": f"event-{index}"}
                for index, (source_id, title, published) in enumerate(stories)]
    return {"sources": sources, "articles": articles}


class Canned:
    """Stands in for NewsFeed: the page sees the samples and one routine refresh with a deferred feed."""
    root = database = None

    def __init__(self):
        self.data, self.sync = canned(time.time()), None

    def snapshot(self, *, refresh=False):
        if refresh:
            self.sync = {"status": "ok", "added": 0, "deferred": ["theta-filing"]}
        return {**self.data, "sync": self.sync}


def inspect_states(page, screenshots):
    def check(label, expression):
        if not page.wait(expression):
            raise AssertionError(f"{label}: {page.read('document.body.innerText.slice(0, 2400)')}")
        print("PASS", label)

    def capture(name):
        if screenshots:
            screenshots.mkdir(parents=True, exist_ok=True)
            data = page.call("Page.captureScreenshot", format="png")
            (screenshots / (name + ".png")).write_bytes(base64.b64decode(data["data"]))

    def click(selector):
        page.read(f"document.querySelector({json.dumps(selector)}).click()")

    rows = "Array.from(document.querySelectorAll('.news-source'))"

    def row(name):
        return f"({rows}.find(n => n.querySelector('strong').textContent === {json.dumps(name)}))"

    def state(name):
        return f"{row(name)}.querySelector('.news-state').dataset.state"

    page.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    click('nav [data-nav="News Desk"]')
    check("Paused source shows the publisher's refusal and the possible gap", f"""{state('Example Statistics Office')} === 'Paused'
        && {row('Example Statistics Office')}.innerText.includes('Paused after HTTP 403.')
        && {row('Example Statistics Office')}.innerText.includes('a gap before this check is possible')""")
    check("Backoff source shows when it retries and where it failed", f"""{state('Example Bureau')} === 'Backoff'
        && {row('Example Bureau')}.innerText.includes('Retry after')
        && {row('Example Bureau')}.innerText.includes('failed while connecting (timed out)')
        && !{row('Example Bureau')}.innerText.includes('gaps over')""")
    check("Stale and all-rejected sources are named apart from a failure", f"""{state('Example Authority')} === 'Stale'
        && {row('Example Authority')}.innerText.includes('Last successful check')
        && {state('Example Agency')} === 'Empty'
        && {row('Example Agency')}.innerText.includes('4 entries were not accepted')""")
    check("Trial and deferred sources explain themselves", f"""{state('Example Regulator')} === 'Trial'
        && {row('Example Regulator')}.innerText.includes('Trial source. Not collected in this database.')
        && {row('Example Bank')}.innerText.includes('Put off by the round budget at')
        && {row('Example Bank')}.innerText.includes('tried first next round')""")
    check("A normal source without a new release says so", f"""{state('Example Central Bank')} === 'Current'
        && {row('Example Central Bank')}.innerText.includes('no change')
        && {row('Example Central Bank')}.innerText.includes('latest release')""")
    check("Recorded gaps stay visible after later checks succeed", f"""
        {row('Example Central Bank')}.innerText.includes('6 gaps over 3 h in the last 7 days · longest 15.9 h')
        && {row('Example Statistics Office')}.innerText.includes('1 gap over 3 h in the last 7 days')
        && !{row('Example Newswire')}.innerText.includes('gap')""")
    kinds = "Array.from(document.querySelectorAll('#news-list .news-kind'), n => n.textContent)"
    check("Official announcements, company disclosures and media are distinguished", f"""
        [...new Set({kinds})].sort().join('|') === 'Company disclosure|Media report|Official announcement'
        && document.querySelector('#news-highlights .news-kind').textContent === 'Official announcement'
        && ({kinds})[3] === 'Company disclosure' && ({kinds})[4] === 'Media report'
        && {row('Example Registrant')}.innerText.includes('Company disclosure · 8-K filings')""")
    cached = """Array.from(document.querySelectorAll('#news-list article'),
        a => a.querySelector('.news-byline').textContent + (a.querySelector('.news-cached') ? ' cached' : '')).join('|')"""
    check("Only sources that are not current mark their releases cached", f"""{cached}
        === 'Example Central Bank|Example Bureau cached|Example Authority cached|Example Registrant|Example Newswire'""")
    check("Pending enrolled sources are counted and trials stay separate", """
        document.getElementById('news-summary').textContent.includes('4/9 feeds current')
        && document.getElementById('news-summary').textContent.includes('1 trial source not scheduled')
        && document.getElementById('news-health-count').textContent === '4/9 current'
        && document.querySelectorAll('.news-source').length === 10
        && document.querySelector('[data-source-id="lambda-enrolled"] .news-state').dataset.state === 'Not synced'
        && document.querySelector('[data-source-id="lambda-enrolled"]').innerText.includes('No successful check yet.')""")
    check("Trial sources are not offered as a filter", """
        document.querySelector('#news-publisher option[value=zeta-trial]') === null
        && document.querySelector('#news-publisher option[value=theta-filing]') !== null
        && [...document.querySelector('#news-topic').options].every(o => o.value !== 'Financial regulation')""")
    check("Two enrolled feeds from one issuer are distinguished in the filter", """
        document.querySelector('#news-publisher option[value=alpha-official]').textContent === 'Example Central Bank · Central banking'
        && document.querySelector('#news-publisher option[value=lambda-enrolled]').textContent === 'Example Central Bank · Bank regulation'""")
    check("BLS release timestamp is labelled as feed time", """
        [...document.querySelectorAll('#news-list article')].find(a =>
            a.querySelector('.news-byline').textContent === 'Example Bureau').innerText.includes('feed time')""")
    capture("news-states")
    page.read("""(() => { const n = document.getElementById('news-publisher'); n.value = 'theta-filing';
                        n.dispatchEvent(new Event('input')); })()""")
    check("Publisher filter keeps the kind tag", """
        document.querySelectorAll('#news-list article').length === 1
        && document.querySelector('#news-list .news-kind').textContent === 'Company disclosure'
        && document.querySelector('#news-list a').href === 'https://example.test/releases/3'""")
    page.read("""(() => { const n = document.getElementById('news-publisher'); n.value = '';
                        n.dispatchEvent(new Event('input')); })()""")
    click('#news-refresh')
    check("Refresh keeps the list and reports the deferred feed", """
        document.getElementById('news-status').textContent.includes('No new releases.')
        && document.getElementById('news-status').textContent.includes('1 feed put off by the round budget; tried first next round.')
        && document.querySelectorAll('#news-list article').length === 5""")
    page.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=False)
    check("States fit a 390px viewport", "document.documentElement.scrollWidth <= innerWidth"
          " && [...document.querySelectorAll('.news-source')].every(n => n.scrollWidth <= n.clientWidth + 1)")
    capture("news-states-mobile")
    page.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    click('nav [data-nav="Strategies"]')
    check("Tasks stay independent of News Desk states",
          "!!document.querySelector('#tasks-entry').offsetWidth && document.getElementById('news-desk').hidden")
    page.read("history.back()")
    check("News Desk restores with every state intact",
          f"{rows}.length === 10 && {state('Example Bureau')} === 'Backoff' && !document.getElementById('news-desk').hidden")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", type=Path, required=True)
    parser.add_argument("--local-smoke", action="store_true", help="Read official local metadata without refreshing")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with ExitStack() as stack:
        tmp = stack.enter_context(browser_workspace())
        if args.local_smoke:
            root = checkout()
            _, coordinator, _, _ = load_modules(root)
            fetch = stack.enter_context(patch.object(coordinator, "run_refresh", side_effect=AssertionError("Network")))
            feed = NewsFeed(root)
        else:
            feed, fetch = stack.enter_context(seeded_feed(Path(tmp)))
        with local_server(feed) as port, isolated_page(args.browser, Path(tmp) / "browser-profile", port) as page:
            inspect(page, args.screenshots, args.local_smoke)
        assert fetch.call_count == (0 if args.local_smoke else 2)
        print("PASS Only expected fixture fetches, zero outside connections from the dashboard")
        if not args.local_smoke:
            # Isolated samples for the states the seeded fixture cannot reach.
            # The servers patch the same handler. Shut down the first server and browser
            # before starting the states fixture so its poll cannot read the second feed.
            with local_server(Canned()) as port, isolated_page(
                args.browser, Path(tmp) / "browser-profile-states", port
            ) as page:
                inspect_states(page, args.screenshots)
            print("PASS Every source state and kind rendered from isolated samples; no collector or publisher involved")


if __name__ == "__main__":
    main()
