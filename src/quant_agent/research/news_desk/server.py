"""Loopback-only HTTP API and fixed News Desk assets."""
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
from threading import Event, Thread
from urllib.parse import parse_qs, urlsplit
from uuid import UUID
import webbrowser

from .fixtures import BLOCKS, collect
from .refresh import run_refresh
from .resilience import route_matrix
from .store import CATALOG
from .worker import Worker, citation, evaluate

ASSETS = {
    "/": ("index.html", "text/html"),
    "/desk.css": ("desk.css", "text/css"),
    "/desk.js": ("desk.js", "text/javascript"),
}
UI = Path(__file__).with_name("ui")


def event_id(value):
    return str(UUID(str(value)))


def item_id(value):
    value = int(value)
    if not 0 < value < 2**63:
        raise ValueError("Invalid article revision identifier.")
    return value


def checked_bool(value):
    if type(value) is not bool:
        raise ValueError("Expected true or false.")
    return value


def check_corpus(corpus):
    if not isinstance(corpus, str) or corpus not in CATALOG:
        raise ValueError("Unknown news corpus.")
    return corpus


class Handler(BaseHTTPRequestHandler):
    server_version = "QuantAgentNewsDesk/1"

    def log_message(self, *args):
        # Reader paths and searches are personal and stay out of server logs.
        pass

    def send(self, value, status=HTTPStatus.OK, content_type="application/json"):
        data = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.dispatch(self.read)

    def do_POST(self):
        self.dispatch(self.write)

    def dispatch(self, action):
        if self.headers.get("Host") != self.server.host:
            self.send({"error": "Invalid local host."}, 403)
            return
        path = urlsplit(self.path)
        try:
            action(path.path, parse_qs(path.query))
        except LookupError:
            self.send({"error": "Resource unavailable."}, 404)
        except PermissionError as exc:
            self.send({"error": str(exc)}, 403)
        except (ValueError, TypeError, OverflowError):
            self.send({"error": "Invalid request or selection."}, 400)

    def read(self, path, query):
        store = self.server.store
        parts = path.split("/")
        if path in ASSETS:
            asset, content_type = ASSETS[path]
            self.send((UI / asset).read_bytes(), content_type=content_type)
        elif path == "/api/v1/state":
            corpus = check_corpus(query.get("corpus", [self.server.initial_corpus])[0])
            state = {"token": self.server.token, "sources": store.sources(corpus),
                     "blocks": BLOCKS, "consent": store.consent(), "corpus": corpus}
            if corpus == "official":
                state["last_sync"] = store.automation_status()
                state["route_matrix"] = route_matrix(state["sources"], store.clock())
                for source in state["sources"]:
                    source["route_health"] = state["route_matrix"]["routes"][source["id"]]
            self.send(state)
        elif path == "/api/v1/articles":
            block = query.get("block", ["global"])[0]
            search = query.get("q", [""])[0][:160]
            corpus = check_corpus(query.get("corpus", [self.server.initial_corpus])[0])
            filters = {name: query.get(name, [""])[0] for name in ("source", "region", "language", "topic")}
            articles = store.list_articles(block, search, corpus=corpus,
                                           group_events=query.get("group", [""])[0] == "events", **filters)
            self.send([{**{key: item[key] for key in ("id", "title", "source_id", "published",
                                                     "score", "section", "revision")},
                        **({"publication_date": item["raw_time"]} if item.get("time_precision") == "date" else {}),
                        **{key: item[key] for key in ("event_id", "language", "publication_zone") if key in item}}
                       for item in articles])
        elif len(parts) == 5 and parts[1:3] == ["api", "v1"]:
            resource, identifier = parts[3:]
            if resource == "articles":
                cutoff = store.clock()
                item = store.detail(item_id(identifier), cutoff)
                corpus = check_corpus(query.get("corpus", [self.server.initial_corpus])[0])
                if item["source_id"] not in CATALOG[corpus]:
                    raise LookupError(identifier)
                self.send({**item, "saved": store.is_saved(item["article_id"]),
                           "variants": [citation(other) for other in store.variants(item, cutoff)]})
            elif resource == "jobs":
                self.send(store.job(event_id(identifier)))
            elif resource == "receipts":
                key = ("analysis:" + event_id(identifier[9:]) if identifier.startswith("analysis:")
                       else event_id(identifier))
                self.send(store.receipt(key))
            else:
                raise LookupError(path)
        else:
            raise LookupError(path)

    def write(self, path, query):
        origin = self.headers.get("Origin")
        if (origin not in (None, "http://" + self.server.host)
                or not secrets.compare_digest(self.headers.get("X-News-Token", ""), self.server.token)):
            raise PermissionError("A local News Desk token is required.")
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 4096 or self.headers.get_content_type() != "application/json":
            raise ValueError("Expected a bounded JSON body.")
        body = json.loads(self.rfile.read(length))
        if not isinstance(body, dict):
            raise ValueError("Expected a JSON object.")
        store = self.server.store
        corpus = check_corpus(body.get("corpus", self.server.initial_corpus))
        if path in ("/api/v1/saved", "/api/v1/read", "/api/v1/analyze"):
            revision = item_id(body.get("revision_id"))
            if store.detail(revision)["source_id"] not in CATALOG[corpus]:
                raise LookupError(revision)
        if path == "/api/v1/refresh":
            if corpus == "official":
                result = run_refresh(store, body.get("sources"))
                if result.get("status") == "busy":
                    self.send({"error": "Official synchronization is already running."}, 409)
                else:
                    self.send(result)
                return
            items, statuses = collect(body.get("sources"))
            self.send(store.ingest(items, statuses) if statuses else {"sources": {}, "added": 0})
        elif path == "/api/v1/consent":
            self.send({"consent": store.consent(checked_bool(body.get("allowed")))})
        elif path == "/api/v1/delete-personal":
            store.delete_personal()
            self.send({"deleted": True})
        elif path == "/api/v1/saved":
            store.save(revision, checked_bool(body.get("saved")))
            self.send({"saved": body["saved"]})
        elif path == "/api/v1/read":
            job = store.enqueue(event_id(body.get("event_id")), revision)
            self.send(job, HTTPStatus.ACCEPTED)
        elif path == "/api/v1/analyze":
            self.send(evaluate(store, revision, store.clock()))
        elif path == "/api/v1/feedback":
            key = event_id(body.get("event_id"))
            store.feedback(key, event_id(body.get("job_id")), body.get("rating"))
            self.send({"id": key}, HTTPStatus.ACCEPTED)
        else:
            raise LookupError(path)


def serve(store, port, open_browser=False, corpus="demo"):
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        server.host = f"127.0.0.1:{server.server_port}"
        server.store = store
        server.initial_corpus = check_corpus(corpus)
        server.token = secrets.token_urlsafe(32)
        stopped = Event()
        worker = Worker(store)

        def work():
            while not stopped.is_set():
                try:
                    worker.step()
                except Exception as exc:
                    # Keep the worker available after transient local I/O errors.
                    print(f"News worker retrying after {type(exc).__name__}", flush=True)
                stopped.wait(0.4)

        thread = Thread(target=work, name="news-worker", daemon=True)
        thread.start()
        url = "http://" + server.host + "/"
        print(url, flush=True)
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stopped.set()
            thread.join(timeout=6)
