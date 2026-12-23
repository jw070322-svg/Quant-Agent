"""Validate the version 1 source catalog and optional release observations, offline."""

import argparse
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


class ContractError(ValueError):
    """Invalid input; no partial summary should be used."""


def require(valid, message):
    if not valid:
        raise ContractError(message)


def fields(obj, names, where):
    require(isinstance(obj, dict) and set(obj) == set(names.split()),
            f"{where}: expected fields {names}")


def string(value, name):
    require(isinstance(value, str) and value and value == value.strip()
            and value.isprintable(), f"{name}: expected nonempty printable text")
    return value


def ident(value, name):
    string(value, name)
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value),
            f"{name}: invalid identifier")
    return value


def https(value, name):
    string(value, name)
    u = urlsplit(value)
    require(u.scheme == "https" and u.hostname and u.username is None
            and u.password is None and not any(c.isspace() for c in value),
            f"{name}: expected a public HTTPS URL without credentials")
    return value


def table(doc, key, allow_empty=False):
    rows = doc[key]
    require(isinstance(rows, list) and (allow_empty or rows), f"{key}: expected array")
    return rows


def version(doc):
    require(type(doc["version"]) is int and doc["version"] == 1, "unsupported version")


def registry(doc):
    fields(doc, "version families endpoints", "registry")
    version(doc)
    families, endpoints, locations = set(), {}, set()
    for row in table(doc, "families"):
        fields(row, "id publisher region documentation", "family")
        fid = ident(row["id"], "family id")
        require(fid not in families, f"duplicate family {fid}")
        families.add(fid)
        string(row["publisher"], "publisher")
        string(row["region"], "region")
        https(row["documentation"], "documentation")
    for row in table(doc, "endpoints", allow_empty=True):
        fields(row, "id family_id url kind status", "endpoint")
        eid, fid = ident(row["id"], "endpoint id"), ident(row["family_id"], "family id")
        location = https(row["url"], "endpoint URL")
        require(eid not in endpoints and location not in locations, f"duplicate endpoint {eid}")
        require(fid in families, f"{eid}: unknown family")
        require(row["kind"] in ("release", "calendar"), f"{eid}: unknown route kind")
        require(row["status"] in ("candidate", "hold"), f"{eid}: unknown review status")
        endpoints[eid] = row
        locations.add(location)
    return families, endpoints


def instant(value, name):
    string(value, name)
    require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                         r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", value)
            and not value.endswith("-00:00"), f"{name}: expected timestamp with known offset")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def evidence(rows, endpoints):
    """Combine repeated observations; never guess an event ID from headline/time."""
    seen = {}
    for row in rows:
        fields(row, "endpoint_id release_id version_id variant_id title state "
                    "publication_precision published_at observed_at", "observation")
        eid = ident(row["endpoint_id"], "endpoint id")
        require(eid in endpoints, f"{eid}: unknown endpoint")
        route = endpoints[eid]
        require(route["status"] != "hold", f"{eid}: endpoint on hold")
        key = (route["family_id"], *(ident(row[k], k) for k in
                                     ("release_id", "version_id", "variant_id")))
        title = string(row["title"], "title")
        state = row["state"]
        require(state in ("scheduled", "released", "withdrawn"), "invalid release state")
        require(route["kind"] != "calendar" or state == "scheduled",
                "a calendar endpoint may only attest a scheduled release")
        precision, published = row["publication_precision"], row["published_at"]
        observed = instant(row["observed_at"], "observed_at")
        if precision == "instant":
            pub = instant(published, "published_at")
            require(pub <= observed, "publication after observation")
        elif precision == "day":
            require(isinstance(published, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", published),
                    "day precision requires YYYY-MM-DD")
            pub = date.fromisoformat(published)
        else:
            require(precision == "unknown" and published is None, "missing/invalid precision")
            pub = None
        require(state != "scheduled" or precision == "unknown",
                "do not use scheduled time as published_at")
        payload = (title, state, precision, pub)
        if key in seen:
            previous, first = seen[key]
            require(previous == payload, f"conflicting data at immutable key: {key}")
            observed = min(observed, first)
        seen[key] = payload, observed

    editions = []
    for (family, release, revision, variant), ((_, state, precision, pub), first) in sorted(seen.items()):
        measurable = state == "released" and precision == "instant"
        editions.append({"family_id": family, "release_id": release, "version_id": revision,
                         "variant_id": variant, "state": state, "first_observed_at": first.isoformat(),
                         "publication_to_first_observed_seconds":
                             (first - pub).total_seconds() if measurable else None})
    return {"distinct_event_ids": len({k[:2] for k in seen}), "editions": editions}


NO_OBSERVATIONS = object()


def validate(catalog, observations=NO_OBSERVATIONS):
    families, endpoints = registry(catalog)
    summary = {"contract_version": 1, "source_families": len(families),
               "declared_endpoints": len(endpoints)}
    if observations is not NO_OBSERVATIONS:
        fields(observations, "version observations", "observation document")
        version(observations)
        summary.update(evidence(table(observations, "observations", allow_empty=True), endpoints))
    return summary


def unique_object(pairs):
    obj = {}
    for k, v in pairs:
        require(k not in obj, f"duplicate JSON key: {k}")
        obj[k] = v
    return obj


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique_object)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("registry", help="local v1 registry JSON")
    parser.add_argument("observations", nargs="?", help="optional local v1 observation JSON")
    args = parser.parse_args()
    try:
        result = validate(load(args.registry), load(args.observations) if args.observations else NO_OBSERVATIONS)
    except (ValueError, OverflowError, OSError) as exc:
        print(f"invalid contract: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
