"""Black-box tests for the public, network-independent contract CLI."""
import json
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "scripts/validation/global_sources.py"
FIX = ROOT / "tests/fixtures/global_sources"
CATALOG = ROOT / "configs/global_sources/registry.v1.json"


def run(*paths):
    return subprocess.run([sys.executable, "-B", str(CLI), *map(str, paths)],
                          capture_output=True, text=True, cwd=ROOT, check=False)


def fixture(name):
    return json.loads((FIX / f"{name}.v1.json").read_text())


def write(tmp, name, obj):
    path = tmp / name
    path.write_text(json.dumps(obj), encoding="utf-8")
    return path


def check(tmp, records, reg=None):
    return run(write(tmp, "reg.json", fixture("registry") if reg is None else reg),
               write(tmp, "obs.json", {"version": 1, "observations": records}))


def test_public_catalog_is_inventory_not_connected_sources():
    result = run(CATALOG)
    assert result.returncode == 0, result.stderr
    d = json.loads(result.stdout)
    assert d["source_families"] >= 31
    assert d["declared_endpoints"] < d["source_families"]
    assert "editions" not in d


def test_replay_edition_identity_and_delays(tmp_path):
    records = fixture("observations")["observations"]
    result = check(tmp_path, records)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["distinct_event_ids"] == 3 and len(out["editions"]) == 6
    lags = {(r["release_id"], r["version_id"], r["variant_id"]):
            r["publication_to_first_observed_seconds"] for r in out["editions"]}
    assert lags == {("2025-01", "first", "en"): 70,
                    ("2025-01", "first", "fr"): 60,
                    ("2025-01", "corrected", "en"): 15,
                    ("2025-01", "calendar", "en"): None,
                    ("2025-02", "first", "en"): None,
                    ("2025-q1-special", "first", "en"): None}
    # Later polling and file order cannot replace a first observation.
    assert check(tmp_path, list(reversed(records))).stdout == result.stdout


def test_same_publisher_id_in_different_families_is_not_a_merge(tmp_path):
    reg = fixture("registry")
    reg["families"].append({**reg["families"][0], "id": "other", "publisher": "Other office",
                            "documentation": "https://other.example/docs"})
    reg["endpoints"].append({**reg["endpoints"][0], "id": "other-en", "family_id": "other",
                             "url": "https://other.example/release"})
    row = fixture("observations")["observations"][1]
    result = check(tmp_path, [row, {**row, "endpoint_id": "other-en"}], reg)
    assert json.loads(result.stdout)["distinct_event_ids"] == 2


def test_release_and_withdrawal_have_separate_versions(tmp_path):
    row = fixture("observations")["observations"][1]
    revised = {**row, "state": "withdrawn", "version_id": "withdrawal"}
    out = json.loads(check(tmp_path, [row, revised]).stdout)
    assert out["distinct_event_ids"] == 1 and len(out["editions"]) == 2
    withdrawal = next(r for r in out["editions"] if r["state"] == "withdrawn")
    assert withdrawal["publication_to_first_observed_seconds"] is None


@pytest.mark.parametrize("state", ["released", "withdrawn"])
def test_calendar_does_not_attest_publisher_state(tmp_path, state):
    row = fixture("observations")["observations"][1]
    result = check(tmp_path, [{**row, "endpoint_id": "sample-calendar", "state": state}])
    assert result.returncode == 1 and result.stdout == ""
    assert "calendar endpoint may only attest a scheduled release" in result.stderr


@pytest.mark.parametrize("change", [
    {"published_at": "2025-02-12T09:00:00"}, {"observed_at": "2025-02-12"},
    {"observed_at": "2025-02-12T09:01:10-00:00"}, {"published_at": "2025-03-01T09:00:00Z"},
    {"publication_precision": "day"}, {"publication_precision": "unknown"},
    {"endpoint_id": "unknown"},
    {"release_id": ""}, {"state": "live"}, {"state": "scheduled"},
    {"publication_precision": "day", "published_at": "2025-02-30"}, {"active": True},
])
def test_invalid_observation_fails_without_summary(tmp_path, change):
    row = fixture("observations")["observations"][1]
    result = check(tmp_path, [{**row, **change}])
    assert result.returncode == 1 and result.stdout == "" and "invalid contract:" in result.stderr


def test_conflicting_immutable_payload_rejected(tmp_path):
    row = fixture("observations")["observations"][1]
    result = check(tmp_path, [row, {**row, "title": "Different release text"}])
    assert result.returncode == 1 and "conflicting data" in result.stderr


@pytest.mark.parametrize("kind", ["duplicate-family", "duplicate-url", "unknown-family",
                                   "held-route", "unknown-version", "credentials"])
def test_registry_errors(tmp_path, kind):
    reg = fixture("registry")
    if kind == "duplicate-family":
        reg["families"] *= 2
    elif kind == "duplicate-url":
        reg["endpoints"].append({**reg["endpoints"][0], "id": "alias"})
    elif kind == "unknown-family":
        reg["endpoints"][0]["family_id"] = "missing"
    elif kind == "held-route":
        reg["endpoints"][0]["status"] = "hold"
    elif kind == "unknown-version":
        reg["version"] = True
    else:
        reg["endpoints"][0]["url"] = "https://name:password@issuer.example/feed"
    result = check(tmp_path, [fixture("observations")["observations"][1]], reg)
    assert result.returncode == 1 and not result.stdout


def test_null_document_and_duplicate_json_property_are_errors(tmp_path):
    reg = FIX / "registry.v1.json"
    assert run(reg, write(tmp_path, "null.json", None)).returncode == 1
    obs = tmp_path / "dup.json"
    obs.write_text('{"version":1,"version":1,"observations":[]}', encoding="utf-8")
    assert "duplicate JSON key" in run(reg, obs).stderr
