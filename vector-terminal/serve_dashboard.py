"""Serve the paper desk, market quotes and official News Desk on loopback."""
import json
import math
import os
import secrets
import sqlite3
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from news_feed import NewsFeed, checkout
from task_reports import load_task_runs

REPORT_ROOT = Path(__file__).resolve().parent / "artifacts" / "tasks"
NEWS = NewsFeed(checkout())
NEWS_TOKEN = secrets.token_urlsafe(32)

SYMBOLS = ("^GSPC", "^IXIC", "^DJI")
EQUITIES = ("NVDA", "AAPL", "MSFT", "AMZN", "META", "TSLA")
IDENTITY = "vector-terminal-market-feed-v4-news"
ADDRESS = ("127.0.0.1", 8765)
URL = "http://127.0.0.1:8765/"
SOURCE = Path(__file__).resolve().parent / "src"
cache_locks = {symbols: threading.Lock() for symbols in (SYMBOLS, EQUITIES)}
cache = {}


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def read_quote(symbol, meta):
    instrument = "INDEX" if symbol in SYMBOLS else "EQUITY"
    if meta.get("symbol") != symbol or meta.get("instrumentType") != instrument:
        raise ValueError("Unexpected instrument")
    price, timestamp = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    if not positive(price) or not positive(timestamp):
        raise ValueError("Missing price or market timestamp")
    previous = meta.get("chartPreviousClose")
    period = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    return dict(symbol=symbol, price=price, timestamp=timestamp,
                changePct=(price / previous - 1) * 100 if positive(previous) else None,
                previousClose=previous if positive(previous) else None,
                opening=period.get("start") if positive(period.get("start")) else None,
                closing=period.get("end") if positive(period.get("end")) else None)


def fetch(symbol):
    url = "https://query1.finance.yahoo.com/v8/finance/chart/" + quote(symbol, safe="")
    request = Request(url + "?interval=1m&range=1d", headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urlopen(request, timeout=6) as response:
            meta = json.load(response)["chart"]["result"][0]["meta"]
        return read_quote(symbol, meta)
    except (URLError, OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return {"symbol": symbol, "error": "Unavailable"}


def snapshot(symbols=SYMBOLS):
    with cache_locks[symbols]:
        expires, quotes = cache.get(symbols, (0, None))
        if time.monotonic() >= expires:
            with ThreadPoolExecutor(max_workers=len(symbols)) as pool:
                quotes = list(pool.map(fetch, symbols))
            cache[symbols] = (time.monotonic() + 10, quotes)
        return quotes


class Dashboard(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(SOURCE), **kwargs)

    def do_GET(self):
        if self.path == "/api/news":
            self.send_news()
        elif self.path == "/api/tasks/runs":
            self.send_task_runs()
        elif self.path == "/api/indices":
            self.send_json(snapshot())
        elif self.path == "/api/equities":
            self.send_json(snapshot(EQUITIES))
        elif self.path == "/api/identity":
            self.send_json(IDENTITY)
        else:
            super().do_GET()

    def send_task_runs(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        if (host not in (f"127.0.0.1:{port}", f"localhost:{port}")
                or self.headers.get("Origin", f"http://{host}") != f"http://{host}"
                or self.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none")):
            return self.send_json({"error": "Invalid local request."}, 403)

        # Only the server operator can select the fixed sibling. Never mix histories.
        root = REPORT_ROOT
        source = os.environ.get("QUANT_TASK_REPORT_SOURCE")
        if source is not None:
            terminal = root.parent.parent
            worktrees = terminal.parent.parent
            if source != "frontend" or terminal.name != "vector-terminal" or worktrees.name != "worktrees":
                return self.send_json({"schema_version": 1, "state": "invalid", "runs": []})
            root = worktrees / "frontend" / "vector-terminal" / "artifacts" / "tasks"
        self.send_json(load_task_runs(root))

    def do_POST(self):
        if self.path == "/api/news/refresh":
            self.send_news(refresh=True)
        else:
            self.send_error(501, "Unsupported method")

    def send_news(self, *, refresh=False):
        host = self.headers.get("Host")
        if host not in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"):
            return self.send_json({"error": "Invalid local host."}, 403)
        if refresh:
            token = self.headers.get("X-News-Token", "")
            if (self.headers.get("Origin") != "http://" + host or not token.isascii()
                    or not secrets.compare_digest(token, NEWS_TOKEN)):
                return self.send_json({"error": "Reload News Desk to refresh."}, 403)
            if self.headers.get("Content-Length", "0") != "0" or "Transfer-Encoding" in self.headers:
                return self.send_json({"error": "Refresh takes no parameters."}, 400)
        try:
            data = NEWS.snapshot(refresh=refresh)
            self.send_json({**data, "token": NEWS_TOKEN})
        except (ImportError, FileNotFoundError, AttributeError):
            self.send_json({"error": "Check the News Desk checkout and Python environment, then relaunch."}, 503)
        except (OSError, sqlite3.Error, ValueError, TypeError, LookupError):
            self.send_json({"error": "Check the official news database and source policy, then retry."}, 503)

    def send_json(self, payload, status=200):
        body = json.dumps(payload, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    try:
        server = ThreadingHTTPServer(ADDRESS, Dashboard)
    except OSError:
        with urlopen(URL + "api/identity", timeout=2) as response:
            if json.load(response) != IDENTITY:
                raise SystemExit("Close the previous dashboard server on port 8765 and relaunch.")
        webbrowser.open(URL)
        return
    with server:
        print("Vector Terminal at " + URL + " (Ctrl+C to stop)", flush=True)
        webbrowser.open(URL)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
