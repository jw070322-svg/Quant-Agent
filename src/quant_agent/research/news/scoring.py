"""Scoring: I (impact scope), Q (information completeness), F (freshness).

All arithmetic is Decimal — binary floats would round 0.775 down to 0.77 and
break the acceptance sample. The final score is round-half-up to 2 decimals
and emitted as a JSON number.

- I: explicit scope cues (config tiers) → section default → None (0).
- Q: named entity / clear action / verifiable detail (date, document number,
  number+unit). 3 checks → 1, 2 → 0.5 (handover default), else 0.
- F: [0, tier1] → 1; (tier1, tier2] → 0.5; > tier2 or unavailable → 0.
  A publish time later than as_of is flagged upstream (future_publish) and
  arrives here as unavailable; weights are never redistributed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from .cleaning import TimeResult
from .classify import scope_impact


@dataclass
class Factors:
    i: Decimal
    q: Decimal
    f: Decimal
    score: Decimal
    evidence: dict = field(default_factory=dict)   # per-factor human-readable evidence
    q_checks: dict = field(default_factory=dict)


def round_half_up(value: Decimal, places: int = 2) -> Decimal:
    quantum = Decimal(1).scaleb(-places)
    return value.quantize(quantum, rounding=ROUND_HALF_UP)


def _compile_patterns(patterns: list[str]) -> list[re.Pattern]:
    out = []
    for p in patterns:
        try:
            out.append(re.compile(p, re.I))
        except re.error:
            continue
    return out


def compute_completeness(title: str, content: str, scoring_cfg: dict) -> tuple[Decimal, dict]:
    comp = scoring_cfg["completeness"]
    combined = f"{title}\n{content}"
    # ASCII-insensitive matching so bilingual cue lists hit either casing;
    # Chinese cues are unaffected by lowercasing.
    combined_l = combined.lower()
    checks: dict[str, object] = {}

    named = next((c for c in comp["named_entity_cues"] if c.lower() in combined_l), None)
    checks["named_entity"] = named
    action = next((v for v in comp["action_verbs"] if v.lower() in combined_l), None)
    checks["action"] = action
    detail = None
    for pattern in _compile_patterns(comp["detail_patterns"]):
        m = pattern.search(combined)
        if m:
            detail = m.group(0).strip()
            break
    checks["detail"] = detail

    satisfied = sum(1 for v in checks.values() if v)
    if satisfied >= 3:
        q = Decimal("1")
    elif satisfied == 2:
        q = Decimal("0.5")
    else:
        q = Decimal("0")
    return q, checks


def compute_freshness(time_result: TimeResult, as_of: datetime,
                      scoring_cfg: dict) -> tuple[Decimal, str]:
    t1 = Decimal(str(scoring_cfg["freshness"]["tier1_hours"]))
    t2 = Decimal(str(scoring_cfg["freshness"]["tier2_hours"]))
    published = time_result.published if time_result else None
    if published is None:
        return Decimal("0"), "时间不可用，F=0"
    delta_h = Decimal(str((as_of - published).total_seconds())) / Decimal(3600)
    if delta_h < 0:
        # defensive: future_publish should already be flagged upstream
        return Decimal("0"), "发布时间晚于基准，F=0"
    if delta_h <= t1:
        return Decimal("1"), f"距发布{delta_h:.2f}小时（≤{t1}小时），F=1"
    if delta_h <= t2:
        return Decimal("0.5"), f"距发布{delta_h:.2f}小时（{t1}–{t2}小时），F=0.5"
    return Decimal("0"), f"距发布{delta_h:.2f}小时（>{t2}小时），F=0"


def compute_factors(*, title: str, content: str, section: str, text: str,
                    time_result: TimeResult, as_of: datetime, cfg) -> Factors:
    scoring_cfg = cfg.scoring

    i_str, i_evidence = scope_impact(text, section, cfg)
    i = Decimal(i_str) if i_str is not None else Decimal("0")

    q, q_checks = compute_completeness(title, content, scoring_cfg)

    f, f_evidence = compute_freshness(time_result, as_of, scoring_cfg)

    weights = scoring_cfg["weights"]
    w_i = Decimal(str(weights["impact"]))
    w_q = Decimal(str(weights["completeness"]))
    w_f = Decimal(str(weights["freshness"]))
    weighted = w_i * i + w_q * q + w_f * f
    score = round_half_up(weighted, 2)

    q_desc = "、".join(
        name for name, ok in (("具名主体", q_checks.get("named_entity")),
                              ("明确行动", q_checks.get("action")),
                              ("可核对细节", q_checks.get("detail"))) if ok)
    if not q_desc:
        q_desc = "三项检查均未满足"
    evidence = {
        "i": i_evidence,
        "q": f"{q_desc}（{len([v for v in q_checks.values() if v])}/3 项）",
        "f": f_evidence,
        "weights": f"I×{w_i}+Q×{w_q}+F×{w_f}",
    }
    return Factors(i=i, q=q, f=f, score=score, evidence=evidence, q_checks=q_checks)
