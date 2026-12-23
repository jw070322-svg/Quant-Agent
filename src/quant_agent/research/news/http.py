"""HTTP transport for the news module.

``LiveTransport`` wraps stdlib urllib with bounded timeout, exponential
backoff honoring Retry-After, and a per-source minimum request interval
(rate limiting). ``FixtureTransport`` replays canned responses so the whole
pipeline runs offline in tests. ``decode_body`` honors the declared charset
and flags mojibake (replacement-char ratio) so callers can reject items.
"""
from __future__ import annotations

import re
import time
import urllib.error
import urllib.request


class FetchError(RuntimeError):
    """A request failed after retries (source-level failure for list calls)."""


class FetchResponse:
    __slots__ = ("url", "status", "body", "content_type")

    def __init__(self, url: str, status: int, body: bytes, content_type: str):
        self.url = url
        self.status = status
        self.body = body
        self.content_type = content_type


class Transport:
    def fetch(self, url: str, *, headers: dict | None = None) -> FetchResponse:
        raise NotImplementedError


class FixtureTransport(Transport):
    """Offline transport: URL -> (status, body) with body as bytes or str.

    A URL missing from the mapping raises FetchError, which lets tests
    simulate partial source failures and per-item detail-fetch failures.
    """

    def __init__(self, mapping: dict[str, tuple[int, bytes | str]] | None = None):
        self.mapping = {k: v for k, v in (mapping or {}).items()}
        self.calls: list[str] = []

    def add(self, url: str, body: bytes | str, status: int = 200) -> None:
        self.mapping[url] = (status, body)

    def fetch(self, url: str, *, headers: dict | None = None) -> FetchResponse:
        self.calls.append(url)
        if url not in self.mapping:
            raise FetchError(f"fixture: no canned response for {url}")
        value = self.mapping[url]
        if isinstance(value, tuple):
            status, body = value
        else:
            status, body = 200, value
        if isinstance(body, str):
            body = body.encode("utf-8")
        ctype = "application/json" if url.rstrip("/").split("?")[0].endswith(
            (".json", "data", "feed")) else "text/html; charset=utf-8"
        return FetchResponse(url=url, status=status, body=body, content_type=ctype)


class LiveTransport(Transport):
    """Real HTTP with retry/backoff. Rate limiting is enforced per-instance
    via ``min_interval_s`` (the pipeline uses one transport per source)."""

    _SLEEP_BEFORE_RETRY_HEADERS = ("retry-after",)

    def __init__(self, *, timeout_s: float = 20.0, max_retries: int = 2,
                 retry_base_wait_s: float = 2.0, min_interval_s: float = 0.0,
                 user_agent: str = "quant-agent-research-news/0.1 (local research)"):
        self.timeout_s = float(timeout_s)
        self.max_retries = int(max_retries)
        self.retry_base_wait_s = float(retry_base_wait_s)
        self.min_interval_s = float(min_interval_s)
        self._last_request_ts: float = 0.0
        self.user_agent = user_agent

    def _throttle(self) -> None:
        if self.min_interval_s <= 0 or self._last_request_ts == 0.0:
            self._last_request_ts = time.monotonic()
            return
        elapsed = time.monotonic() - self._last_request_ts
        wait = self.min_interval_s - elapsed
        if wait > 0:
            time.sleep(wait)
        self._last_request_ts = time.monotonic()

    def fetch(self, url: str, *, headers: dict | None = None) -> FetchResponse:
        last_exc: Exception | None = None
        retry_after: float | None = None
        for attempt in range(self.max_retries + 1):
            self._throttle()
            req = urllib.request.Request(url, headers={
                "User-Agent": self.user_agent,
                "Accept": "*/*",
                **(headers or {}),
            })
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    return FetchResponse(
                        url=url, status=resp.status,
                        body=resp.read(),
                        content_type=resp.headers.get("Content-Type", ""),
                    )
            except urllib.error.HTTPError as exc:
                last_exc = exc
                if exc.code in (429, 500, 502, 503, 504):
                    ra = exc.headers.get("Retry-After") if exc.headers else None
                    retry_after = float(ra) if ra and ra.strip().isdigit() else None
                    # fall through to retry below
                else:
                    raise FetchError(f"HTTP {exc.code} for {url}") from exc
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                last_exc = exc
            if attempt < self.max_retries:
                wait = self.retry_base_wait_s * (attempt + 1)
                if retry_after:
                    wait = max(wait, retry_after)
                time.sleep(wait)
        raise FetchError(
            f"{type(last_exc).__name__}: {last_exc} (after {self.max_retries + 1} attempts) for {url}"
        ) from last_exc


_CHARSET_RE = re.compile(r"charset=([A-Za-z0-9_\-]+)", re.I)


def decode_body(resp: FetchResponse, *, mojibake_ratio: float = 0.02) -> tuple[str, str, bool]:
    """Decode bytes honoring the declared charset; fallback chain utf-8→gbk.

    Returns (text, charset, mojibake_flag). Mojibake = replacement-char ratio
    above threshold after the declared/primary decode attempt.
    """
    declared = ""
    m = _CHARSET_RE.search(resp.content_type or "")
    if m:
        declared = m.group(1)
    candidates = [c.lower() for c in (declared,) if c]
    for cand in ("utf-8", "gbk"):
        if cand not in candidates:
            candidates.append(cand)
    body = resp.body
    best: tuple[str, str, float] | None = None
    for charset in candidates:
        try:
            text = body.decode(charset, errors="replace")
        except (LookupError, UnicodeError):
            continue
        ratio = text.count("\ufffd") / max(len(text), 1)
        if best is None or ratio < best[2]:
            best = (text, charset, ratio)
        if ratio <= mojibake_ratio:
            return text, charset, False
    if best is None:
        return body.decode("utf-8", errors="replace"), "utf-8", True
    text, charset, ratio = best
    return text, charset, ratio > mojibake_ratio
