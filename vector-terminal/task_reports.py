"""Read-only loader for the dashboard's local task evidence."""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

TASK_ID = "news-desk-verification"
REQUIRED_CHECKS = frozenset(("publisher-filter", "publisher-link-reload",
                             "failed-refresh-retention", "stale-marking"))
LIMIT = 25
MAX_BYTES = 16384
MAX_HISTORY_ENTRIES = 1024
OUTCOMES = ("passed", "blocked", "failed")
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z\Z")


def _record(value, keys):
    if type(value) is not dict or set(value) != set(keys):
        raise ValueError("Invalid fields")


def _slug(value):
    if not isinstance(value, str) or not SLUG.fullmatch(value):
        raise ValueError("Invalid identifier")


def _text(value, max_chars):
    if not isinstance(value, str) or not value.strip() or len(value) > max_chars:
        raise ValueError("Invalid text")
    if any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ValueError("Invalid text character")


def _timestamp(value):
    if not isinstance(value, str) or not UTC.fullmatch(value):
        raise ValueError("Expected UTC timestamp")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def validate(value, now):
    _record(value, ("schema_version", "task_id", "run_id", "finished_at", "outcome", "summary", "checks"))
    if type(value["schema_version"]) is not int or value["schema_version"] != 1 or value["task_id"] != TASK_ID:
        raise ValueError("Unsupported report")
    _slug(value["run_id"])
    finished = _timestamp(value["finished_at"])
    if finished > now + timedelta(minutes=5):
        raise ValueError("Future report")
    _text(value["summary"], 400)
    checks = value["checks"]
    if type(checks) is not list or len(checks) != len(REQUIRED_CHECKS):
        raise ValueError("Invalid check count")
    ids = set()
    statuses = []
    for check in checks:
        _record(check, ("id", "outcome", "detail"))
        _slug(check["id"])
        if check["id"] in ids or check["outcome"] not in OUTCOMES:
            raise ValueError("Invalid or duplicate check")
        ids.add(check["id"])
        statuses.append(check["outcome"])
        _text(check["detail"], 500)
    if ids != REQUIRED_CHECKS:
        raise ValueError("Incomplete News Desk verification")
    if value["outcome"] != max(statuses, key=OUTCOMES.index):
        raise ValueError("Run outcome disagrees with its checks")
    return finished


def _json_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate JSON field")
    return result


def _check_local(path):
    if path.is_symlink() or path.resolve() != path.absolute():
        raise ValueError("Redirected report path")


def _load(path, now):
    _check_local(path)
    if not path.is_file():
        raise ValueError("Report is not a regular file")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Report too large")
    value = json.loads(data.decode("utf-8"), object_pairs_hook=_json_object)
    return validate(value, now), value


def load_task_runs(root, now=None):
    """Expose validated evidence only; no file names or exception details escape."""
    root = Path(root).absolute()
    now = now if now is not None else datetime.now(timezone.utc)

    def response(state, runs=()):
        return {"schema_version": 1, "state": state, "runs": list(runs)}

    try:
        _check_local(root)
        current = root / (TASK_ID + ".json")
        _check_local(current)
        history = root / "history" / TASK_ID
        _check_local(history)
        rows = {}
        if current.exists():
            stamp, row = _load(current, now)
            rows[row["run_id"]] = (stamp, row)
        if history.exists():
            files = []
            for i, path in enumerate(history.iterdir()):
                if i >= MAX_HISTORY_ENTRIES:
                    raise ValueError("History capacity exceeded")
                if path.suffix == ".json" and SLUG.fullmatch(path.stem):
                    _check_local(path)
                    files.append((path.stat().st_mtime_ns, path.name, path))
            for _, _, path in sorted(files, reverse=True)[:LIMIT * 2]:
                stamp, row = _load(path, now)
                previous = rows.get(row["run_id"])
                if path.stem != row["run_id"] or (previous and previous != (stamp, row)):
                    raise ValueError("Conflicting report")
                rows[row["run_id"]] = (stamp, row)
    except (OSError, ValueError, TypeError, OverflowError, RuntimeError):
        return response("invalid")

    ordered = sorted(rows.values(), key=lambda pair: (pair[0], pair[1]["run_id"]), reverse=True)
    return response("ready", (row for _, row in ordered[:LIMIT])) if ordered else response("missing")
