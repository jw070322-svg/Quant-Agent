"""Exercise a synthetic paper session in a disposable browser on a random loopback port."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "test"), str(ROOT / "tools"), str(ROOT)]
import serve_dashboard as dashboard
from news_desk_browser import isolated_page
from news_feed_test import local_server


def enter(page, selector):
    """Follow a native link with the keyboard."""
    assert page.read(f"""(() => {{
        const link = document.querySelector({json.dumps(selector)});
        link.focus();
        return document.activeElement === link;
    }})()"""), selector
    for event in ("keyDown", "keyUp"):
        page.call("Input.dispatchKeyEvent", type=event, key="Enter", code="Enter", windowsVirtualKeyCode=13)


def wait_for_feeds(page):
    # Let the stubbed responses finish before a reload closes their sockets.
    assert page.wait("""['indices', 'equities', 'news'].every(name =>
        performance.getEntriesByName(location.origin + '/api/' + name).length > 0)""")


def check_portfolio(page):
    assert page.wait("""document.querySelector('[data-action="performance"] .value')?.textContent === '+$12,345'
        && document.querySelector('[data-action="valuation"] .value')?.textContent === '$10.01m'
        && document.querySelector('[data-action="exposure"] .value')?.textContent === '$0.80m'""")
    assert page.read("""s.live && s.pnl === 12345 && s.history.length === 2
        && s.history[0][1] === 700 && s.history[1][1] === 12345
        && s.positions[0].qty === 5000 && s.positions[1].qty === -3000
        && s.fills.length === 1 && s.fills[0].id === 'fixture' && s.orders.length === 0""")
    wait_for_feeds(page)
    page.read("""document.querySelector('[data-tab="Positions"]').click()""")
    assert page.wait("""document.querySelector('#table [data-row="p0"]').textContent.includes('5,000')
        && document.querySelector('#table [data-row="p1"]').textContent.includes('-3,000')""")


def exercise(page):
    assert page.wait("document.querySelector('#metrics .value') && typeof Desk !== 'undefined'")
    wait_for_feeds(page)
    # Save through the normal application code, in this test's new browser profile only.
    page.read("""(() => {
        const now = Date.now();
        s = Desk.createLive(now);
        s.pnl = 12345;
        s.history = [[now - 60000, 700], [now, s.pnl]];
        s.positions.forEach((p, i) => Object.assign(p, {qty: [5000, -3000][i] || 0, price: 100, avg: 100}));
        s.fills = [{...Desk.create().fills[0], id: 'fixture', time: now}];
        save();
    })()""")
    page.call("Page.reload", ignoreCache=True)
    check_portfolio(page)
    print("PASS paper P&L, NAV, gross exposure, long and short positions, history and fill after reload")
    page.read("""document.querySelector('[data-nav="Strategies"]').click()""")
    enter(page, "#tasks-entry")
    assert page.wait("document.querySelectorAll('#task-content[aria-busy=false] .task-row').length === 3")
    enter(page, '#task-filters a[href*="category=news"]')
    assert page.wait("document.querySelectorAll('#task-content[aria-busy=false] .task-row').length === 1")
    enter(page, '[data-task="news-desk-verification"] h2 a')
    assert page.wait("document.querySelector('.task-card .task-status')?.textContent === 'Not run yet'")
    enter(page, ".task-detail > a")
    assert page.wait("document.querySelectorAll('#task-content[aria-busy=false] .task-row').length === 1")
    enter(page, "#back-dashboard")
    check_portfolio(page)
    print("PASS Tasks keyboard navigation, missing report fallback and paper state on return")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", type=Path, required=True)
    browser = parser.parse_args().browser
    with tempfile.TemporaryDirectory(prefix="vector-paper-", ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp)
        feed = dashboard.NewsFeed(ROOT.parent, folder / "empty.sqlite3")
        with (patch.dict(os.environ), patch.object(dashboard, "REPORT_ROOT", folder / "tasks"),
              patch.object(dashboard, "urlopen", side_effect=AssertionError("External request")) as remote,
              local_server(feed) as port):
            os.environ.pop("QUANT_TASK_REPORT_SOURCE", None)
            with isolated_page(browser, folder / "profile", port) as page:
                exercise(page)
            remote.assert_not_called()
            assert not feed.database.exists()


if __name__ == "__main__":
    main()
