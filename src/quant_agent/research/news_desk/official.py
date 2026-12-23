"""Allowlisted first-party release headlines. Article pages are never requested."""
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import http.client
import json
import re
import socket
import ssl
from threading import Thread
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree as XML
from zoneinfo import ZoneInfo

from ..news.cleaning import TimeResult
from ..news.config import load_news_config
from ..news.scoring import compute_factors


BLS_SOCIAL_DID = "did:plc:dzpnwlfj7kwi32oxkhxm4dbr"
BLS_SOCIAL_URI = re.compile(rf"at://{re.escape(BLS_SOCIAL_DID)}/app\.bsky\.feed\.post/(?P<key>[a-z0-9]{{13}})")
BLS_RELEASE_LINKS = {
    "bls-empsit": "https://www.bls.gov/news.release/empsit.nr0.htm",
    "bls-cpi": "https://www.bls.gov/news.release/cpi.nr0.htm",
}


OFFICIAL = {
    "fed-monetary": {
        "name": "Federal Reserve Board",
        "region": "United States",
        "language": "en",
        "topic": "Central banking",
        "coverage": "Monetary policy press releases",
        "feed": "https://www.federalreserve.gov/feeds/press_monetary.xml",
        "path": re.compile(r"/newsevents/pressreleases/monetary\d{8}[a-z]*\.htm"),
        "bylines": ("board of governors of the federal reserve system",),
    },
    "fed-bcreg": {
        "name": "Federal Reserve Board",
        "region": "United States",
        "language": "en",
        "topic": "Financial regulation",
        "kind": "official",
        "coverage": "Banking and consumer regulatory policy press releases",
        "feed": "https://www.federalreserve.gov/feeds/press_bcreg.xml",
        "directory": "https://www.federalreserve.gov/feeds/feeds.htm",
        "path": re.compile(r"/newsevents/pressreleases/bcreg\d{8}[a-z]*\.htm"),
        "attribution": "Source: Federal Reserve Board.",
        "bylines": ("board of governors of the federal reserve system",),
        "blocks": ("macro", "government"),
    },
    "fed-enforcement": {
        "name": "Federal Reserve Board",
        "region": "United States",
        "language": "en",
        "topic": "Financial enforcement",
        "kind": "official",
        "coverage": "Enforcement action press releases",
        "feed": "https://www.federalreserve.gov/feeds/press_enforcement.xml",
        "directory": "https://www.federalreserve.gov/feeds/feeds.htm",
        "terms": "https://www.federalreserve.gov/disclaimer.htm",
        "path": re.compile(r"/newsevents/pressreleases/enforcement\d{8}[a-z]*\.htm"),
        "attribution": "Source: Federal Reserve Board.",
        "bylines": ("board of governors of the federal reserve system",),
        "blocks": ("macro", "government"),
    },
    "bls-empsit": {
        "name": "US Bureau of Labor Statistics",
        "region": "United States",
        "language": "en",
        "topic": "Labour",
        "kind": "official",
        "coverage": "Employment Situation news releases",
        "feed": "https://www.bls.gov/feed/empsit.rss",
        "directory": "https://www.bls.gov/feed/",
        "terms": "https://www.bls.gov/opub/copyright-information.htm",
        "path": re.compile(r"/news\.release/archives/empsit_(?P<month>0[1-9]|1[0-2])(?P<day>0[1-9]|[12][0-9]|3[01])"
                           r"(?P<year>20[0-9]{2})\.htm"),
        "bylines": ("bureau of labor statistics", "u.s. bureau of labor statistics"),
        "blocks": ("macro", "government"),
        "attribution": "Source: U.S. Bureau of Labor Statistics.",
    },
    "bls-cpi": {
        "name": "US Bureau of Labor Statistics",
        "region": "United States",
        "language": "en",
        "topic": "Inflation",
        "kind": "official",
        "coverage": "Consumer Price Index news releases",
        "feed": "https://www.bls.gov/feed/cpi.rss",
        "directory": "https://www.bls.gov/feed/",
        "terms": "https://www.bls.gov/opub/copyright-information.htm",
        "path": re.compile(r"/news\.release/archives/cpi_(?P<month>0[1-9]|1[0-2])(?P<day>0[1-9]|[12][0-9]|3[01])"
                           r"(?P<year>20[0-9]{2})\.htm"),
        "bylines": ("bureau of labor statistics", "u.s. bureau of labor statistics"),
        "blocks": ("macro", "government"),
        "attribution": "Source: U.S. Bureau of Labor Statistics.",
    },
    "bls-social": {
        "name": "US Bureau of Labor Statistics (Bluesky backup)",
        "region": "United States",
        "language": "en",
        "topic": "Labour and inflation",
        "kind": "official",
        "coverage": "Official Employment Situation and CPI release alerts via Bluesky",
        "feed": ("https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed?"
                 "actor=did%3Aplc%3Adzpnwlfj7kwi32oxkhxm4dbr&limit=100&filter=posts_no_replies"),
        "directory": "https://www.bls.gov/about-bls/dissemination.htm",
        "terms": "https://www.bls.gov/opub/copyright-information.htm",
        "article_host": "bsky.app",
        "path": re.compile(rf"/profile/{re.escape(BLS_SOCIAL_DID)}/post/[a-z0-9]{{13}}"),
        "format": "bls-social-json", "max_items": 100,
        "blocks": ("macro", "government"),
        "attribution": "Source: U.S. Bureau of Labor Statistics (official Bluesky release alert).",
    },
    "ecb-press": {
        "name": "European Central Bank",
        "region": "Euro area",
        "language": "en",
        "topic": "Central banking",
        "coverage": "English-language ECB press releases",
        "feed": "https://www.ecb.europa.eu/rss/press.html",
        "path": re.compile(r"/press/pr/date/\d{4}/html/ecb\.(?:pr|mp)\d{6}(?:_\d+)?(?:~[a-z0-9]+)?\.en\.html"),
        "bylines": ("ecb",),
    },
    "statcan-labour": {
        "name": "Statistics Canada",
        "region": "Canada",
        "language": "en",
        "topic": "Labour",
        "coverage": "Labour releases from The Daily",
        "feed": "https://www150.statcan.gc.ca/n1/rss/dai-quo/14-eng.atom",
        "directory": "https://www.statcan.gc.ca/en/sc/rss",
        "terms": "https://www.statcan.gc.ca/en/terms-conditions/open-licence",
        "article_host": "www.statcan.gc.ca",
        "path": re.compile(r"/daily-quotidien/(?P<day>[0-9]{6})/dq(?P=day)[a-z]+-eng\.htm"),
        "blocks": ("macro", "government"),
        "attribution": ('Source: Statistics Canada, The Daily, {date}. Reproduced and '
                        'distributed on an "as is" basis with the permission of Statistics Canada.'),
    },
    "rba-media": {
        "name": "Reserve Bank of Australia",
        "region": "Australia",
        "language": "en",
        "topic": "Central banking",
        "coverage": "Media releases on policy, payments and financial stability",
        "feed": "https://www.rba.gov.au/rss/rss-cb-media-releases.xml",
        "directory": "https://www.rba.gov.au/updates/rss-feeds.html",
        "terms": "https://www.rba.gov.au/copyright/",
        "path": re.compile(r"/media-releases/(?P<year>20(?P<short_year>[0-9]{2}))/mr-(?P=short_year)-[0-9]{2,3}\.html"),
        "blocks": ("macro", "government"),
        "bylines": ("rba",),
        "attribution": "Source: Reserve Bank of Australia {year}.",
    },
    "fao-news": {
        "name": "FAO",
        "region": "Global (FAO)",
        "language": "en",
        "topic": "Food and agriculture",
        "coverage": "FAO releases on food prices, agriculture and food security",
        "feed": "https://www.fao.org/feeds/fao-newsroom-rss",
        "directory": "https://www.fao.org/newsroom/en",
        "terms": "https://www.fao.org/contact-us/terms/en/",
        "path": re.compile(r"/newsroom/detail/[a-z0-9][a-z0-9_-]{0,239}/en"),
        "blocks": ("industry", "government"),
        "bylines": ("food and agriculture organization of the united nations",),
    },
    **{
        f"hkma-{lang}": {
            "name": "Hong Kong Monetary Authority",
            "region": "Hong Kong SAR",
            "language": language,
            "topic": "Central banking",
            "coverage": f"HKMA press releases ({label})",
            "feed": f"https://api.hkma.gov.hk/public/press-releases?lang={lang}&pagesize=50",
            "directory": "https://apidocs.hkma.gov.hk/documentation/press-releases/",
            "terms": "https://www.hkma.gov.hk/eng/other-information/terms-and-conditions-of-use/",
            "article_host": "www.hkma.gov.hk",
            "path": re.compile(rf"/{path}/news-and-media/press-releases/(?P<year>20[0-9]{{2}})/"
                               r"(?P<month>[0-9]{2})/(?P<release_id>(?P=year)(?P=month)[0-9]{2}-[0-9]{1,4})/"),
            "format": "hkma-json", "max_items": 50,
            "blocks": ("macro", "government"),
            "attribution": "Source: Hong Kong Monetary Authority (HKMA). Intellectual property rights belong to HKMA.",
        }
        for lang, language, label, path in (("en", "en", "English", "eng"),
                                            ("tc", "zh-Hant", "Traditional Chinese", "chi"))
    },
    "ons-published": {
        "name": "Office for National Statistics",
        "region": "United Kingdom", "language": "und", "languages": ("en", "und"),
        "topic": "Official statistics",
        "coverage": "ONS published statistical releases; unspecified language retained as unknown",
        "feed": "https://api.beta.ons.gov.uk/v1/search/releases?release-type=type-published&sort=release_date_desc&limit=50",
        "directory": "https://developer.ons.gov.uk/search/search-releases/",
        "terms": "https://www.ons.gov.uk/help/terms-conditions",
        "article_host": "www.ons.gov.uk",
        "path": re.compile(r"/releases/[a-z0-9][a-z0-9-]{0,239}"),
        "format": "ons-json", "max_items": 50,
        "blocks": ("macro", "government"),
        "attribution": "Source: Office for National Statistics (ONS), Crown copyright; Open Government Licence v3.0 (except where otherwise stated).",
    },
}
FEEDS = frozenset(source["feed"] for source in OFFICIAL.values())
JSON_FEEDS = frozenset(source["feed"] for source in OFFICIAL.values() if source.get("format"))
TIMEOUT = 10
# Wall-clock bound for one source. Socket timeouts do not reach every blocking call.
SOURCE_BUDGET = 20
MAX_BYTES = 2 * 1024 * 1024
MAX_ITEMS = 100
REGISTRY_VERSION = "official-2026-12-v8"


class FeedError(ValueError):
    """Safe source-level failure for display and local status."""

    def __init__(self, message, *, kind="invalid_feed", retry_after=None, stage=None, detail=None,
                 http_status=None):
        super().__init__(message)
        self.kind = kind
        self.retry_after = retry_after
        # Where the attempt stopped and why, as fixed words; never the exception text.
        self.stage, self.detail, self.http_status = stage, detail, http_status


# The fetch worker reports the stage it is about to enter. A process frozen inside a blocking
# call cannot explain itself, so the marker always precedes the call.
PROGRESS = ContextVar("news_fetch_progress", default=None)


def failure_site(error, stage):
    """Fixed (stage, detail) words for a transport failure; the exception text is never kept."""
    # urllib wraps the socket error in URLError.reason (itself a string for some proxy errors).
    if isinstance(error, URLError) and not isinstance(error.reason, str):
        error = error.reason
    if isinstance(error, ssl.SSLCertVerificationError):
        return "tls", "certificate"
    if isinstance(error, ssl.SSLError):
        return "tls", "protocol"
    if isinstance(error, socket.gaierror):
        return "resolve", "dns"
    if isinstance(error, http.client.RemoteDisconnected):
        return "http", "closed"
    if isinstance(error, ConnectionRefusedError):
        return "connect", "refused"
    if isinstance(error, TimeoutError):
        return stage, "timeout"
    if isinstance(error, ConnectionResetError):
        return stage, "reset"
    if isinstance(error, ConnectionAbortedError):
        return stage, "aborted"
    if isinstance(error, http.client.HTTPException):
        return "http", "protocol"
    if getattr(error, "winerror", None) in (10050, 10051, 10065):
        return "connect", "no_route"
    return stage, "os_error"


@dataclass(frozen=True)
class FeedReply:
    body: bytes | None
    validators: dict


def retry_after_timestamp(value):
    if not value or len(value) > 120:
        return None
    if value.isascii() and value.isdigit():
        return time.time() + min(int(value), 10**10)
    try:
        parsed = parsedate_to_datetime(value)
        return parsed.timestamp() if parsed.utcoffset() is not None else None
    except (ValueError, OverflowError, OSError):
        return None


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_feed(url, validators=None):
    if url not in FEEDS:
        raise FeedError("Feed is outside the official registry.")
    headers = {"User-Agent": "QuantAgent-NewsDesk/3 (public release metadata reader)",
               "Accept": ("application/json" if url in JSON_FEEDS else
                          "application/rss+xml, application/atom+xml, application/xml, text/xml"),
               "Accept-Encoding": "identity"}
    for key, name in (("etag", "If-None-Match"), ("last_modified", "If-Modified-Since")):
        value = (validators or {}).get(key)
        if isinstance(value, str) and len(value) <= 512 and value.isascii() and value.isprintable():
            headers[name] = value
    request = Request(url, headers=headers)
    deadline = time.monotonic() + TIMEOUT
    report = PROGRESS.get()
    stage = "context"
    try:
        if report:
            report(stage)
        opener = build_opener(NoRedirects())
        stage = "connect"
        if report:
            report(stage)
        with opener.open(request, timeout=TIMEOUT) as response:
            if response.status != 200:
                raise FeedError(f"Unexpected HTTP {response.status}.", stage="http",
                                http_status=response.status)
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise FeedError("Unexpected response encoding.", stage="http")
            data = bytearray()
            stage = "read"
            if report:
                report(stage)
            while time.monotonic() < deadline:
                chunk = response.read1(min(65536, MAX_BYTES + 1 - len(data)))
                if time.monotonic() >= deadline:
                    break
                if not chunk:
                    body = bytes(data)
                    if validators is None:
                        return body
                    return FeedReply(body, {"etag": response.headers.get("ETag"),
                                            "last_modified": response.headers.get("Last-Modified")})
                data.extend(chunk)
                if len(data) > MAX_BYTES:
                    raise FeedError("Feed exceeds the 2 MiB limit.")
            raise FeedError("Feed read deadline exceeded.", kind="transient", stage="read", detail="timeout")
    except HTTPError as exc:
        code = exc.code
        retry_after = retry_after_timestamp(exc.headers.get("Retry-After") if exc.headers else None)
        exc.close()
        if code == 304 and ("If-None-Match" in headers or "If-Modified-Since" in headers):
            return FeedReply(None, validators)
        kind = {403: "blocked", 429: "throttled", 408: "transient"}.get(code)
        kind = kind or ("transient" if 500 <= code < 600 else "http_error")
        raise FeedError(f"HTTP {code}.", kind=kind, retry_after=retry_after, stage="http",
                        detail="status", http_status=code) from None
    except (URLError, OSError, http.client.HTTPException) as exc:
        stage, detail = failure_site(exc, stage)
        raise FeedError("Connection or response read failed.", kind="transient", stage=stage,
                        detail=detail) from None


DC = "{http://purl.org/dc/elements/1.1/}"
RSS = "{http://purl.org/rss/1.0/}"
ATOM = "{http://www.w3.org/2005/Atom}"
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
XHTML = "{http://www.w3.org/1999/xhtml}"


def feed_entries(data):
    if len(data) > MAX_BYTES:
        raise FeedError("Feed exceeds the 2 MiB limit.")
    try:
        document = data.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", document, flags=re.I):
            raise FeedError("XML document types and entities are disabled.")
        root = XML.fromstring(document)
    except (UnicodeError, XML.ParseError):
        raise FeedError("Invalid UTF-8 XML.") from None
    if root.tag == "rss" and root.find("channel") is not None:
        return root.findall("./channel/item"), ""
    if root.tag == RDF + "RDF" and root.find(RSS + "channel") is not None:
        return root.findall(RSS + "item"), RSS
    if root.tag == ATOM + "feed":
        return root.findall(ATOM + "entry"), ATOM
    raise FeedError("Unsupported feed format.")


def parse_publication(raw):
    if not raw:
        return TimeResult(None, "none", ["missing_publication_time"])
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            datetime.fromisoformat(raw)
            return TimeResult(None, "date", ["date_only"], raw)
        try:
            published = datetime.fromisoformat(raw)
        except ValueError:
            published = parsedate_to_datetime(raw)
        if published.utcoffset() is not None:
            return TimeResult(published, "full", [], raw)
    except (ValueError, OverflowError):
        pass
    return TimeResult(None, "none", ["invalid_or_unzoned_publication_time"], raw)


def clean_title(text):
    """Edge whitespace is dropped; a space separator inside a title is kept as published.

    Any other unprintable character, markup or an empty result disqualifies the title.
    """
    title = text.strip() if isinstance(text, str) else ""
    if (not 0 < len(title) <= 520 or "<" in title
            or any(not ch.isprintable() and unicodedata.category(ch) != "Zs" for ch in title)):
        return None
    return title


def release_url(url, source):
    if len(url) > 1024 or not url.isascii() or any(not ch.isprintable() or ch.isspace() for ch in url):
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    host = source.get("article_host") or urlsplit(source["feed"]).netloc
    if parsed.scheme != "https" or parsed.netloc != host or parsed.query or parsed.fragment:
        return None
    # ECB currently emits a doubled leading slash in links relative to its own origin.
    path = parsed.path
    if host == "www.ecb.europa.eu" and path.startswith("//press/"):
        path = path[1:]
    if not source["path"].fullmatch(path):
        return None
    return parsed._replace(path=path).geturl()


def release_title(headline, source_id):
    if headline is None:
        return ""
    if source_id == "statcan-labour" and headline.get("type") == "xhtml":
        # The Daily wraps its reference period in a span. Keep only its visible text.
        div = headline.find(XHTML + "div")
        if len(headline) == 1 and div is not None and all(
            span.tag == XHTML + "span" and len(span) == 0 for span in div
        ):
            return " ".join("".join(div.itertext()).split())
        return ""
    return (headline.text or "").strip() if not len(headline) else ""


def json_entries(data, source):
    """Strict envelopes; never fall back to HTML or recursively discover URLs."""
    if len(data) > MAX_BYTES:
        raise FeedError("Feed exceeds the 2 MiB limit.")
    try:
        def unique(pairs):
            obj = dict(pairs)
            if len(obj) != len(pairs):
                raise ValueError("Duplicate JSON field.")
            return obj

        def invalid_constant(value):
            raise ValueError("Non-JSON constant.")

        document = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique, parse_constant=invalid_constant)
        if source["format"] == "hkma-json":
            header = document["header"]
            if header["success"] is not True or header["err_code"] != "0000":
                raise ValueError("HKMA returned an unsuccessful response.")
            result = document["result"]
            rows = result["records"]
            if type(result["datasize"]) is not int or result["datasize"] != len(rows):
                raise ValueError("HKMA count mismatch.")
        elif source["format"] == "bls-social-json":
            rows = document["feed"]
        else:
            rows = document["releases"]
        if not isinstance(rows, list) or len(rows) > source["max_items"]:
            raise ValueError("Invalid or oversized records array.")
    except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
        raise FeedError("Invalid structured release response.") from None
    return rows


def reject(tally, reason):
    """Count why an entry was refused; counts are the only thing kept about it."""
    if tally is not None:
        tally[reason] = tally.get(reason, 0) + 1
    return None


def bls_release_link(url):
    """A link explicitly supplied by the BLS account to one national release family."""
    if not isinstance(url, str):
        return None
    for family, rolling in BLS_RELEASE_LINKS.items():
        if url == rolling:
            return family, False
        if release_url(url, OFFICIAL[family]) == url:
            return family, True
    return None


def bls_social_record(entry, source_id, source, as_of, config, tally):
    """Keep official release alerts only, with an immutable citation to the public post."""
    post = entry.get("post")
    if not isinstance(post, dict):
        return reject(tally, "bad_row")
    author, record = post.get("author"), post.get("record")
    if (not isinstance(author, dict) or author.get("did") != BLS_SOCIAL_DID
            or not isinstance(record, dict) or record.get("$type") != "app.bsky.feed.post"
            or entry.get("reason") is not None or entry.get("reply") is not None
            or record.get("reply") is not None):
        return reject(tally, "not_original")
    uri, raw, text = post.get("uri"), record.get("createdAt"), record.get("text")
    match = BLS_SOCIAL_URI.fullmatch(uri) if isinstance(uri, str) else None
    if not match or not isinstance(raw, str) or len(raw) > 120 or not isinstance(text, str):
        return reject(tally, "bad_fields")
    publication = parse_publication(raw)
    if publication.precision != "full" or publication.published > as_of:
        return reject(tally, "bad_time")
    local = publication.published.astimezone(ZoneInfo("America/New_York"))
    if local.hour * 60 + local.minute < 8 * 60 + 30:
        return reject(tally, "before_release_time")
    try:
        raw_text = text.encode("utf-8")
        facets = record.get("facets", [])
        if len(raw_text) > 3000 or not isinstance(facets, list):
            return reject(tally, "bad_fields")
        links, suffix = [], []
        for facet in facets:
            index, features = facet["index"], facet["features"]
            start, end = index["byteStart"], index["byteEnd"]
            if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(raw_text)
                    or not isinstance(features, list)):
                return reject(tally, "bad_facet")
            # UTF-8 byte positions must be on character boundaries.
            raw_text[:start].decode("utf-8")
            raw_text[start:end].decode("utf-8")
            for feature in features:
                feature_type = feature.get("$type")
                if feature_type == "app.bsky.richtext.facet#link":
                    links.append(feature.get("uri"))
                    suffix.append(start)
                elif feature_type == "app.bsky.richtext.facet#tag":
                    suffix.append(start)
        if len(links) != 1 or not (release := bls_release_link(links[0])):
            return reject(tally, "off_topic")
        title = clean_title(raw_text[:min(suffix)].decode("utf-8"))
    except (AttributeError, KeyError, TypeError, UnicodeError):
        return reject(tally, "bad_facet")
    if title is None:
        return reject(tally, "bad_fields")
    family, archived = release
    metadata = {"attribution": source["attribution"], "language": "en", "release_family": family,
                "original_release_url": links[0]}
    if archived:
        archive = OFFICIAL[family]["path"].fullmatch(urlsplit(links[0]).path)
        if archive["month"] + archive["day"] + archive["year"] != local.strftime("%m%d%Y"):
            return reject(tally, "bad_date")
        # Join the existing RSS event only when the account actually linked that exact archive.
        metadata["event_id"] = family + ":" + hashlib.sha256(links[0].encode()).hexdigest()
    url = f"https://bsky.app/profile/{BLS_SOCIAL_DID}/post/{match['key']}"
    return headline_record(title, url, publication, source_id, source, as_of, config, **metadata)


def structured_record(entry, source_id, source, as_of, config, tally=None):
    if not isinstance(entry, dict):
        return reject(tally, "bad_row")
    if source["format"] == "bls-social-json":
        return bls_social_record(entry, source_id, source, as_of, config, tally)
    if source["format"] == "hkma-json":
        title, link, raw = (entry.get(key) for key in ("title", "link", "date"))
        language = source["language"]
    else:
        description = entry.get("description")
        if not isinstance(description, dict):
            return reject(tally, "bad_row")
        for key, value, reason in (("published", True, "not_published"), ("cancelled", False, "cancelled"),
                                   ("postponed", False, "postponed")):
            if description.get(key) is not value:
                return reject(tally, reason)
        title, raw = description.get("title"), description.get("release_date")
        reported_language = description.get("language")
        if reported_language in ("English", "en"):
            language = "en"
        elif reported_language is None or reported_language == "":
            language = "und"  # A missing field is not evidence that the text is English.
        else:
            return reject(tally, "unsupported_language")  # Not reviewed for this source.
        uri = entry.get("uri")
        if not isinstance(uri, str) or not uri.startswith("/releases/"):
            return reject(tally, "bad_uri")
        link = "https://www.ons.gov.uk" + uri
    title = clean_title(title)
    if title is None or not isinstance(link, str) or not isinstance(raw, str) or len(raw) > 120:
        return reject(tally, "bad_fields")
    url = release_url(link, source)
    if not url:
        return reject(tally, "off_path")
    publication = parse_publication(raw)
    if source["format"] == "hkma-json":
        release_id = source["path"].fullmatch(urlsplit(url).path)["release_id"]
        event_day = release_id.split("-")[0]
        if (publication.precision != "date" or raw.replace("-", "") != event_day
                or raw > as_of.astimezone(ZoneInfo("Asia/Hong_Kong")).date().isoformat()):
            return reject(tally, "bad_date")
        event_key = "hkma:" + release_id
        publication_zone = "Asia/Hong_Kong"
    else:
        if (not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                             r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})", raw)
                or publication.precision != "full" or publication.published > as_of):
            return reject(tally, "bad_time")
        release_id = urlsplit(url).path.split("/")[-1]
        event_key = "ons:" + release_id
        publication_zone = None  # Exact offset is retained in the original timestamp.
    return headline_record(title, url, publication, source_id, source, as_of, config,
                           attribution=source["attribution"], language=language,
                           release_id=release_id, event_id=hashlib.sha256(event_key.encode()).hexdigest(),
                           publication_zone=publication_zone)


def release_record(entry, ns, source_id, source, as_of, config, tally=None):
    title = clean_title(release_title(entry.find(ns + "title"), source_id))
    if title is None:
        return reject(tally, "no_title")
    if ns == ATOM:
        link = next((node.get("href", "") for node in entry.findall(ATOM + "link")
                     if node.get("rel", "alternate") == "alternate"), "")
    else:
        link = entry.findtext(ns + "link", "")
    url = release_url(link.strip(), source)
    if not url:
        return reject(tally, "off_path")
    # An explicit syndicated-source marker disqualifies an item.
    if any(entry.find(prefix + "source") is not None for prefix in {ns, ATOM, DC, ""}):
        return reject(tally, "syndicated")
    names = {source["name"].casefold(), *source.get("bylines", ())}
    bylines = [node.findtext(prefix + "name") or node.text
               for prefix in {ns, ATOM, ""} for node in entry.findall(prefix + "author")]
    bylines.extend(node.text for node in entry.findall(DC + "creator"))
    if any(byline and byline.strip() and byline.strip().casefold() not in names for byline in bylines):
        return reject(tally, "byline")
    raw = (entry.findtext(ns + "pubDate") or entry.findtext(DC + "date")
           or entry.findtext(ns + "published") or "").strip()[:120]
    release_path = source["path"].fullmatch(urlsplit(url).path)
    attribution = {}
    if source_id == "statcan-labour":
        try:
            release_day = datetime.strptime("20" + release_path["day"], "%Y%m%d").date().isoformat()
        except ValueError:
            return reject(tally, "bad_date")
        # Atom "updated" can be a correction. The release permalink gives the calendar date.
        raw = raw or release_day
        attribution["attribution"] = source["attribution"].format(date=release_day)
    elif source_id == "rba-media":
        attribution["attribution"] = source["attribution"].format(year=release_path["year"])
    elif source.get("attribution"):
        # A fixed citation needs no value from the release.
        attribution["attribution"] = source["attribution"]
    publication = parse_publication(raw)
    if source_id in ("bls-empsit", "bls-cpi"):
        # The archive link carries the release day; it must be the publication date at the release's own offset.
        try:
            release_day = date(int(release_path["year"]), int(release_path["month"]), int(release_path["day"]))
        except ValueError:
            return reject(tally, "bad_date")
        if publication.precision != "full" or publication.published.date() != release_day:
            return reject(tally, "bad_date")
    return headline_record(title, url, publication, source_id, source, as_of, config, **attribution)


def headline_record(title, url, publication, source_id, source, as_of, config, **metadata):
    monetary = source_id == "fed-monetary" or "/ecb.mp" in url
    section = "宏观政策" if monetary else "Official press releases"
    factors = compute_factors(title=title, content="", section=section, text=title,
                              time_result=publication, as_of=as_of, cfg=config)
    return {
        "article_id": source_id + ":" + hashlib.sha256(url.encode()).hexdigest(),
        "source_id": source_id, "title": title, "content": "", "url": url,
        "content_basis": "headline_only", "source_registry_version": REGISTRY_VERSION,
        "content_hash": hashlib.sha256(title.encode()).hexdigest(),
        "published": publication.published.timestamp() if publication.published else None,
        "raw_time": publication.raw_value, "time_precision": publication.precision,
        "time_flags": publication.flags,
        "section": section, "blocks": source.get("blocks", ("macro", "government") if monetary else ("government",)),
        **metadata,
        "score": float(factors.score), "rules_version": config.rules_version,
        "score_as_of": as_of.timestamp(), "rules_fingerprint": config.fingerprint,
        "factors": {"impact": str(factors.i), "completeness": str(factors.q),
                    "freshness": str(factors.f), "evidence": factors.evidence},
    }


def observe(source_id, source, fetch, clock, state, config, status, report):
    """Fetch, parse and validate one source; update its status in place and return accepted records."""
    try:
        prior = (state or {}).get(source_id, {})
        reply = fetch(source["feed"]) if fetch else fetch_feed(
            source["feed"], prior.get("validators", {}) if state is not None else None)
        if isinstance(reply, FeedReply):
            status["validators"] = reply.validators
            if reply.body is None:
                if not prior.get("last_valid_observation"):
                    raise FeedError("Unexpected unchanged response.")
                status.update(status=prior.get("last_valid_status", "ok"), unchanged=True,
                              last_valid_observation=clock(),
                              latest_publication=prior.get("latest_publication"))
                return []
            reply = reply.body
        report("parse")
        if source.get("format"):
            records, ns = json_entries(reply, source), None
        else:
            records, ns = feed_entries(reply)
        if len(records) > MAX_ITEMS:
            raise FeedError("Feed exceeds the 100-item limit.")
    except FeedError as exc:
        status.pop("validators", None)
        status.update(status="failed", error=str(exc), failure_kind=exc.kind, retry_after=exc.retry_after,
                      stage=exc.stage or "parse", detail=exc.detail)
        if exc.http_status:
            status["http_status"] = exc.http_status
        return []
    valid_at = clock()
    as_of = datetime.fromtimestamp(valid_at, timezone.utc)
    report("validate")
    accepted, tally = {}, {}
    for entry in records:
        record = (structured_record(entry, source_id, source, as_of, config, tally) if source.get("format")
                  else release_record(entry, ns, source_id, source, as_of, config, tally))
        if record is None:
            status["rejected"] += 1
        elif record["article_id"] in accepted:
            tally["duplicate"] = tally.get("duplicate", 0) + 1
        else:
            accepted[record["article_id"]] = record
    times = [item["published"] for item in accepted.values() if item["published"] is not None]
    status.update(status="ok" if accepted else "empty", accepted=len(accepted),
                  last_valid_observation=valid_at, latest_publication=max(times, default=None))
    if tally:
        status["rejections"] = dict(sorted(tally.items()))
    return list(accepted.values())


# Workers abandoned at their budget, by feed. A second request to the same feed waits for the first to end.
_IN_FLIGHT = {}


def collect_official(selected, fetch=None, clock=time.time, state=None, *, budget=SOURCE_BUDGET, progress=None):
    if not isinstance(selected, list) or any(not isinstance(s, str) or s not in OFFICIAL for s in selected):
        raise ValueError("Select known official sources.")
    if not selected:
        return [], {}
    config = load_news_config()
    articles, statuses = [], {}
    for source_id in dict.fromkeys(selected):
        source = OFFICIAL[source_id]
        began = time.monotonic()
        status = {"last_attempt": clock(), "accepted": 0, "rejected": 0}
        statuses[source_id] = status
        pending = _IN_FLIGHT.get(source["feed"])
        if pending is not None and pending.is_alive():
            status.update(status="failed", error="Source budget exceeded.", failure_kind="deadline",
                          stage="request", detail="still_running")
        else:
            box, reached = {}, {}

            def report(stage, source_id=source_id, reached=reached, progress=progress):
                reached["stage"] = stage
                if progress:
                    progress(source_id, stage)

            def work(source_id=source_id, source=source, status=status, box=box, report=report):
                token = PROGRESS.set(report)
                try:
                    box["records"] = observe(source_id, source, fetch, clock, state, config, status, report)
                except BaseException as exc:
                    box["error"] = exc
                finally:
                    PROGRESS.reset(token)

            worker = Thread(target=work, daemon=True, name="news-fetch")
            worker.start()
            worker.join(budget)
            if worker.is_alive():
                # The worker is left to finish or be discarded at process exit; its reply is never used.
                _IN_FLIGHT[source["feed"]] = worker
                status.update(status="failed", error="Source budget exceeded.", failure_kind="deadline",
                              stage=reached.get("stage", "request"), detail="budget")
            else:
                if "error" in box:
                    raise box["error"]
                articles.extend(box["records"])
        status["duration_ms"] = round((time.monotonic() - began) * 1000)
    return articles, statuses
