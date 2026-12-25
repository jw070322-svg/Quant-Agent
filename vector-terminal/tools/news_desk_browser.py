"""Drive the real fixture-only News Desk UI in a disposable Chromium-family browser."""
from contextlib import contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import urlsplit


class BrowserUnavailable(Exception):
    pass


class BrowserMismatch(Exception):
    pass


def local_json(port, path):
    with_client = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        with_client.request("GET", path)
        response = with_client.getresponse()
        if response.status != 200:
            raise BrowserUnavailable("Private browser control did not start")
        return json.loads(response.read(64 * 1024))
    finally:
        with_client.close()


def private_socket(connect, url, port):
    parts = urlsplit(url)
    if (parts.scheme != "ws" or parts.netloc != f"127.0.0.1:{port}"
            or not parts.path.startswith("/devtools/") or parts.query or parts.fragment):
        raise BrowserUnavailable("Unexpected debugger address")
    return connect(url, suppress_origin=True, timeout=4, http_no_proxy=["127.0.0.1"])


class Page:
    def __init__(self, socket):
        self.socket = socket
        self.sequence = 0

    def call(self, method, **params):
        self.sequence += 1
        self.socket.send(json.dumps(dict(id=self.sequence, method=method, params=params)))
        until = time.monotonic() + 5
        while time.monotonic() < until:
            message = json.loads(self.socket.recv())
            if message.get("id") == self.sequence:
                if "error" in message:
                    raise BrowserMismatch("Browser did not evaluate the action")
                return message["result"]
        raise BrowserUnavailable("Private browser control timed out")

    def read(self, expression):
        result = self.call("Runtime.evaluate", expression=expression, returnByValue=True)
        if "exceptionDetails" in result:
            raise BrowserMismatch("A News Desk control was unavailable")
        return result["result"].get("value")

    def wait(self, expression):
        until = time.monotonic() + 6
        while time.monotonic() < until:
            try:
                if value := self.read(expression):
                    return value
            except BrowserMismatch:
                pass  # The document can be replaced during reload.
            time.sleep(0.075)
        return None


@contextmanager
def isolated_page(browser, profile, fixture_port):
    try:
        from websocket import create_connection, WebSocketException
    except ImportError as exc:
        raise BrowserUnavailable("websocket-client is not installed") from exc

    if not browser.is_file():
        raise BrowserUnavailable("The supplied browser program was not found")
    args = [str(browser.resolve(strict=True)), "--headless=new", "--disable-gpu",
            "--disable-background-networking", "--no-first-run", "--disable-default-apps",
            "--disable-component-update", "--disable-sync",
            "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=localhost;127.0.0.1",
            "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
            f"--user-data-dir={profile}", "about:blank"]
    process = None
    browser_ws = None
    page_ws = None
    try:
        process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        marker = profile / "DevToolsActivePort"
        until = time.monotonic() + 7
        while not marker.is_file() and time.monotonic() < until:
            time.sleep(0.075)
        if not marker.is_file():
            raise BrowserUnavailable("The private browser did not start")
        port_text, browser_path = marker.read_text(encoding="ascii").splitlines()[:2]
        port = int(port_text)
        browser_ws = private_socket(create_connection, f"ws://127.0.0.1:{port}{browser_path}", port)
        pages = [item for item in local_json(port, "/json/list")
                 if item.get("type") == "page" and item.get("url") == "about:blank"]
        if len(pages) != 1:
            raise BrowserUnavailable("Expected one empty private browser page")
        page_ws = private_socket(create_connection, pages[0]["webSocketDebuggerUrl"], port)
        page = Page(page_ws)
        page.call("Network.enable")
        page.call("Network.setBlockedURLs", urls=["https://*", "http://*"],
                  urlPatterns=[{"urlPattern": f"http://127.0.0.1:{fixture_port}/*", "block": False},
                               {"urlPattern": "http://*", "block": True},
                               {"urlPattern": "https://*", "block": True}])
        page.call("Page.navigate", url=f"http://127.0.0.1:{fixture_port}/")
        yield page
    except (OSError, ValueError, KeyError, IndexError, WebSocketException) as exc:
        raise BrowserUnavailable("The isolated browser could not be controlled") from exc
    finally:
        if page_ws is not None:
            page_ws.close()
        if browser_ws is not None:
            try:
                browser_ws.send('{"id":1,"method":"Browser.close"}')
            except (OSError, WebSocketException):
                pass
            browser_ws.close()
        if process is not None and process.poll() is None:
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=3)


def inspect_journey(page, ecb_title, fed_title, wanted):
    by_id = "(id => document.getElementById(id))"
    titles = "Array.from(document.querySelectorAll('#articles .story strong'), n => n.textContent)"
    expected = json.dumps(ecb_title)
    fed = json.dumps(fed_title)
    expected_url = json.dumps(wanted)
    ready = f"{titles}.includes({fed}) && {titles}.includes({expected})"

    def filter_to_ecb():
        page.read(
            "(() => {const pick = document.querySelector('#source-filter'); "
            "pick.value = 'ecb-press'; pick.dispatchEvent(new Event('change')); return pick.value;})()"
        )
        return bool(page.wait(f"JSON.stringify({titles}) === JSON.stringify([{expected}])"))

    if not page.wait(ready) or not filter_to_ecb():
        return {"filter": False, "link": None, "retention": None, "stale": None}

    def open_and_check_link():
        page.read("window.__quantFixturePriorTitle = document.querySelector('#reader h2'); "
                  "document.querySelector('#articles .story').click()")
        return bool(page.wait(
            f"document.querySelector('#reader h2') !== window.__quantFixturePriorTitle && "
            f"document.querySelector('#reader h2')?.textContent === {expected} && "
            f"Array.from(document.querySelectorAll('#reader a'), a => a.href).includes({expected_url})"
        ))

    link_ok = open_and_check_link()
    page.call("Page.reload")
    link_ok = bool(page.wait(ready) and filter_to_ecb() and open_and_check_link() and link_ok)

    ecb_source = ("Array.from(document.querySelectorAll('#sources label')).find("
                  "n => n.querySelector('span')?.firstChild?.textContent === 'European Central Bank')")
    if not page.read(f"(() => {{const row = ({ecb_source}); if (!row) return false; "
                     "row.querySelector('input').click(); return true;})()"):
        return {"filter": True, "link": link_ok, "retention": False, "stale": None}
    page.read("document.getElementById('refresh').click()")
    saw_failure = page.wait(f"{by_id}('status').textContent.includes('1 source failures')")
    retention = bool(
        saw_failure and page.wait(f"JSON.stringify({titles}) === JSON.stringify([{expected}])")
        and page.wait(f"/Unavailable/.test(({ecb_source})?.textContent || '') && "
                      f"/Last valid feed/.test(({ecb_source})?.textContent || '')")
        and open_and_check_link()
    )
    stale = None if not retention else bool(page.read(
        f"[/\\bstale\\b/i, /\\bcached\\b/i, /\\blast known good\\b/i].some("
        f"pattern => [({ecb_source}), {by_id}('status'), {by_id}('articles'), {by_id}('reader')]"
        ".some(el => pattern.test(el?.innerText || '')))"
    ))
    return {"filter": True, "link": link_ok, "retention": retention, "stale": stale}
