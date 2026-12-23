"""Freeze and audit public factual evidence without accessing reader or ranking data."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import math
import time

from .official import OFFICIAL
from .store import Store

SAMPLE_SCHEMA = "news-fact-sample-v1"
QUOTAS = {"fed-monetary": 12, "ecb-press": 2, "statcan-labour": 16, "rba-media": 1, "fao-news": 19}
MAX_BYTES = 4 * 1024 * 1024


def stamp(value):
    if not isinstance(value, str):
        raise ValueError("A zoned ISO timestamp is required.")
    try:
        date = datetime.fromisoformat(value)
        if date.utcoffset() is None:
            raise ValueError("A zoned ISO timestamp is required.")
        return date.timestamp()
    except (OverflowError, OSError) as exc:
        raise ValueError("Invalid timestamp.") from exc


def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def encoded(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def read_json(path):
    path = Path(path)
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("Factual artifact exceeds the 4 MiB limit.")

    def pairs(entries):
        result = {}
        for key, value in entries:
            if key in result:
                raise ValueError("Duplicate JSON field.")
            result[key] = value
        return result

    def reject_constant(_):
        raise ValueError("Non-finite JSON value.")

    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=pairs,
                      parse_constant=reject_constant)


def write_once(path, value):
    """Atomic, content-checked output; never replace a different frozen artifact."""
    path = Path(path)
    data = encoded(value)
    if len(data) > MAX_BYTES:
        raise ValueError("Factual artifact exceeds the 4 MiB limit.")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        draft = Path(temp) / "artifact"
        draft.write_bytes(data)
        try:
            # Atomic no-overwrite publication on both Windows and POSIX.
            if os.name == "nt":
                draft.rename(path)
            else:
                os.link(draft, path)
        except FileExistsError:
            if path.stat().st_size != len(data) or path.read_bytes() != data:
                raise ValueError("Frozen artifact already exists with different content.")
    return path


def freeze(db, cutoff):
    if not Path(db).is_file():
        raise ValueError("Official database not found.")
    rows = Store(db, read_only=True).factual_sample(cutoff, QUOTAS)
    counts = Counter(row["source_id"] for row in rows)
    return {"schema": SAMPLE_SCHEMA, "as_of": iso(cutoff),
            "selection": "visible official revisions, first ingestion row order, fixed per-source quotas",
            "quotas": QUOTAS, "counts": {key: counts[key] for key in QUOTAS},
            "revisions": rows}


def sample_index(sample):
    from .fact_evidence import citation, hash_id
    if (not isinstance(sample, dict) or set(sample) !=
            {"schema", "as_of", "selection", "quotas", "counts", "revisions"}
            or sample["schema"] != SAMPLE_SCHEMA or sample["quotas"] != QUOTAS
            or not isinstance(sample["revisions"], list)):
        raise ValueError("Invalid frozen sample.")
    cutoff = stamp(sample["as_of"])
    result = {}
    articles = set()
    counts = Counter()
    for row in sample["revisions"]:
        if not isinstance(row, dict) or set(row) != {"article_id", "revision_hash", "revision", "source_id",
                "url", "first_observed", "published", "raw_time", "time_precision", "content_hash", "attribution"}:
            raise ValueError("Invalid frozen revision metadata.")
        source = row["source_id"]
        if source not in QUOTAS or source not in OFFICIAL or not isinstance(row["article_id"], str) or not row["article_id"].startswith(source + ":"):
            raise ValueError("Non-official sample revision.")
        hash_id(row["article_id"].split(":", 1)[1])
        hash_id(row["revision_hash"])
        hash_id(row["content_hash"])
        citation(row["url"])
        from .official import release_url, parse_publication
        # Check against the exact enrolled publisher/URL policy, not just the domain.
        if release_url(row["url"], OFFICIAL[source]) != row["url"]:
            raise ValueError("Sample citation is outside its issuer registry.")
        if (type(row["revision"]) is not int or row["revision"] < 1
                or type(row["first_observed"]) not in (int, float)
                or not math.isfinite(row["first_observed"]) or row["first_observed"] >= cutoff
                or (row["published"] is not None and (type(row["published"]) not in (int, float)
                    or not math.isfinite(row["published"]) or row["published"] > cutoff))
                or row["time_precision"] not in ("full", "date", "none")
                or (row["time_precision"] != "full" and row["published"] is not None)
                or (row["time_precision"] == "full" and row["published"] is None)
                or row["article_id"] in articles):
            raise ValueError("Invalid or duplicate public revision.")
        if row["article_id"] != source + ":" + hashlib.sha256(row["url"].encode()).hexdigest():
            raise ValueError("Sample article identity does not match its citation.")
        identity = [row[key] for key in ("content_hash", "published", "raw_time", "url")]
        if row["revision_hash"] != hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest():
            raise ValueError("Sample revision digest mismatch.")
        publication = parse_publication(row["raw_time"] or "")
        if (publication.precision != row["time_precision"] or
                (publication.published.timestamp() if publication.published else None) != row["published"] or
                (row["time_precision"] == "date" and row["raw_time"] > iso(cutoff)[:10])):
            raise ValueError("Sample publication date/precision mismatch.")
        key = row["article_id"], row["revision_hash"]
        result[key] = row
        articles.add(row["article_id"])
        counts[source] += 1
    if sample["counts"] != {source: counts[source] for source in QUOTAS} or any(
            counts[source] > QUOTAS[source] for source in QUOTAS):
        raise ValueError("Sample count mismatch.")
    return result

def audit(sample, ledger, cutoff):
    from .fact_evidence import classify, validate_ledger, DIMENSIONS
    revisions = sample_index(sample)
    if cutoff < stamp(sample["as_of"]):
        raise ValueError("Cutoff predates the frozen cohort; freeze a historical cohort instead.")
    histories = validate_ledger(ledger, sample)
    rows = []
    covered = set()
    counts = Counter()
    sources = {source: Counter() for source in QUOTAS}
    unique = set()
    for key in sorted(histories):
        visible = [version for version in histories[key] if stamp(version["imported_at"]) <= cutoff]
        if not visible:
            continue
        version = visible[-1]
        revision = revisions[(version["article_id"], version["revision_hash"])]
        result = classify(version, cutoff)
        # Never expose observations which have not matured by the cutoff. The
        # prior immutable version remains replayable after a later correction.
        row = {name: version[name] for name in (
            "claim_id", "article_id", "revision_hash", *DIMENSIONS, "value", "version",
            "supersedes", "version_hash", "assessed_at", "imported_at")}
        row.update(source_id=revision["source_id"], citation=revision["url"], **result)
        rows.append(row)
        counts[result["outcome"]] += 1
        sources[revision["source_id"]][result["outcome"]] += 1
        covered.add((revision["article_id"], revision["revision_hash"]))
        unique.add(tuple(version[k] for k in DIMENSIONS) + (version["value"],))
    outcomes = ("independently_verified", "primary_only", "same_origin_confirmation", "contradicted", "unresolved")
    return {"schema": "news-fact-audit-v1", "criteria": ledger["criteria"],
            "as_of": iso(cutoff), "sample_sha256": digest(sample),
            "sampled_revisions": len(revisions), "covered_revisions": len(covered),
            "uncovered_revisions": len(revisions) - len(covered),
            "claim_count": len(rows), "unique_event_assertions": len(unique),
            "independently_verified_events": len({r["event_id"] for r in rows if r["outcome"] == "independently_verified"}),
            "by_modality": dict(Counter(r["modality"] for r in rows)),
            "outcomes": {outcome: counts[outcome] for outcome in outcomes},
            "by_source": {source: {"sampled_revisions": sample["counts"][source],
                                    "covered_revisions": sum(revisions[k]["source_id"] == source for k in covered),
                                    "claims": sum(counter.values()),
                                    "outcomes": {o: counter[o] for o in outcomes}}
                          for source, counter in sources.items()},
            "claims": rows,
            "limitations": ["Manual structured observations; audit checks provenance, exact comparability and maturity, not webpage content.",
                            "Independence requires a specifically reviewed separate underlying record; it is not a domain count.",
                            "Primary-only/same-origin are not independent ground truth. No editorial relevance or ranking conclusions."]}


def fact_command(args, path):
    from .fact_evidence import import_claims
    now = time.time()
    if args.action == "fact-sample":
        cutoff = stamp(args.as_of) if args.as_of else now
        if cutoff > now:
            raise ValueError("Factual cutoff cannot be in the future.")
        sample = freeze(path, cutoff)
        sample_index(sample)
        write_once(args.output, sample)
        return {"status": "written", "sample": str(args.output), "sha256": digest(sample),
                "as_of": sample["as_of"], "counts": sample["counts"]}
    sample = read_json(args.sample)
    sample_index(sample)
    if args.action == "fact-import":
        # Verify actual database snapshot, not only caller-provided IDs/URLs.
        if sample != freeze(path, stamp(sample["as_of"])):
            raise ValueError("Frozen sample does not match the official revision database.")
        previous = read_json(args.previous) if args.previous else None
        payload = read_json(args.input)
        ledger = import_claims(sample, payload, time.time(), previous)
        write_once(args.output, ledger)
        return {"status": "written", "ledger": str(args.output), "sha256": digest(ledger),
                "versions": len(ledger["versions"])}
    cutoff = stamp(args.as_of)
    if cutoff > now:
        raise ValueError("Factual cutoff cannot be in the future.")
    report = audit(sample, read_json(args.ledger), cutoff)
    write_once(args.output, report)
    return {key: report[key] for key in ("as_of", "sampled_revisions", "covered_revisions",
                "claim_count", "unique_event_assertions", "independently_verified_events", "by_modality", "outcomes")} | {
                    "status": "written", "report": str(args.output), "sha256": digest(report)}
