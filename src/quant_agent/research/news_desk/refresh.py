"""Coordinate interactive and unattended synchronization of official releases."""
import base64
from collections import Counter
import contextlib
from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4

from .official import OFFICIAL, REGISTRY_VERSION, SOURCE_BUDGET, collect_official
from .store import START_RETENTION, Store
from .resilience import prioritize_due

SCHEDULED_SOURCES = ("fed-monetary", "ecb-press", "statcan-labour", "rba-media", "fao-news",
                     "hkma-en", "hkma-tc", "ons-published", "fed-bcreg", "bls-empsit",
                     "bls-cpi", "fed-enforcement", "bls-social")
REFRESH_INTERVAL = 55 * 60  # Leave room for normal scheduler and fetch jitter.
MAX_BACKOFF = 6 * 3600
# One round stays under the 120-second dashboard wait and the 180-second task limit.
ROUND_BUDGET = 100
SUPERVISION_MARGIN = 20  # Seconds past the round budget before a supervised child is ended.
SUPERVISED = "QUANT_NEWS_SUPERVISED"  # Marks the child that does the work inside supervise().
SUPERVISOR_TOKEN = "QUANT_NEWS_SUPERVISOR_TOKEN"


@contextmanager
def refresh_lock(path):
    # Resolve symlinks/junctions and relative aliases. SQLite WAL is unsafe via hard links.
    path = path.resolve()
    if path.stat().st_nlink > 1:
        raise ValueError("A News Desk database must have one filesystem link.")
    with path.with_name(path.name + ".refresh.lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            yield False
            return
        # Closing the file descriptor releases the OS lock, including on process exit.
        yield True


def eligible_sources(selected, current, now, *, mode, resume):
    due, skipped = [], {}
    for source_id in selected:
        status = current.get(source_id, {})
        if status.get("policy_disabled"):
            skipped[source_id] = "policy_disabled"
        elif status.get("suspended") and not resume:
            skipped[source_id] = "suspended"
        elif status.get("next_retry", 0) > now:
            skipped[source_id] = "backoff"
        elif (mode == "scheduled" or OFFICIAL[source_id].get("format")) and status.get("next_refresh", 0) > now:
            skipped[source_id] = "not_due"
        else:
            due.append(source_id)
    return due, skipped


def describe_attempt(status, previous, now):
    if status["status"] != "failed":
        prior_valid = previous.get("last_valid_observation")
        if prior_valid is not None and now - prior_valid > 3 * 3600:
            status["possible_gap"] = True
        status.update(registry_version=REGISTRY_VERSION, last_valid_status=status["status"],
                      consecutive_failures=0, suspended=False, next_refresh=now + REFRESH_INTERVAL)
        return
    for key in ("validators", "registry_version", "last_valid_status"):
        if key in previous:
            status[key] = previous[key]
    status["consecutive_failures"] = failures = previous.get("consecutive_failures", 0) + 1
    kind = status["failure_kind"]
    if kind == "blocked":
        status["suspended"] = True
        return
    delay = min(MAX_BACKOFF, 900 * 2 ** min(failures - 1, 5))
    if kind == "throttled":
        delay = max(3600, delay)
    status["next_retry"] = max(now + delay, status.get("retry_after") or 0)


def run_refresh(store, selected, *, mode="manual", resume=False, fetch=None, origin="manual",
                budget=SOURCE_BUDGET, round_budget=ROUND_BUDGET, monotonic=time.monotonic):
    allowed = SCHEDULED_SOURCES if mode == "scheduled" else OFFICIAL
    if not isinstance(selected, list) or any(not isinstance(s, str) or s not in allowed for s in selected):
        raise ValueError("Select known official sources.")
    if not selected:
        return {"added": 0, "sources": {}}
    selected = list(dict.fromkeys(selected))

    def select_due():
        current = {row["id"]: row for row in store.sources("official")}
        due, skipped = eligible_sources(selected, current, store.clock(), mode=mode, resume=resume)
        # A source the last round's budget put off goes first, so the tail of the list is never starved.
        due = (prioritize_due(due, current) if mode == "scheduled" else
               sorted(due, key=lambda source_id: not current[source_id].get("last_deferred")))
        return current, due, skipped

    start = store.begin_start(origin, mode, selected)

    def attempt():
        _, due, skipped = select_due()
        if not due:
            store.finish_start(start, "skipped", skipped=skipped)
            return {"status": "skipped", "added": 0, "sources": {}, "skipped": skipped}
        with refresh_lock(store.path) as acquired:
            if not acquired:
                store.finish_start(start, "busy", skipped=skipped)
                return {"status": "busy", "added": 0, "sources": {}}
            store.close_stale_starts(start)
            current, due, skipped = select_due()
            if not due:
                store.finish_start(start, "skipped", skipped=skipped)
                return {"status": "skipped", "added": 0, "sources": {}, "skipped": skipped}
            run = store.begin_sync(mode, due)
            began = monotonic()
            store.begin_trace(run, start, due, supervisor=os.environ.get(SUPERVISOR_TOKEN))
            result = {"run": run, "status": "ok", "added": 0, "sources": {}, "skipped": skipped, "deferred": []}
            in_flight = [None]

            def traced(source_id, stage):
                # A worker abandoned at its budget may report late; only the source waited on counts.
                if source_id == in_flight[0]:
                    store.mark(source_id, stage, monotonic() - began)

            try:
                remaining = list(due)
                while remaining:
                    source_id = remaining.pop(0)
                    if source_id in store.disabled_sources():
                        result["skipped"][source_id] = "policy_disabled"
                        continue
                    previous = current[source_id]
                    if round_budget - (monotonic() - began) < budget:
                        # Not enough of the round is left for one more whole source.
                        store.defer(run, source_id)
                        result["deferred"].append(source_id)
                        continue
                    cache = {source_id: previous} if previous.get("registry_version") == REGISTRY_VERSION else {}
                    in_flight[0] = source_id
                    traced(source_id, "request")
                    items, statuses = collect_official([source_id], fetch=fetch, clock=store.clock, state=cache,
                                                       budget=budget, progress=traced)
                    status = statuses[source_id]
                    describe_attempt(status, previous, store.clock())
                    traced(source_id, "store")
                    saved = store.ingest(items, statuses, run=run)
                    result["added"] += saved["added"]
                    result["sources"].update(saved["sources"])
                    current[source_id] = saved["sources"][source_id]
                    if mode == "scheduled" and status["status"] == "failed":
                        remaining = prioritize_due(remaining, current)
                failures = sum(status["status"] == "failed" for status in result["sources"].values())
                attempted = len(result["sources"])
                result["status"] = ("skipped" if not attempted else "failed" if failures == attempted
                                    else "partial" if failures else "ok")
            except Exception:
                store.finish_sync(run, "error")
                store.finish_start(start, "error", run=run, deferred=result["deferred"])
                raise
            finally:
                in_flight[0] = None
                store.end_trace(run)
            store.finish_sync(run, result["status"])
            store.finish_start(start, result["status"], run=run, deferred=result["deferred"])
            return result

    try:
        return attempt()
    except Exception as exc:
        # The start summary says how this start ended even when no run was opened. Only the fixed
        # wording of a policy error is kept; other exceptions contribute their class name alone.
        with contextlib.suppress(Exception):
            store.finish_start(start, "error",
                               problem=str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
        raise


def recover(store, problem, supervisor, *, timed_out):
    """Close only this supervisor's unfinished run after its child exits.

    A measured deadline is a source failure. An unexpected process exit has no publisher
    outcome for the remaining sources, so retry those sources on their next eligible round.
    """
    with refresh_lock(store.path) as acquired:
        if not acquired:
            return None
        trace = store.read_trace()
        if trace.get("supervisor") != supervisor or not trace.get("run"):
            return None
        row, attempts = store.run_attempts(trace["run"])
        if not row or row["finished"] is not None:
            return None
        done = {attempt["source"] for attempt in attempts}
        remaining = [source_id for source_id in row["selected"] if source_id not in done]
        sources = {attempt["source"]: attempt for attempt in attempts if attempt["status"] != "deferred"}
        deferred = [attempt["source"] for attempt in attempts if attempt["status"] == "deferred"]
        if timed_out and remaining:
            stuck = trace.get("source") if trace.get("source") in remaining else remaining[0]
            current = {item["id"]: item for item in store.sources("official")}
            now = store.clock()
            status = {"last_attempt": now, "accepted": 0, "rejected": 0, "status": "failed",
                      "error": "Source budget exceeded.", "failure_kind": "deadline",
                      "stage": trace.get("stage", "request"), "detail": "stuck"}
            describe_attempt(status, current[stuck], now)
            sources.update(store.ingest([], {stuck: status}, run=row["id"])["sources"])
            remaining.remove(stuck)
        for source_id in remaining:
            store.defer(row["id"], source_id)
        deferred.extend(remaining)
        if timed_out:
            failed = sum(status["status"] == "failed" for status in sources.values())
            outcome = "failed" if sources and failed == len(sources) else "partial" if failed else "ok"
        else:
            outcome = "interrupted"
        store.finish_sync(row["id"], outcome)
        store.finish_start(trace.get("start"), "stuck" if timed_out else "interrupted",
                           run=row["id"], deferred=deferred, problem=problem)
        store.end_trace(row["id"])
        result = {"status": outcome, "run": row["id"], "added": sum(attempt["added"] for attempt in attempts),
                  "sources": {key: {field: value for field, value in status.items() if field != "added"}
                              for key, status in sources.items()},
                  "skipped": {}, "deferred": deferred}
        if not timed_out:
            result["interruption"] = {"source": trace.get("source"), "stage": trace.get("stage")}
        return result


def refresh_command(path, arguments, origin):
    return [sys.executable, "-B", "-X", "utf8", "-m", "quant_agent.research.news_desk", "--db", str(path),
            "--origin", origin, *arguments]


def end_process_tree(child):
    """End the child and, on Windows, the interpreter its virtual-environment launcher started."""
    if os.name == "nt" and child.poll() is None:
        subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"], capture_output=True, timeout=20)
    if child.poll() is None:
        child.kill()
    child.wait(timeout=20)


def supervise(database, argv, *, limit=ROUND_BUDGET + SUPERVISION_MARGIN):
    """Run one refresh in a child so a blocked call cannot outlive the round budget.

    Returns (result, exit code, diagnostics). End a child at its deadline and reconcile its
    unfinished run on timeout or unexpected exit. Recovery never touches another writer's trace.
    """
    supervisor = uuid4().hex
    environment = {**os.environ, SUPERVISED: "1", SUPERVISOR_TOKEN: supervisor}
    root = str(Path(__file__).resolve().parents[3])
    environment["PYTHONPATH"] = root + (os.pathsep + environment["PYTHONPATH"]
                                        if environment.get("PYTHONPATH") else "")
    child = subprocess.Popen([os.fsdecode(argument) for argument in argv], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment)
    try:
        out, err = child.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        end_process_tree(child)
        out, err = child.communicate(timeout=20)
        problem = f"Ended after {limit:g} s, past the {ROUND_BUDGET} s round budget."
        result = recover(Store(database), problem, supervisor, timed_out=True) if Path(database).is_file() else None
        if result is None:
            result = {"status": "stuck", "run": None, "added": 0, "sources": {}, "skipped": {}, "deferred": []}
        result["supervisor"] = {"ended": True, "problem": problem, "limit": limit}
        return result, 2, err
    try:
        result = json.loads(out.decode("utf-8")) if out.strip() else None
    except ValueError:
        result = None
    if isinstance(result, dict):
        return result, child.returncode, err
    if Path(database).is_file():
        problem = f"Child exited without a refresh result (exit code {child.returncode})."
        recovered = recover(Store(database), problem, supervisor, timed_out=False)
        if recovered is not None:
            recovered["supervisor"] = {"ended": False, "problem": problem, "child_exit_code": child.returncode}
            return recovered, child.returncode or 2, err
    # A failure before opening our own run preserves the original diagnostics and exit code.
    return None, child.returncode or 2, err


def iso(moment):
    return datetime.fromtimestamp(moment, timezone.utc).isoformat()


SLOT_MINUTE = 10  # The scheduled task starts Refresh at minute 10 of every hour.
SLOT_TOLERANCE = 120  # Seconds after a slot in which a start still belongs to that slot.
TARGETS = {"window_days": 7, "min_observations": 30, "min_success_rate": 0.95,
           "max_unexplained_gap_hours": 2}
HOUR = 3600


def _query_events(script):
    """Run one read-only PowerShell query; None when the Windows event logs cannot be read."""
    if os.name != "nt":
        return None
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                                 base64.b64encode(script.encode("utf-16-le")).decode("ascii")],
                                capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def machine_history(since, query=None):
    """Sleep, wake and network transitions since a time, from the Windows event logs.

    Returns (power, network) as lists of (instant, state) sorted by instant, or (None, None)
    when the logs cannot be read. A sleep runs from the instant the kernel entered it
    (Kernel-Power 42) to the instant the system reported resuming (Power-Troubleshooter 1).
    The resume message's own sleep time is not used: after a sleep that later hibernated it
    names the hibernate transition, not the sleep. Event text is never read.
    """
    script = (
        "$since = [DateTimeOffset]::FromUnixTimeMilliseconds(%d).LocalDateTime\n"
        "$logs = @(@{ LogName = 'System'; ProviderName = 'Microsoft-Windows-Power-Troubleshooter'; Id = 1 },\n"
        "           @{ LogName = 'System'; ProviderName = 'Microsoft-Windows-Kernel-Power'; Id = 42 },\n"
        "           @{ LogName = 'Microsoft-Windows-NetworkProfile/Operational'; Id = 10000, 10001 })\n"
        "foreach ($log in $logs) {\n"
        "  $log.StartTime = $since\n"
        "  Get-WinEvent -FilterHashtable $log -ErrorAction SilentlyContinue | Sort-Object TimeCreated | ForEach-Object {\n"
        "    '{0}|{1}|{2}' -f $_.TimeCreated.ToUniversalTime().ToString('o'), $_.ProviderName, $_.Id\n"
        "  }\n"
        "}\n" % int(since * 1000))
    out = (_query_events if query is None else query)(script)
    if out is None:
        return None, None
    power, network = [], []

    def instant(text):
        parts = [part for part in re.findall(r"\d+", text)]
        micros = int(parts[6][:6].ljust(6, "0")) if len(parts) > 6 else 0
        return datetime(*map(int, parts[:6]), micros, tzinfo=timezone.utc).timestamp()

    for line in out.decode("utf-8", errors="replace").splitlines():
        parts = line.split("|", 2)
        if len(parts) != 3 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z", parts[0]):
            continue
        provider, event = parts[1], parts[2]
        if provider == "Microsoft-Windows-Power-Troubleshooter" and event == "1":
            power.append((instant(parts[0]), "awake"))
        elif provider == "Microsoft-Windows-Kernel-Power" and event == "42":
            power.append((instant(parts[0]), "asleep"))
        elif event in ("10000", "10001"):
            network.append((instant(parts[0]), "online" if event == "10000" else "offline"))
    # A sleep transition that no resume follows did not happen: the machine stayed awake.
    resumed = [when for when, state in power if state == "awake"]
    power = [(when, state) for when, state in power if state == "awake" or any(later > when for later in resumed)]
    return sorted(power), sorted(network)


def _before_first(transitions, unknown="unknown"):
    """The state before the first recorded transition: a sleep proves the machine was awake before it."""
    if transitions and transitions[0][1] == "asleep":
        return "awake"
    return unknown


def _state_at(transitions, at, before):
    """The state at one instant; `before(transitions)` gives the state ahead of the first transition."""
    state = before(transitions)
    for when, value in transitions:
        if when > at:
            break
        state = value
    return state


def _awake_seconds(power, start, end):
    """Seconds awake inside [start, end); None when the power state is unknown anywhere in it."""
    state, at, total, unknown = _before_first(power), start, 0.0, False
    for when, value in power:
        if when >= end:
            break
        if when > at:
            if state == "awake":
                total += when - at
            unknown |= state == "unknown"
            at = when
        state = value
    if at < end:
        if state == "awake":
            total += end - at
        unknown |= state == "unknown"
    return None if unknown else total


def _collectable_seconds(power, network, start, end):
    """Time when both the awake and online states are known."""
    boundaries = sorted({start, end, *(when for transitions in (power, network)
                                       for when, _ in transitions if start < when < end)})
    total = 0.0
    for before, after in zip(boundaries, boundaries[1:]):
        awake = _state_at(power, before, _before_first)
        online = _state_at(network, before, lambda transitions: "unknown")
        if awake == "asleep" or online == "offline":
            continue
        if awake != "awake" or online != "online":
            return None
        total += after - before
    return total


def coverage(store, since, until, *, power=None, network=None, query=None):
    """Planned-start coverage, completion after start, per-source success and unexplained gaps.

    A planned slot is collectable when the machine was awake and online. Those states come from
    `power` and `network`, or from the Windows event logs when they are not given. Times without
    machine evidence are reported as unknown instead of being counted on either side.
    """
    if (power is None) != (network is None):
        raise ValueError("Give both power and network transitions, or neither.")
    given = power is not None
    if not given:
        power, network = machine_history(since, query)
    evidence = "given" if given else "unavailable" if power is None else "windows_event_log"
    if power is None:
        power, network = [], []

    unknown = lambda transitions: "unknown"

    history = [row for row in store.starts() if row["started"] < until]
    starts = [row for row in history if row["started"] >= since]
    task_starts = [row for row in history if row["origin"] == "task" and row["mode"] == "scheduled"]
    # Retained task history before the rolling window establishes when slot evidence began.
    first_start = task_starts[0]["started"] if task_starts else None
    slots = {"total": 0, "collectable": 0, "asleep": 0, "offline": 0, "unknown": 0, "without_evidence": 0,
             "started": 0, "missed": []}
    slot = datetime.fromtimestamp(since, timezone.utc).replace(minute=0, second=0, microsecond=0)
    slot = slot.timestamp() + SLOT_MINUTE * 60
    slot += HOUR if slot < since else 0
    while slot < until:
        slots["total"] += 1
        if first_start is None or slot + SLOT_TOLERANCE <= first_start:
            slots["without_evidence"] += 1  # No start summaries exist yet for this slot.
        elif _state_at(power, slot, _before_first) == "asleep":
            slots["asleep"] += 1
        elif (_state_at(power, slot, _before_first) != "awake"
               or _state_at(network, slot, unknown) == "unknown"):
            slots["unknown"] += 1
        elif _state_at(network, slot, unknown) == "offline":
            slots["offline"] += 1
        else:
            slots["collectable"] += 1
            if any(slot <= row["started"] < slot + SLOT_TOLERANCE for row in task_starts):
                slots["started"] += 1
            else:
                slots["missed"].append(iso(slot))
        slot += HOUR
    outcomes = Counter(row["outcome"] for row in starts)
    finished = sum(outcomes[name] for name in ("ok", "partial", "failed", "skipped", "busy"))
    attempt_rows = store.attempts(since, until)
    runs = store.runs(since, until)
    limit = TARGETS["max_unexplained_gap_hours"] * HOUR
    sources = {}
    for current in store.sources("official"):
        scheduled = current["id"] in SCHEDULED_SOURCES
        paused = bool(current.get("suspended") or current.get("policy_disabled"))
        own = [row for row in attempt_rows if row["source"] == current["id"]]
        valid = sorted(row["observed"] for row in own if row["status"] in ("ok", "empty"))
        failed = [row for row in own if row["status"] == "failed"]
        # A run that lost its process leaves no attempt row for the source it was working on.
        lost = [run["started"] for run in runs
                if run["outcome"] == "interrupted" and current["id"] in run["selected"]]
        gaps, long_gaps, unexplained, judged = [], [], [], True
        periods = [(before, after, False) for before, after in zip(valid, valid[1:])]
        last_valid = valid[-1] if valid else current.get("last_valid_observation")
        if last_valid is not None and last_valid < until and until - max(since, last_valid) > limit:
            periods.append((max(since, last_valid), until, True))
        for before, after, ongoing in periods:
            gaps.append(after - before)
            if after - before <= limit:
                continue
            awake = _awake_seconds(power, before, after)
            collectable = _collectable_seconds(power, network, before, after)
            inside = lambda rows: any(before < row["observed"] < after for row in rows)
            if awake is not None and awake <= limit:
                cause = "asleep"
            elif awake is None or collectable is None:
                cause, judged = "unknown", False
            elif collectable <= limit:
                cause = "offline"
            elif any(before < started < after for started in lost):
                cause = "interrupted_run"
            elif (ongoing and paused) or inside([row for row in failed if row.get("suspended")]):
                cause = "suspended"
            elif inside(failed):
                cause = "failed_attempt"
            else:
                cause = "unexplained"
                unexplained.append([iso(before), iso(after)])
            long_gaps.append({"from": iso(before), "to": iso(after), "hours": round((after - before) / HOUR, 2),
                              "awake_hours": None if awake is None else round(awake / HOUR, 2),
                              "collectable_hours": None if collectable is None else round(collectable / HOUR, 2),
                              "cause": cause, **({"ongoing": True} if ongoing else {})})
        below = []
        if valid or failed:
            if len(valid) / (len(valid) + len(failed)) < TARGETS["min_success_rate"]:
                below.append("success_rate")
        if unexplained:
            below.append("unexplained_gap")
        insufficient = []
        if len(valid) < TARGETS["min_observations"]:
            insufficient.append("observations")
        if not judged or evidence == "unavailable":
            insufficient.append("machine_evidence")
        sources[current["id"]] = {
            "scheduled": scheduled, "paused": paused, "pause_reason": current.get("error") if paused else None,
            "observations": len(valid), "failed": len(failed),
            "deferred": sum(row["status"] == "deferred" for row in own),
            "unchanged": sum(bool(row.get("unchanged")) for row in own),
            "valid_empty": sum(row["status"] == "empty" and not row.get("rejected") for row in own),
            "all_rejected": sum(row["status"] == "empty" and row.get("rejected", 0) > 0 for row in own),
            "success_rate": (round(len(valid) / (len(valid) + len(failed)), 4) if valid or failed else None),
            # Stage and reason per failure; a row from before stages were recorded says so.
            "failure_sites": dict(Counter(
                f"{row.get('stage', 'unrecorded')}/{row.get('detail') or row.get('failure_kind', 'error')}"
                + (f":{row['http_status']}" if row.get("http_status") else "") for row in failed)),
            "last_check": iso(current["last_valid_observation"]) if current.get("last_valid_observation") else None,
            "latest_publication": (iso(current["latest_publication"])
                                   if current.get("latest_publication") else None),
            "next_retry": iso(current["next_retry"]) if current.get("next_retry", 0) > until else None,
            "possible_gap": bool(current.get("possible_gap")),
            "longest_gap_hours": round(max(gaps, default=0) / HOUR, 2), "gaps": long_gaps,
            "unexplained_gaps": unexplained, "below": below, "insufficient": insufficient}
    verdict = {"meets": [], "below": {}, "paused": [], "insufficient": {}, "trials": []}
    for source_id, row in sources.items():
        if not row["scheduled"]:
            verdict["trials"].append(source_id)
        elif row["paused"]:
            verdict["paused"].append(source_id)
        elif row["below"] or row["insufficient"]:
            for group in ("below", "insufficient"):
                if row[group]:
                    verdict[group][source_id] = row[group]
        else:
            verdict["meets"].append(source_id)
    verdict["below"]["overall"] = (["slot_coverage"] if slots["missed"] else []) + (
        ["completion"] if starts and finished < len(starts) else [])
    short = (first_start is None or first_start > since or
             until - since < TARGETS["window_days"] * 86400)
    verdict["insufficient"]["overall"] = (["window"] if short else []) + (
        ["machine_state"] if evidence == "unavailable" or slots["unknown"] else [])
    return {"window": {"start": iso(since), "end": iso(until), "days": round((until - since) / 86400, 2)},
            "machine_evidence": evidence,
            "start_evidence": iso(first_start) if first_start is not None else None,
            "slots": slots,
            "starts": {"total": len(starts), "outcomes": dict(outcomes),
                       "completion_rate": finished / len(starts) if starts else None,
                       "silent_interruptions": outcomes["interrupted"]},
            "sources": sources, "targets": TARGETS, "verdict": verdict}
