# Global release source contract v1

This is an **offline inventory and identity check**, not an enabled feed list.
The [candidate catalog](../../configs/global_sources/registry.v1.json) lists
45 organizations and their own documentation. Five example routes illustrate
the wire contract; two belong to the same publisher. No URL is opened.
Listing a family or route grants no rights to poll, copy, store or redistribute
its content and is not evidence of availability, independence or latency.

## Run from the repository root (Python 3.11+)

```console
python scripts/validation/global_sources.py configs/global_sources/registry.v1.json
python scripts/validation/global_sources.py tests/fixtures/global_sources/registry.v1.json tests/fixtures/global_sources/observations.v1.json
python -m pytest -q tests/unit/test_global_sources_contract.py
```

The first command validates the public catalog. The second replays fictional
records using a separate fixture registry, so they cannot be mistaken for real
issuer statements. A valid input returns a JSON summary and exit code 0. Invalid
input returns exit code 1, an error on stderr and no partial result.

## Registry

Both JSON documents have integer `version: 1`. Unknown fields, unsupported
versions and duplicate JSON properties are errors. Identifiers are case-sensitive
tokens (letters or digits, then letters, digits, dots, hyphens, colons or
underscores; at most 128 characters).

* A **family** has `id`, `publisher`, `region` and an HTTPS `documentation` URL.
  It names an originating organization. A distributor, another format or language
  for the same release is not a new family. Separate families can still report
  the same underlying fact; family counts do not measure corroboration.
* An **endpoint** has a unique `id`, an existing `family_id`, an HTTPS `url`,
  a `kind` (`calendar` or `release`) and a review `status` (`candidate` or
  `hold`). Duplicate literal endpoint URLs are rejected. A family may have
  no route until one is reviewed. Candidates are never automatically enabled;
  a held endpoint cannot submit observations. Calendar endpoints can only attest
  scheduled entries. Publication and publisher withdrawals require release routes;
  calendar cancellations are outside v1. Endpoint strings are reference metadata,
  not authorization or a network allowlist.

## Release observations

An observation references an `endpoint_id`. The publisher family comes from the
registry. `(family_id, release_id)` identifies an event; `(version_id, variant_id)`
within that event identifies an immutable edition. Use publisher-supplied
identities or a reviewed, source-specific mapping; **do not derive identity
from headlines, event similarity, language, dates or file order**. If identity
cannot be verified, hold the record for review rather than guessing. Joint or
cross-publisher releases need separate evidence and reconciliation; v1 never
automatically merges across publishers.

A translation can share a release and version but has a distinct variant and
its own publication time. A correction or withdrawal gets a new version.
Different events with the same title retain different release IDs. Repeated
observations of the same edition can arrive out of order: the earliest
`observed_at` wins. Conflicting title, state or publication metadata at an
existing edition key fails closed; don't overwrite an earlier edition. The
summary is historical, not a selection of the current or last version.

| Field | Meaning |
| --- | --- |
| `title` | Display text, not a key. Fixtures contain authored examples only. |
| `state` | `scheduled`, `released` or `withdrawn`. A scheduled entry has no publication time. All IDs in the file are counted, including scheduled and withdrawn events; this is not a live-release counter. |
| `published_at`, `publication_precision` | For that edition: ISO timestamp with known UTC offset (`instant`), local calendar date (`day`), or JSON null (`unknown`). An embargo/scheduled time is **not** the publication time. |
| `observed_at` | Actual observation timestamp with seconds and a known numeric offset or Z. No naive local times or implicit DST inference. |

The output's `publication_to_first_observed_seconds` is reportable only for a
released edition with instant precision. Day-only, unknown, scheduled and
withdrawn observations produce JSON null, **not zero**. A known publication
after the observation is invalid. The lag is for that edition and the observations
provided, not publisher transport time, earliest market awareness or market
impact. The generated fixtures yield three event IDs and six editions from
seven observations; the French and corrected editions of the first event do
not create two more events.

No collector, scheduler, market analysis, ranking, storage or execution module
imports this contract. Confirm per-source rights, revisions, provenance, rate
limits, availability and timestamp quality separately before considering any
runtime adapter.
