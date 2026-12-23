"""Point-in-time news ranking reports. Inputs and results stay on disk locally."""
from collections import Counter
from datetime import datetime, time, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import statistics
import subprocess
import tempfile
from zoneinfo import ZoneInfo

from ...config import PROJECT_ROOT
from .official import OFFICIAL, REGISTRY_VERSION
from .store import Store, event_key

WEEK = 7 * 86400
CONFIG = PROJECT_ROOT / "configs/research/news_desk_review.json"
INPUT_FIELDS = ("article_id", "revision_hash", "source_id", "blocks", "published",
                "first_observed", "score", "score_as_of", "rules_fingerprint")


def iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def weekly_slot(now):
    local = datetime.fromtimestamp(now, ZoneInfo("America/Los_Angeles"))
    monday = local.date() - timedelta(days=local.weekday())
    slot = datetime.combine(monday, time(7, 35), local.tzinfo)
    return slot if slot <= local else slot - timedelta(days=7)


def json_bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def digest(value):
    return hashlib.sha256(json_bytes(value)).hexdigest()


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Specify an explicit time zone.")
    return parsed.timestamp()


def read_labels(path, criteria, cutoff):
    if path is None or not path.exists():
        return {}
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("Review labels exceed the 1 MiB limit.")
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, list):
        raise ValueError("Review labels must be a JSON array.")
    labels = {}
    for row in payload:
        if (not isinstance(row, dict) or row.get("criteria_version") != criteria
                or row.get("provenance") != "independent_editorial_review"
                or type(row.get("relevant")) is not bool
                or not all(isinstance(row.get(key), str) for key in
                           ("article_id", "revision_hash", "event_id", "available_at"))):
            raise ValueError("A label lacks independent review provenance, a revision or a maturity timestamp.")
        if not re.fullmatch(r"[a-f0-9]{64}", row["event_id"]):
            raise ValueError("Event groups must be SHA-256 identifiers for public events.")
        if timestamp(row["available_at"]) > cutoff:
            continue
        key = (row["article_id"], row["revision_hash"])
        if key in labels:
            raise ValueError("Duplicate review label for the same article revision.")
        labels[key] = {field: row[field] for field in
                       ("relevant", "event_id", "available_at", "criteria_version", "provenance")}
    return labels


def rank_metrics(items, k):
    scores = Counter(item["score"] for item in items)
    return {"eligible": len(items), "top_k": [item["article_id"] for item in items[:k]],
            "scores": dict(scores), "tied_items": sum(n for n in scores.values() if n > 1),
            "zero_scores": scores[0], "queue_admitted": sum(item["score"] >= .60 for item in items)}


def candidate_metrics(periods, labels, config, cutoff):
    """Compare a frozen recency benchmark across disjoint, matured event groups."""
    if not labels:
        return {"verdict": "insufficient_evidence", "reason": "No mature independent labels."}
    k = config["top_k"]
    seen = set()
    results = []
    for when, items in periods.items():
        if when > cutoff - config["min_maturity_days"] * 86400:
            continue
        records = [item for item in items if when - WEEK <= item["first_observed"] < when]
        if not records:
            continue
        def identity(item):
            return item["article_id"], item["revision_hash"]

        # Full cohort coverage lets both lists collapse duplicate public events before taking top K.
        available = [row for row in records if identity(row) in labels
                     and timestamp(labels[identity(row)]["available_at"]) >= row["first_observed"]]
        if len(available) / len(records) < config["min_coverage"]:
            continue
        events = {labels[identity(row)]["event_id"] for row in available}
        if seen & events:
            continue
        seen.update(events)
        recency = sorted(available, key=lambda item: (-(item["published"] or 0),
                                                      -item["first_observed"], item["article_id"]))
        values = []
        for order in (available, recency):
            unique = {}
            for item in order:
                label = labels[identity(item)]
                unique.setdefault(label["event_id"], label["relevant"])
            top = list(unique.values())[:k]
            values.append(sum(top) / len(top))
        results.append({"cutoff": iso(when), "baseline_precision": values[0],
                        "recency_precision": values[1], "label_coverage": len(available) / len(records)})
    if len(results) < config["min_holdout_weeks"]:
        return {"verdict": "insufficient_evidence", "reason": "Too few fully labeled, disjoint weeks.",
                "eligible_weeks": len(results)}
    return {"verdict": "comparison_only", "candidate": config["candidate"], "weeks": results,
            "mean_paired_delta": statistics.mean(row["recency_precision"] - row["baseline_precision"]
                                                 for row in results)}


def coverage(items, attempts, since, until):
    observations = [row for row in attempts if since <= row["observed"] < until]
    observed = [row for row in items if since <= row["first_observed"] < until]
    counts = Counter(row["source_id"] for row in observed)
    lag = [round(row["first_observed"] - row["published"], 1) for row in observed if row["published"]]
    events = {}
    for row in sorted(observed, key=lambda row: row["first_observed"]):
        events.setdefault(event_key(row), row)
    event_rows = list(events.values())
    event_lags = sorted(round(row["first_observed"] - row["published"], 1)
                       for row in event_rows if row["published"] is not None)
    language_counts = Counter(row.get("language", OFFICIAL[row["source_id"]]["language"]) for row in observed)
    return {"newly_observed": len(observed), "source_counts": dict(counts),
            "distinct_events_observed": len(events),
            "additional_language_editions": len(observed) - len(events),
            "event_publishers": dict(Counter(OFFICIAL[row["source_id"]]["name"] for row in event_rows)),
            "event_publication_precision": dict(Counter(row.get("time_precision", "none") for row in event_rows)),
            "event_median_observation_lag_seconds": statistics.median(event_lags) if event_lags else None,
            "event_p95_observation_lag_seconds": event_lags[(95 * len(event_lags) - 1) // 100] if event_lags else None,
            "regions": sorted({OFFICIAL[s]["region"] for s in counts}),
            "languages": sorted(language_counts), "language_counts": dict(language_counts),
            "topics": dict(Counter(topic for row in observed for topic in row["blocks"])),
            "median_observation_lag_seconds": statistics.median(lag) if lag else None,
            "attempts": {source: dict(Counter(row["status"]["status"] for row in observations
                                              if row["source"] == source)) for source in OFFICIAL}}


def write_report(root, name, files):
    root.mkdir(parents=True, exist_ok=True)
    target = root / name
    if target.is_dir():
        return target, False
    with tempfile.TemporaryDirectory(prefix=".review-", dir=root) as temp:
        draft = Path(temp) / "report"
        draft.mkdir()
        for name, content in files.items():
            (draft / name).write_bytes(content)
        try:
            draft.rename(target)
        except OSError:
            if target.is_dir():  # Another review published while this one was computing.
                return target, False
            raise
    return target, True


def run_review(path, root, cutoff, *, labels_path=None, scheduled=False):
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    slot = weekly_slot(cutoff)
    if scheduled:
        cutoff = slot.timestamp()
        if (root / slot.strftime("%G-W%V")).is_dir():
            return {"status": "already_reviewed", "report": str(root / slot.strftime("%G-W%V"))}
    dates = {cutoff - i * WEEK for i in range(config["holdout_weeks"] + 1)}
    # Anchor scheduled historical cutoffs to 07:35 Pacific even across DST changes.
    if scheduled:
        dates = {(slot - timedelta(weeks=i)).timestamp() for i in range(config["holdout_weeks"] + 1)}
    snapshots, attempts = Store(path, read_only=True).review_inputs(sorted(dates), cutoff - 2 * WEEK)
    metrics = {iso(when): rank_metrics(rows, config["top_k"]) for when, rows in snapshots.items()}
    monthly = not scheduled or slot.day <= 7
    labels = read_labels(labels_path, config["criteria_version"], cutoff) if monthly else {}
    candidate = (candidate_metrics(snapshots, labels, config, cutoff) if monthly
                 else {"verdict": "not_due", "reason": "Candidate review runs on the first Monday."})
    latest = snapshots[cutoff]
    ranking = {"periods": metrics, "candidate": candidate,
               "top_k_overlap_with_previous": len(set(metrics[iso(cutoff)]["top_k"]) &
                   set(metrics[iso(sorted(dates)[-2])]["top_k"])),
               "citation_check": {"headline_rows": len(latest), "related_relevance": "not evaluated",
                                  "missing_link_or_attribution": sum(not row["url"] or
                                      row["source_id"] not in OFFICIAL for row in latest)}}
    coverage_report = {"latest_7_days": coverage(latest, attempts, cutoff - WEEK, cutoff),
                       "preceding_7_days": coverage(snapshots[sorted(dates)[-2]], attempts,
                                                    cutoff - 2 * WEEK, cutoff - WEEK),
                       "attempt_history_retention_days": 180}
    inputs = {iso(when): [{**{key: row[key] for key in INPUT_FIELDS},
                         **{key: row[key] for key in ("event_id", "language", "time_precision") if key in row}}
                         for row in rows]
              for when, rows in snapshots.items()}
    # Freeze only labels for revisions present in the public snapshots. No reader tables are queried.
    keys = {(row["article_id"], row["revision_hash"]) for rows in snapshots.values() for row in rows}
    frozen_labels = [{"article_id": key[0], "revision_hash": key[1], **labels[key]}
                     for key in sorted(keys & labels.keys())]
    version = subprocess.run(["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, capture_output=True,
                             text=True, timeout=5, check=True).stdout.strip()
    manifest = {"as_of": iso(cutoff), "commit": version, "registry_version": REGISTRY_VERSION,
                "rules_fingerprints": sorted({row["rules_fingerprint"] for rows in snapshots.values()
                                              for row in rows}), "criteria": config,
                "frozen_inputs_sha256": digest(inputs), "labels_sha256": digest(frozen_labels),
                "ranking_sha256": digest(ranking), "coverage_sha256": digest(coverage_report)}
    name = slot.strftime("%G-W%V") if scheduled else "manual-" + digest(manifest)[:20]
    active = metrics[iso(cutoff)]
    summary = (f"# News Desk ranking review\n\nAs of {manifest['as_of']}\n\n"
               f"{active['eligible']} eligible releases, {active['tied_items']} in tied score groups, "
               f"{active['zero_scores']} zero scores, {active['queue_admitted']} admitted to Research Queue.\n\n"
               f"Candidate review: {candidate['verdict']}. {candidate.get('reason', '')}\n")
    report, created = write_report(root, name, {"manifest.json": json_bytes(manifest),
        "coverage.json": json_bytes(coverage_report), "ranking-review.json": json_bytes(ranking),
        "inputs.json": json_bytes(inputs), "labels.json": json_bytes(frozen_labels),
        "summary.md": summary.encode("utf-8")})
    return {"status": "written" if created else "already_reviewed", "report": str(report),
            "as_of": manifest["as_of"], "verdict": candidate["verdict"]}
