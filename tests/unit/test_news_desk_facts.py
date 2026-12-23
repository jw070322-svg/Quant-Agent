"""Independent synthetic challenge cases; never mix with the real factual cohort."""
from contextlib import contextmanager
from copy import deepcopy
import json
import sqlite3
import subprocess
import time

import pytest

from quant_agent.research.news_desk import fact_evidence as f, fact_review as r, official
from quant_agent.research.news_desk.fixtures import collect
from quant_agent.research.news_desk.store import Store
from test_news_desk_entrypoint import command
from test_news_official_desk import FED, ECB, feed, rss, wave_payloads

T = r.stamp("2026-12-05T00:00:00Z")


@pytest.fixture
def cohort(tmp_path):
    database = tmp_path / "official.db"
    store = Store(database, clock=lambda: T)
    items, statuses = official.collect_official(["fed-monetary", "ecb-press"],
        lambda url: feed(rss(FED if "federalreserve" in url else ECB)), lambda: T)
    store.ingest(items, statuses)
    # Demo records must never join the official sample.
    demo, status = collect(["demo-fin"])
    store.ingest(demo, status)
    sample = r.freeze(database, T + 1)
    assert sample["counts"] == {"fed-monetary": 1, "ecb-press": 1, "statcan-labour": 0,
                                "rba-media": 0, "fao-news": 0}
    return database, store, sample, sample["revisions"][0]


@pytest.fixture
def scenario(cohort, monkeypatch):
    _, _, sample, revision = cohort
    dims = {"event_id": f.event_id("synthetic-rail-2026"), "subject": "synthetic rail operator",
            "metric": "route_count", "unit": "count", "period": "2026-12-04", "modality": "actual",
            "effective_date": None}
    common = dict(dims, value="3", published="2026-12-04", observed_at=r.iso(T+2),
                  available_at=r.iso(T+2), mature_at=r.iso(T+2), source_revision=None)
    separate = dict(common, url="https://registry.example.org/records/rail-4", publisher="Example Registry",
                    origin="registry:route-register-4", method="separately_authored_occurrence_record", locator="row 4")
    shared = dict(common, url="https://secondary.example.org/records/rail-4", publisher="Example Relay",
                  origin="issuer:joint-rail-4", method="joint_release", locator="table 1")
    # Synthetic controlled provenance oracle: a specific record independently
    # produced by a register vs a relay of the exact same announcement.
    def record(obs, relation):
        return (revision["url"], dims, obs["value"], obs["url"], obs["publisher"], obs["origin"],
                obs["method"], obs["locator"], obs["published"], relation)
    monkeypatch.setattr(f, "attestations", lambda: (record(separate, "independent"), record(shared, "same_origin")))
    primary = dict(common, url=revision["url"], publisher=f.TARGET[revision["source_id"]],
                   origin="issuer:joint-rail-4", method="headline", locator="feed headline",
                   published=r.iso(revision["published"]), source_revision=revision["revision_hash"])
    row = dict(dims, article_id=revision["article_id"], revision_hash=revision["revision_hash"],
               value="3", version=1, supersedes=None, observations=[primary, separate], abstention_reason=None)
    return sample, row, primary, separate, shared


def payload(sample, claims, assessed=T+3):
    return {"schema": f.SCHEMA, "criteria": f.CRITERIA, "sample_sha256": r.digest(sample),
            "assessed_at": r.iso(assessed), "claims": claims}


def evaluate(sample, row, cutoff=T+5):
    ledger = f.import_claims(sample, payload(sample, [row]), T+4)
    return r.audit(sample, ledger, cutoff)["claims"][0]


# At least 20 standalone, expected-oracle challenge cases. No real-source
# evidence or application result is used as the expected answer.
@pytest.mark.parametrize("case,expected", [
    ("independent_exact", "independently_verified"),
    ("primary_only", "primary_only"),
    ("joint_release", "same_origin_confirmation"),
    ("unknown_origin", "primary_only"),
    ("unknown_domain", "primary_only"),
    ("different_publisher", "primary_only"),
    ("different_method", "primary_only"),
    ("different_locator", "primary_only"),
    ("different_publication", "primary_only"),
    ("different_unit", "primary_only"),
    ("different_period", "primary_only"),
    ("different_event", "primary_only"),
    ("different_modality", "primary_only"),
    ("different_effective_date", "primary_only"),
    ("different_evidence_value", "primary_only"),
    ("translation", "primary_only"),
    ("same_origin_alias", "primary_only"),
    ("contradicted", "contradicted"),
    ("independent_without_primary", "unresolved"),
    ("no_evidence", "unresolved"),
    ("immature_independent", "primary_only"),
    ("immature_primary", "unresolved"),
    ("unknown_period", "unresolved"),
    ("pending_availability", "primary_only"),
])
def test_challenge_outcomes(scenario, case, expected):
    sample, row, primary, separate, shared = deepcopy(scenario)
    if case == "primary_only":
        row["observations"] = [primary]
    elif case == "joint_release":
        row["observations"] = [primary, shared]
    elif case == "unknown_origin":
        separate["origin"] = "different-origin-claimed-by-importer"
    elif case == "unknown_domain":
        separate["url"] = "https://different.example.org/records/rail-4"
    elif case == "different_publisher":
        separate["publisher"] = "Another Publisher"
    elif case == "different_method":
        separate["method"] = "self_reviewed"
    elif case == "different_locator":
        separate["locator"] = "row 5"
    elif case == "different_publication":
        separate["published"] = "2026-12-05"
    elif case == "different_unit":
        separate["unit"] = "percent"
    elif case == "different_period":
        separate["period"] = "2026-12-03"
    elif case == "different_event":
        separate["event_id"] = f.event_id("other-event")
    elif case == "different_modality":
        separate["modality"] = "planned"
    elif case == "different_effective_date":
        separate["effective_date"] = "2026-12-05"
    elif case == "different_evidence_value":
        separate["value"] = "4"
    elif case == "translation":
        separate["method"] = "translation"
    elif case == "same_origin_alias":
        # A user-provided origin that looks different isn't evidence that a
        # shared press release was independently produced.
        shared["origin"] = "claimed-new-origin"
        row["observations"] = [primary, shared]
    elif case == "contradicted":
        primary["value"] = row["value"] = "4"
    elif case == "independent_without_primary":
        row["observations"] = [separate]
    elif case == "no_evidence":
        row.update(observations=[], abstention_reason="No source record")
    elif case == "immature_independent":
        separate["mature_at"] = r.iso(T+10)
    elif case == "immature_primary":
        primary["mature_at"] = r.iso(T+10)
    elif case == "unknown_period":
        row.update(period="unknown", observations=[], abstention_reason="No reference period")
    elif case == "pending_availability":
        separate["available_at"] = separate["mature_at"] = r.iso(T+10)
    result = evaluate(sample, row)
    assert result["outcome"] == expected
    if case == "joint_release":
        assert result["matching_reviewed_origins"] == ["issuer:joint-rail-4"]
    if case == "contradicted":
        assert result["conflicting_reviewed_origins"] == ["registry:route-register-4"]
    if case in ("immature_independent", "pending_availability"):
        assert [o["url"] for o in result["mature_observations"]] == [primary["url"]]


@pytest.mark.parametrize("case", [
    "duplicate_exact", "duplicate_url_alias", "duplicate_origin_alias", "future_observation",
    "availability_before_observed", "maturity_before_available", "future_publication",
    "future_actual_event", "future_effective_date", "unknown_observation_period", "missing_abstention",
    "wrong_revision", "foreign_primary_url", "wrong_primary_origin", "wrong_primary_publisher",
    "wrong_headline_time", "wrong_headline_hash", "pretend_document_hash", "bad_url_http",
    "bad_url_userinfo", "bad_url_query", "bad_unit", "bad_numeric_value", "invalid_period",
    "negative_count", "editorial_label", "unlinked_correction",
])
def test_reject_invalid_challenges(scenario, case):
    sample, row, primary, separate, shared = deepcopy(scenario)
    if case == "duplicate_exact":
        row["observations"].append(deepcopy(separate))
    elif case == "duplicate_url_alias":
        row["observations"].append(dict(separate, origin="impostor"))
    elif case == "duplicate_origin_alias":
        row["observations"].append(dict(separate, url="https://alias.example.org/rail-4"))
    elif case == "future_observation":
        separate["observed_at"] = separate["available_at"] = separate["mature_at"] = r.iso(T+10)
    elif case == "availability_before_observed":
        separate["available_at"] = r.iso(T)
    elif case == "maturity_before_available":
        separate["mature_at"] = r.iso(T)
    elif case == "future_publication":
        separate["published"] = "2026-12-06"
    elif case == "future_actual_event":
        separate["period"] = "2026-12-06"
    elif case == "future_effective_date":
        separate["effective_date"] = "2026-12-06"
    elif case == "unknown_observation_period":
        separate["period"] = "unknown"
    elif case == "missing_abstention":
        row["observations"] = []
    elif case == "wrong_revision":
        row["revision_hash"] = "0"*64
    elif case == "foreign_primary_url":
        primary["url"] = ECB
    elif case == "wrong_primary_origin":
        primary["origin"] = "claimed-origin"
    elif case == "wrong_primary_publisher":
        primary["publisher"] = "Fake publisher"
    elif case == "wrong_headline_time":
        primary["published"] = "2026-12-04"
    elif case == "wrong_headline_hash":
        primary["source_revision"] = "0"*64
    elif case == "pretend_document_hash":
        primary["method"] = "issuer_document"
    elif case == "bad_url_http":
        separate["url"] = "http://registry.example.org/record"
    elif case == "bad_url_userinfo":
        separate["url"] = "https://user:secret@registry.example.org/record"
    elif case == "bad_url_query":
        separate["url"] += "?session=secret"
    elif case == "bad_unit":
        row["unit"] = "unknown_unit"
    elif case == "bad_numeric_value":
        row["value"] = "NaN"
    elif case == "invalid_period":
        row["period"] = "2026-02-30"
    elif case == "negative_count":
        row["value"] = "-1"
    elif case == "editorial_label":
        row["relevant"] = True
    elif case == "unlinked_correction":
        row.update(version=2, supersedes="0"*64)
    with pytest.raises(ValueError):
        evaluate(sample, row)


def test_replay_corrections_of_value_period_and_unit(scenario):
    sample, row, primary, separate, _ = deepcopy(scenario)
    original = f.import_claims(sample, payload(sample, [row]), T+4)
    version = original["versions"][0]
    # Before actual import, neither the claim nor any source is visible.
    before = r.audit(sample, original, T+3)
    assert before["claim_count"] == 0 and before["claims"] == []
    old = r.audit(sample, original, T+5)
    correction = dict(row, value="4", unit="percent", period="2026-12-03",
                      version=2, supersedes=version["version_hash"])
    correction["observations"] = [dict(primary, value="4", unit="percent", period="2026-12-03")]
    modified = f.import_claims(sample, payload(sample, [correction], T+6), T+7, original)
    assert r.audit(sample, modified, T+5) == old
    current = r.audit(sample, modified, T+8)["claims"][0]
    assert (current["claim_id"], current["version"], current["value"], current["unit"], current["period"]) == (
        version["claim_id"], 2, "4", "percent", "2026-12-03")
    assert current["outcome"] == "primary_only"
    assert f.import_claims(sample, payload(sample, [correction], T+6), T+8, modified) == modified
    forged = deepcopy(modified)
    forged["versions"][0]["value"] = "8"
    with pytest.raises(ValueError, match="hash mismatch"):
        r.audit(sample, forged, T+8)


def test_exact_duplicate_claim_and_cross_release_event(scenario, cohort):
    sample, row, *_ = deepcopy(scenario)
    with pytest.raises(ValueError, match="Duplicate atomic claim"):
        f.import_claims(sample, payload(sample, [row, deepcopy(row)]), T+4)
    alias = dict(row, event_id=f.event_id("same-assertion-renamed"),
                 observations=[], abstention_reason="Renaming cannot create a separate atomic claim")
    with pytest.raises(ValueError, match="Duplicate atomic event assertion"):
        f.import_claims(sample, payload(sample, [row, alias]), T+4)
    other = sample["revisions"][1]
    same = dict(row, article_id=other["article_id"], revision_hash=other["revision_hash"],
                observations=[], abstention_reason="No independently produced evidence")
    with pytest.raises(ValueError, match="Duplicate atomic event assertion"):
        f.import_claims(sample, payload(sample, [row, same]), T+4)


def test_sample_has_no_future_leakage_or_personal_fields(cohort):
    db, store, sample, first = cohort
    assert set(first) == {"article_id", "revision_hash", "revision", "source_id", "url",
                         "first_observed", "published", "raw_time", "time_precision", "content_hash", "attribution"}
    assert r.freeze(db, T+1) == sample
    # Introduce a later changed title, a future-dated official item and a
    # second issuer's date-only future publication. The frozen cohort stays unchanged.
    later, statuses = official.collect_official(["fed-monetary"], lambda _: feed(rss(FED, "Correction")), lambda: T+10)
    Store(db, clock=lambda: T+10).ingest(later, statuses)
    assert r.freeze(db, T+1) == sample
    assert r.freeze(db, T+11)["revisions"][-1]["revision"] == 2
    canada, status = official.collect_official(["statcan-labour"], lambda _: wave_payloads()["statcan-labour"], lambda: T+12)
    assert canada
    canada[0] = dict(canada[0], raw_time="2026-12-06", time_precision="date", published=None)
    Store(db, clock=lambda: T+12).ingest(canada, status)
    assert r.freeze(db, T+13)["counts"]["statcan-labour"] == 0
    with pytest.raises(ValueError, match="predates"):
        r.audit(sample, {"schema": f.SCHEMA, "criteria": f.CRITERIA, "sample_sha256": r.digest(sample),
                         "versions": []}, T)


def test_tampered_sample_and_output_immutability(cohort, tmp_path):
    _, _, sample, _ = cohort
    altered = deepcopy(sample)
    altered["revisions"][0]["revision_hash"] = "0"*64
    with pytest.raises(ValueError, match="digest"):
        r.sample_index(altered)
    target = tmp_path / "frozen.json"
    r.write_once(target, sample)
    original = target.read_bytes()
    r.write_once(target, sample)
    with pytest.raises(ValueError, match="different content"):
        r.write_once(target, altered)
    assert target.read_bytes() == original


def test_actual_cli_sample_import_audit_replay(cohort, tmp_path):
    db, _, sample, revision = cohort
    def run(*args, expected=0):
        argv, environment = command(db, *map(str,args))
        result = subprocess.run(argv, env=environment, capture_output=True, timeout=15)
        assert result.returncode == expected, result.stderr.decode(errors="replace")
        return json.loads(result.stdout) if expected == 0 else result.stderr.decode()
    sample_file, raw_file, ledger_file, report_file = [tmp_path / name for name in
        ("sample.json","claims.json","ledger.json","report.json")]
    chosen = run("fact-sample", "--as-of", r.iso(T+1), "--output", sample_file)
    assert chosen["sha256"] == r.digest(sample)
    dims = dict(event_id=f.event_id("cli-synthetic-claim"), subject="Example synthetic rail policy", metric="published",
                unit="boolean", period="2026-12-04", modality="publication", effective_date=None)
    observation = dict(dims, value="true", url=revision["url"], publisher=f.TARGET[revision["source_id"]],
                       origin=f.primary_origin(revision), method="headline", locator="feed headline",
                       published=r.iso(revision["published"]), source_revision=revision["revision_hash"],
                       observed_at=r.iso(T+2), available_at=r.iso(T+2), mature_at=r.iso(T+2))
    row = dict(dims, value="true", article_id=revision["article_id"], revision_hash=revision["revision_hash"],
               version=1, supersedes=None, observations=[observation], abstention_reason=None)
    r.write_once(raw_file, payload(sample, [row]))
    imported = run("fact-import", "--sample", sample_file, "--input", raw_file, "--output", ledger_file)
    assert imported["versions"] == 1
    cutoff = r.iso(time.time())
    report = run("fact-audit", "--sample", sample_file, "--ledger", ledger_file, "--as-of", cutoff,
                 "--output", report_file)
    assert report["claim_count"] == 1 and report["outcomes"]["primary_only"] == 1
    assert report == run("fact-audit", "--sample", sample_file, "--ledger", ledger_file, "--as-of", cutoff,
                         "--output", report_file)
    assert imported == run("fact-import", "--sample", sample_file, "--input", raw_file, "--previous", ledger_file,
                           "--output", ledger_file)
    # A later correction imported through the real CLI is a new file. The
    # former cutoff replays identically even when the new ledger is supplied.
    first = r.read_json(ledger_file)["versions"][0]
    correction = dict(row, value="false", version=2, supersedes=first["version_hash"],
                      observations=[dict(observation, value="false")])
    new_input, new_ledger, new_report = [tmp_path/name for name in
        ("correction.json","ledger-v2.json","report-v2.json")]
    r.write_once(new_input, payload(sample, [correction], T+4))
    run("fact-import", "--sample", sample_file, "--input", new_input, "--previous", ledger_file,
        "--output", new_ledger)
    assert run("fact-audit", "--sample", sample_file, "--ledger", new_ledger, "--as-of", cutoff,
               "--output", report_file) == report
    run("fact-audit", "--sample", sample_file, "--ledger", new_ledger, "--as-of", r.iso(time.time()),
        "--output", new_report)
    assert r.read_json(new_report)["claims"][0]["version"] == 2
    assert "future" in run("fact-audit", "--sample", sample_file, "--ledger", ledger_file,
                           "--as-of", "2099-01-01T00:00:00Z", "--output", tmp_path/"bad.json", expected=2)

def test_sample_queries_only_public_revision_table(cohort, monkeypatch):
    db, _, sample, _ = cohort
    original = Store.connection
    visited = []
    @contextmanager
    def guarded(self, write=False):
        assert self.read_only and not write
        with original(self, write=write) as connection:
            def authorizer(action, table, column, *_):
                if action == sqlite3.SQLITE_READ:
                    visited.append(table)
                    if table != "revisions" and table != "eligible":
                        return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            connection.set_authorizer(authorizer)
            yield connection
    monkeypatch.setattr(Store, "connection", guarded)
    assert r.freeze(db, T+1) == sample
    assert "revisions" in visited
