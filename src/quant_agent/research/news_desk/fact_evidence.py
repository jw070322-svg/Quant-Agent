"""Versioned, conservative factual observations.

Input is a human-reviewed transcription, not a proof that a URL contains a value.
Only specifically reviewed separately produced records qualify for independence.
No editorial labels, reader events, network calls or ranking dependencies.
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
import re
from urllib.parse import urlsplit

from .official import OFFICIAL
from .fact_review import digest, iso, stamp, sample_index

SCHEMA = "news-facts-v1"
CRITERIA = "fact-criteria-v1"
DIMENSIONS = ("event_id", "subject", "metric", "unit", "period", "modality", "effective_date")
MODALITIES = {"reported", "actual", "planned", "forecast", "assessment", "call", "publication"}
UNITS = {"category", "boolean", "date", "ordinal", "count", "people", "USD", "CAD",
         "percent", "percentage_point", "index_point", "tonnes", "days", "countries_and_territories"}
PRIMARY = {"headline", "issuer_document"}
TARGET = {"fed-monetary": "Federal Reserve Board", "ecb-press": "European Central Bank",
          "statcan-labour": "Statistics Canada", "rba-media": "Reserve Bank of Australia", "fao-news": "FAO"}

# Narrow, manually reviewed record attestations. These are not domain allowlists.
# The Kenyan President's own opening declaration was separately authored, not a
# publication of the FAO report. It establishes ONLY that event's occurrence
# and location/date, not the organizers' participant estimates or other claims.
KENYA_URL = ("https://www.president.go.ke/wp-content/uploads/2026/11/"
             "DURING-THE-OPENING-OF-THE-THIRD-GLOBAL-PARLIAMENTARY-SUMMIT-AGAINST-HUNGER-AND-MALNUTRITION.pdf")
KENYA_RELEASE = ("https://www.fao.org/newsroom/detail/"
                 "parliamentarians-urged-to-turn-hunger-commitments-into-action-as-global-summit-opens-in-kenya/en")
WHO_URL = ("https://www.who.int/singapore/news/detail-global/"
           "08-12-2026-new-independent-scientific-panel-to-inform-global-response-to-antimicrobial-resistance-threat")
WHO_RELEASE = ("https://www.fao.org/newsroom/detail/"
               "new-independent-scientific-panel-to-inform-global-response-to-antimicrobial-resistance-threat/en")


def event_id(key):
    return digest({"public_event": text(key, 180)})


def attestations():
    """Exact semantic assertions, origin, publication precision and record locator."""
    def entry(release, key, subject, metric, unit, period, modality, value, url, publisher,
              origin, method, locator, published, classification):
        dimensions = dict(zip(DIMENSIONS, (event_id(key), subject, metric, unit, period, modality, None)))
        return (release, dimensions, value, url, publisher, origin, method, locator, published, classification)

    return (
        # Italy's own ministry describes its deputy minister's participation;
        # it is independently authored in Italian, not a translated FAO release.
        # Its relative event date differs from FAO's date. Preserve both, do
        # not decide whether the event date or either publication date is wrong.
        entry("https://www.fao.org/newsroom/detail/fao-marks-first-international-day-of-the-mediterranean-diet/en",
              "mediterranean-diet-first-observance-2026", "FAO Rome first Mediterranean Diet Day celebration",
              "event_day", "date", "2026-11", "actual", "2026-11-24",
              "https://www.esteri.it/it/sala_stampa/archivionotizie/comunicati/2026/11/"
              "vice-ministro-cirielli-alle-celebrazioni-della-prima-giornata-internazionale-della-dieta-mediterranea/",
              "Italian Ministry of Foreign Affairs", "italian-mfa:cirielli-fao-participation-2026-11",
              "separately_authored_occurrence_record", "publication date and first paragraph (Italian)", "2026-11-25", "independent"),
        entry(KENYA_RELEASE, "global-parliamentary-hunger-summit-2026", "third global parliamentary summit against hunger and malnutrition",
              "opened", "boolean", "2026-11-16", "actual", "true", KENYA_URL,
              "Office of the President of Kenya", "kenya-president:opening-address-2026-11-16",
              "separately_authored_occurrence_record", "page 12 paragraph 49", "2026-11-16", "independent"),
        entry(KENYA_RELEASE, "global-parliamentary-hunger-summit-2026", "third global parliamentary summit against hunger and malnutrition",
              "opening_location", "category", "2026-11-16", "actual", "Nairobi, Kenya", KENYA_URL,
              "Office of the President of Kenya", "kenya-president:opening-address-2026-11-16",
              "separately_authored_occurrence_record", "page 2 paragraph 1 and page 12 paragraph 49", "2026-11-16", "independent"),
        entry(WHO_RELEASE, "ipea-launch-2026", "Independent Panel on Evidence for Action against Antimicrobial Resistance",
              "launched", "boolean", "2026-12-07", "actual", "true", WHO_URL,
              "WHO", "quadripartite:ipea-joint-launch-2026", "joint_release",
              "opening paragraph", "2026-12-08", "same_origin"),
        entry("https://www.fao.org/newsroom/detail/fao-food-price-index-declines-in-november--led-by-maize-and-sugar-prices/en",
              "fao-food-price-index-2026-11", "FAO Food Price Index", "level", "index_point", "2026-11",
              "reported", "132", "https://www.fao.org/worldfoodsituation/foodpricesindex", "FAO",
              "fao:food-price-index-november-2026", "same_dataset", "November 2026 FFPI release", "2026-12-04", "same_origin"),
        entry("https://www.federalreserve.gov/newsevents/pressreleases/monetary20261028a.htm",
              "fomc-2026-10-28", "federal funds target range", "lower_bound", "percent", "2026-10-28",
              "reported", "3.75", "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261028a1.htm",
              "Federal Reserve Board", "fed:fomc-decision-2026-10-28", "implementation_of_same_decision",
              "domestic policy directive", "2026-10-28", "same_origin"),
    )


def text(value, limit=200):
    if (not isinstance(value, str) or not 0 < len(value) <= limit or value != value.strip()
            or not value.isprintable()):
        raise ValueError("Invalid factual text field.")
    return value


def hash_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("Expected SHA-256 identifier.")
    return value


def citation(value):
    text(value, 1024)
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise ValueError("Invalid citation URL.") from exc
    if (not value.isascii() or any(ch.isspace() for ch in value) or parsed.scheme != "https"
            or not parsed.hostname or parsed.username or parsed.password or parsed.port
            or parsed.netloc != parsed.hostname or "." not in parsed.hostname
            or not parsed.path.startswith("/") or parsed.query or parsed.fragment
            or "%" in parsed.netloc or "\\" in value):
        raise ValueError("Citation must be a bare public HTTPS document URL.")
    return value


def exact(row, keys, what):
    if not isinstance(row, dict) or set(row) != set(keys):
        raise ValueError("Invalid " + what + " fields.")


def datestring(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", value):
        raise ValueError("Reference period must use ISO year, month or date.")
    # Preserve granularity; do not invent a timestamp.
    date.fromisoformat((value + "-01-01")[:10])
    return value


def period(value):
    if value == "unknown":
        return value
    text(value, 32)
    pieces = value.split("/")
    if len(pieces) == 1:
        return datestring(value)
    if len(pieces) != 2 or len(pieces[0]) != len(pieces[1]) or datestring(pieces[0]) > datestring(pieces[1]):
        raise ValueError("Invalid reference interval.")
    datestring(pieces[1])
    return value


def normalized_time(value):
    return iso(stamp(value))


def publication(value):
    if value is None:
        return None
    if isinstance(value, str) and re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", value):
        return datestring(value)
    return normalized_time(value)


def dimensions(row):
    result = {key: row[key] for key in DIMENSIONS}
    hash_id(result["event_id"])
    text(result["subject"], 180)
    text(result["metric"], 100)
    if result["modality"] not in MODALITIES or result["unit"] not in UNITS:
        raise ValueError("Unknown claim modality or unit.")
    period(result["period"])
    if result["effective_date"] is not None:
        if not isinstance(result["effective_date"], str) or len(result["effective_date"]) != 10:
            raise ValueError("Effective date must be an exact calendar date or null.")
        datestring(result["effective_date"])
    return result


def value_for(value, unit):
    text(value, 200)
    if unit == "boolean" and value not in ("true", "false"):
        raise ValueError("Boolean value must be true or false.")
    if unit == "date":
        if len(value) != 10:
            raise ValueError("Date value must retain exact calendar date.")
        datestring(value)
    elif unit not in ("category", "boolean"):
        try:
            number = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("Invalid numeric value.") from exc
        if (not number.is_finite() or abs(number) > Decimal("1e20") or
                not re.fullmatch(r"-?(?:0|[1-9]\d*)(?:\.\d*[1-9])?", value) or value == "-0"):
            raise ValueError("Numeric values must be finite canonical decimals.")
        if unit in ("count", "people", "ordinal", "days", "countries_and_territories") and (
                number < 0 or number != number.to_integral_value()):
            raise ValueError("Invalid count.")
    return value


def claim_id(row):
    return digest({"article_id": row["article_id"], "revision_hash": row["revision_hash"],
                   **dimensions(row)})


def primary_origin(revision):
    # Canonical underlying record, not the publisher's domain. Known shared
    # decisions, datasets and joint announcements use the same record origin.
    for release, _, _, _, _, origin, _, _, _, relation in attestations():
        if revision["url"] == release and relation == "same_origin":
            return origin
    return "issuer:" + revision["article_id"]


def known_relation(revision, observation):
    for release, dims, value, url, publisher, origin, method, locator, published, relation in attestations():
        if (revision["url"] == release and dimensions(observation) == dims
                and (observation["value"], observation["url"], observation["publisher"], observation["origin"],
                     observation["method"], observation["locator"], observation["published"]) ==
                    (value, url, publisher, origin, method, locator, published)):
            return relation
    return "unreviewed"


def validate_observation(row, revision, assessed):
    exact(row, (*DIMENSIONS, "value", "url", "publisher", "origin", "method", "locator",
                "published", "observed_at", "available_at", "mature_at", "source_revision"), "observation")
    dims = dimensions(row)
    val = value_for(row["value"], dims["unit"])
    citation(row["url"])
    for field in ("publisher", "origin", "method", "locator"):
        text(row[field], 240)
    observation = {**row, **dims, "value": val, "published": publication(row["published"])}
    for name in ("observed_at", "available_at", "mature_at"):
        observation[name] = normalized_time(row[name])
    seen, avail, mature = (stamp(observation[name]) for name in ("observed_at", "available_at", "mature_at"))
    if seen > assessed or avail < seen or mature < avail:
        raise ValueError("Evidence cannot mature before observation or be observed after assessment.")
    pub = observation["published"]
    if pub and "T" in pub and stamp(pub) > seen:
        raise ValueError("Evidence observation predates publication.")
    if pub and "T" not in pub and pub > iso(seen)[:len(pub)]:
        # Date-only sources retain dates, without fabricating publication instants.
        raise ValueError("Evidence calendar publication is later than observation.")
    source = revision["source_id"]
    if row["method"] in PRIMARY:
        if (row["url"] != revision["url"] or row["publisher"] != TARGET[source]
                or row["origin"] != primary_origin(revision)
                or seen < revision["first_observed"]):
            raise ValueError("Primary evidence must bind the exact sampled public revision.")
        if row["method"] == "headline":
            expected_pub = (iso(revision["published"]) if revision["published"] is not None
                            else revision["raw_time"] if revision["time_precision"] == "date" else None)
            if (row["locator"] != "feed headline" or row["source_revision"] != revision["revision_hash"]
                    or observation["published"] != expected_pub):
                raise ValueError("Headline evidence must match frozen citation, time and revision.")
        elif row["source_revision"] is not None:
            raise ValueError("Issuer document transcription cannot assert the headline revision as its document hash.")
        relation = "primary"
    else:
        # Reviewed external records are manual structured transcriptions. No invented raw
        # document digest: source_revision is null; the observation hash below identifies it.
        if row["source_revision"] is not None:
            raise ValueError("External manual record must not claim a sampled revision hash.")
        relation = known_relation(revision, observation)
    if dims["period"] == "unknown":
        raise ValueError("An observation must identify a known reference period.")
    if dims["modality"] == "actual":
        start = dims["period"].split("/")[0]
        if (start > iso(seen)[:len(start)] or
                (dims["unit"] == "date" and val > iso(seen)[:10]) or
                (dims["effective_date"] and dims["effective_date"] > iso(seen)[:10])):
            raise ValueError("An actual event cannot be observed before its reference period.")
    record = {key: value for key, value in observation.items() if key not in (
        "observed_at", "available_at", "mature_at")}
    return {**observation, "relation": relation, "record_hash": digest(record),
            "observation_hash": digest(observation)}


def normalize_claim(row, revisions, assessed):
    exact(row, ("article_id", "revision_hash", *DIMENSIONS, "value", "version", "supersedes",
                "observations", "abstention_reason"), "claim")
    key = text(row["article_id"], 160), hash_id(row["revision_hash"])
    if key not in revisions:
        raise ValueError("Claim revision is not in the frozen public sample.")
    dims = dimensions(row)
    value_for(row["value"], dims["unit"])
    if type(row["version"]) is not int or row["version"] < 1:
        raise ValueError("Invalid version.")
    if row["version"] == 1:
        if row["supersedes"] is not None:
            raise ValueError("Initial claim cannot supersede.")
    else:
        hash_id(row["supersedes"])
    if row["abstention_reason"] is not None:
        text(row["abstention_reason"], 400)
    if not isinstance(row["observations"], list) or len(row["observations"]) > 20:
        raise ValueError("Invalid or excessive observations.")
    observations = [validate_observation(o, revisions[key], assessed) for o in row["observations"]]
    # Reject duplicate presentations or extra aliases. A reviewed primary plus
    # same-origin check may have different document URLs but counts as one origin.
    citations = set()
    origins = defaultdict(set)
    for o in observations:
        dimension = tuple(o[k] for k in DIMENSIONS)
        key = (o["url"], dimension)
        relations = origins[(o["origin"], dimension)]
        if (key in citations or o["relation"] in relations or
                (relations and (relations | {o["relation"]}) != {"primary", "same_origin"})):
            raise ValueError("Duplicate underlying observation or citation.")
        citations.add(key)
        relations.add(o["relation"])
    if dims["period"] == "unknown" and (observations or row["abstention_reason"] is None):
        raise ValueError("Unknown claim period requires abstention, not comparable evidence.")
    if not observations and row["abstention_reason"] is None:
        raise ValueError("Missing observations require an explicit abstention reason.")
    return {**row, "observations": sorted(observations, key=lambda o: o["observation_hash"]),
            "claim_id": claim_id(row)}


def classify(claim, cutoff):
    eligible = [o for o in claim["observations"] if stamp(o["mature_at"]) <= cutoff]
    comparable = [o for o in eligible if dimensions(o) == dimensions(claim)]
    accepted = [o for o in comparable if o["relation"] != "unreviewed"]
    conflicting = [o for o in accepted if o["value"] != claim["value"]]
    matching = [o for o in accepted if o["value"] == claim["value"]]
    primary = any(o["relation"] == "primary" for o in matching)
    independent = any(o["relation"] == "independent" for o in matching)
    same_origin = any(o["relation"] == "same_origin" for o in matching)
    if conflicting:
        outcome, reason = "contradicted", "Comparable reviewed observation disagrees with the asserted value."
    elif primary and independent:
        outcome, reason = "independently_verified", "Exact assertion matched primary and separately produced reviewed record."
    elif primary and same_origin:
        outcome, reason = "same_origin_confirmation", "Primary and shared-origin records agree, not independent."
    elif primary:
        outcome, reason = "primary_only", "Issuer observation only; no separately produced comparable corroboration."
    else:
        outcome = "unresolved"
        reason = claim["abstention_reason"] or "No mature comparable primary observation."
    return {"outcome": outcome, "reason": reason,
            "mature_observations": eligible,
            "matching_reviewed_origins": sorted({o["origin"] for o in matching}),
            "conflicting_reviewed_origins": sorted({o["origin"] for o in conflicting})}


def raw_claim(version):
    """Recover import schema from a canonical ledger entry for validation/replay."""
    row = {key: version[key] for key in ("article_id", "revision_hash", *DIMENSIONS, "value",
                                         "version", "supersedes", "abstention_reason")}
    row["observations"] = [{key: value for key, value in o.items() if key not in ("relation", "observation_hash", "record_hash")}
                           for o in version["observations"]]
    return row


def validate_ledger(ledger, sample):
    revisions = sample_index(sample)
    exact(ledger, ("schema", "criteria", "sample_sha256", "versions"), "ledger")
    if (ledger["schema"] != SCHEMA or ledger["criteria"] != CRITERIA or
            ledger["sample_sha256"] != digest(sample) or not isinstance(ledger["versions"], list)):
        raise ValueError("Ledger schema, criteria or sample mismatch.")
    histories = defaultdict(list)
    by_hash = {}
    for version in ledger["versions"]:
        assessed = stamp(version["assessed_at"])
        imported = stamp(version["imported_at"])
        if assessed > imported or assessed < stamp(sample["as_of"]):
            raise ValueError("Version assessment or import is out of order.")
        canonical = normalize_claim(raw_claim(version), revisions, assessed)
        if version["version"] > 1:
            prior = by_hash.get(version["supersedes"])
            if not prior or any(canonical[k] != prior[k] for k in ("article_id", "revision_hash")):
                raise ValueError("Correction must link the previous version of the same sampled revision.")
            canonical["claim_id"] = prior["claim_id"]
        canonical.update(assessed_at=iso(assessed), imported_at=iso(imported))
        canonical["version_hash"] = digest(canonical)
        if canonical != version:
            raise ValueError("Ledger version content/hash mismatch.")
        chain = histories[canonical["claim_id"]]
        if version["version"] != len(chain) + 1 or (chain and (
                version["supersedes"] != chain[-1]["version_hash"] or
                assessed <= stamp(chain[-1]["assessed_at"]) or imported < stamp(chain[-1]["imported_at"]))):
            raise ValueError("Invalid claim correction chain.")
        chain.append(version)
        by_hash[version["version_hash"]] = version

    # Check every historical activation, including simultaneous corrections,
    # not just the current state. The same semantic event assertion may not be
    # counted as multiple claims because it appeared in multiple releases.
    active = {}
    timeline = defaultdict(list)
    for version in ledger["versions"]:
        timeline[stamp(version["imported_at"])].append(version)
    for _, versions in sorted(timeline.items()):
        for version in versions:
            active[version["claim_id"]] = version
        signatures = set()
        release_signatures = set()
        record_claims = {}
        for version in active.values():
            signature = tuple(version[k] for k in DIMENSIONS)
            release_signature = (version["article_id"], version["revision_hash"], *signature[1:])
            if signature in signatures or release_signature in release_signatures:
                raise ValueError("Duplicate atomic event assertion across sampled revisions.")
            signatures.add(signature)
            release_signatures.add(release_signature)
            for observation in version["observations"]:
                if observation["relation"] == "unreviewed":
                    continue
                record = (observation["origin"], *(observation[k] for k in DIMENSIONS if k != "event_id"))
                owner = record_claims.setdefault(record, version["claim_id"])
                if owner != version["claim_id"]:
                    raise ValueError("Duplicate reviewed evidence across atomic claims.")
    return histories


def import_claims(sample, payload, imported, previous=None):
    revisions = sample_index(sample)
    exact(payload, ("schema", "criteria", "sample_sha256", "assessed_at", "claims"), "import")
    if (payload["schema"] != SCHEMA or payload["criteria"] != CRITERIA or
            payload["sample_sha256"] != digest(sample) or not isinstance(payload["claims"], list)):
        raise ValueError("Import schema, criteria or sample mismatch.")
    assessed = stamp(payload["assessed_at"])
    if not stamp(sample["as_of"]) <= assessed <= imported:
        raise ValueError("Assessment must occur after sample freeze and by import time.")
    histories = validate_ledger(previous, sample) if previous is not None else {}
    ledger = {"schema": SCHEMA, "criteria": CRITERIA, "sample_sha256": digest(sample),
              "versions": list(previous["versions"]) if previous is not None else []}
    by_hash = {v["version_hash"]: v for v in ledger["versions"]}
    seen = set()
    for raw in payload["claims"]:
        row = normalize_claim(raw, revisions, assessed)
        if row["version"] > 1:
            prior = by_hash.get(row["supersedes"])
            if not prior or any(row[k] != prior[k] for k in ("article_id", "revision_hash")):
                raise ValueError("Correction must link a prior version of the same sampled revision.")
            row["claim_id"] = prior["claim_id"]
        id_ = row["claim_id"]
        if id_ in seen:
            raise ValueError("Duplicate atomic claim in import.")
        seen.add(id_)
        chain = histories.get(id_, [])
        if chain and row["version"] == chain[-1]["version"]:
            if raw_claim(chain[-1]) != raw_claim(row):
                raise ValueError("A correction requires a new linked version.")
            continue
        if row["version"] != len(chain) + 1 or (chain and (
                row["supersedes"] != chain[-1]["version_hash"] or assessed <= stamp(chain[-1]["assessed_at"]))):
            raise ValueError("Missing previous version or invalid correction.")
        row.update(assessed_at=iso(assessed), imported_at=iso(imported))
        row["version_hash"] = digest(row)
        ledger["versions"].append(row)
    validate_ledger(ledger, sample)
    return ledger
