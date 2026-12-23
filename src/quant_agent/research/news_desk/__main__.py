"""Run the standalone Quant Agent News Desk."""
import argparse
import json
import os
from pathlib import Path
import sys
import time

from ...config import PROJECT_ROOT
from .fixtures import collect
from .official import OFFICIAL
from .ranking_review import run_review, timestamp
from .refresh import SCHEDULED_SOURCES, SUPERVISED, coverage, refresh_command, run_refresh, supervise
from .server import serve
from .store import Store

DEFAULT_DEMO = PROJECT_ROOT / "data/news-desk/desk.sqlite3"
DEFAULT_OFFICIAL = PROJECT_ROOT / "data/news-desk/official-pilot.sqlite3"
ORIGINS = ("task", "dashboard", "manual")


def supervised(path, arguments, origin):
    """Run one CLI refresh in a child and pass its result through; see refresh.supervise."""
    result, code, diagnostics = supervise(path, refresh_command(path, arguments, origin))
    if result is None:
        sys.stderr.buffer.write(diagnostics)
        return code
    print(json.dumps(result))
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path)
    parser.add_argument("--origin", choices=ORIGINS,
                        help="Where this refresh was started from. refresh-due defaults to task.")
    actions = parser.add_subparsers(dest="action", required=True)
    launch = actions.add_parser("serve")
    launch.add_argument("--port", type=int, default=8771)
    launch.add_argument("--open", action="store_true", help="Open the loopback page in your browser.")
    launch.add_argument("--corpus", choices=("demo", "official"), default="demo")
    refresh = actions.add_parser("refresh")
    refresh.add_argument("--sources", nargs="*", default=[])
    sync = actions.add_parser("sync-official")
    sync.add_argument("--sources", nargs="*", default=[])
    sync.add_argument("--resume-suspended", action="store_true")
    actions.add_parser("refresh-due")
    actions.add_parser("health")
    monitor = actions.add_parser("coverage", help="Planned-start coverage, completion and source success.")
    monitor.add_argument("--days", type=int, default=7)
    monitor.add_argument("--as-of")
    review = actions.add_parser("ranking-review")
    review.add_argument("--scheduled", action="store_true")
    review.add_argument("--as-of")
    review.add_argument("--labels", type=Path)
    review.add_argument("--output", type=Path)
    sample = actions.add_parser("fact-sample", help="Freeze a non-ranked public revision cohort.")
    sample.add_argument("--as-of")
    sample.add_argument("--output", required=True, type=Path)
    fact_import = actions.add_parser("fact-import", help="Import versioned factual observations.")
    fact_import.add_argument("--sample", required=True, type=Path)
    fact_import.add_argument("--input", required=True, type=Path)
    fact_import.add_argument("--previous", type=Path)
    fact_import.add_argument("--output", required=True, type=Path)
    fact_audit = actions.add_parser("fact-audit", help="Replay factual observations at an explicit cutoff.")
    fact_audit.add_argument("--sample", required=True, type=Path)
    fact_audit.add_argument("--ledger", required=True, type=Path)
    fact_audit.add_argument("--as-of", required=True)
    fact_audit.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    origin = args.origin or ("task" if args.action == "refresh-due" else "manual")
    child = os.environ.get(SUPERVISED) == "1"
    if args.action == "serve":
        path = args.db or (DEFAULT_OFFICIAL if args.corpus == "official" else DEFAULT_DEMO)
        serve(Store(path), args.port, args.open, args.corpus)
        return 0
    if args.action == "refresh":
        try:
            items, statuses = collect(args.sources)
        except ValueError as exc:
            parser.error(str(exc))
        result = (Store(args.db or DEFAULT_DEMO).ingest(items, statuses)
                  if statuses else {"added": 0, "sources": {}})
        print(json.dumps(result))
        return 2 if any(row["status"] == "failed" for row in statuses.values()) else 0

    path = args.db or DEFAULT_OFFICIAL
    try:
        if args.action.startswith("fact-"):
            from .fact_review import fact_command
            try:
                result = fact_command(args, path)
            except (OSError, KeyError, TypeError) as exc:
                raise ValueError("Invalid or inaccessible factual artifact.") from exc
        elif args.action == "health":
            if path.is_file():
                store = Store(path, read_only=True)
                starts = store.starts()
                result = {"sources": store.sources("official"), "last_run": store.automation_status(),
                          "last_start": starts[-1] if starts else None}
            else:
                result = {"status": "database_missing", "sources": [], "last_run": None, "last_start": None}
        elif args.action == "ranking-review":
            if args.scheduled and args.as_of:
                parser.error("--scheduled uses the latest due weekly cutoff.")
            if not path.is_file():
                parser.error("The official database does not exist.")
            cutoff = timestamp(args.as_of) if args.as_of else time.time()
            output = args.output or path.resolve().parent / "reports"
            result = run_review(path, output, cutoff, labels_path=args.labels, scheduled=args.scheduled)
        elif args.action == "coverage":
            if not path.is_file():
                parser.error("The official database does not exist.")
            if not 1 <= args.days <= 180:
                parser.error("Choose 1 to 180 days.")
            until = timestamp(args.as_of) if args.as_of else time.time()
            result = coverage(Store(path, read_only=True), until - args.days * 86400, until)
        elif args.action == "refresh-due":
            if child:
                result = run_refresh(Store(path), list(SCHEDULED_SOURCES), mode="scheduled", origin=origin)
            else:
                # A blocked source must not outlive the round, so the work runs in a supervised child.
                return supervised(path, ["refresh-due"], origin)
        elif not args.sources:
            result = {"added": 0, "sources": {}}
        else:
            if any(source not in OFFICIAL for source in args.sources):
                parser.error("Select known official sources.")
            if child:
                result = run_refresh(Store(path), args.sources, resume=args.resume_suspended, origin=origin)
            else:
                return supervised(path, ["sync-official", "--sources", *args.sources]
                                  + (["--resume-suspended"] if args.resume_suspended else []), origin)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result))
    if result.get("status") in ("failed", "partial"):
        return 2
    return 3 if result.get("status") == "busy" and args.action == "sync-official" else 0


if __name__ == "__main__":
    raise SystemExit(main())
