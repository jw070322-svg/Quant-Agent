"""Section classification and impact-scope (I factor) determination.

Procedure per handover §3: first identify "who did what to whom" via the
configured ordered rules (title cues verified against the body), then fall
back to a named-company structural detector, then to section signal scoring,
then tie-break order, then the fallback section. Articles with no relevance
cue, named company or gov actor at all are off-topic and produce no item.
Every classification records the matched rule id and the concrete cue strings
so the reasoning stays reproducible.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class Classification:
    section: str
    evidence: list[str] = field(default_factory=list)   # e.g. ["R2-industry-policy:办法", ...]
    tie_broken: bool = False
    in_scope: bool = True


class OffTopic(ValueError):
    """Article is not in the government/financial scope — no item is produced."""


_COMPANY_SUFFIX_RE = re.compile(
    r"[\u4e00-\u9fffA-Za-z0-9]{1,20}(?:股份有限公司|有限公司|有限责任公司|集团|公司|控股|银行|证券|基金|保险|交易所)"
    r"|\b[A-Z][A-Za-z0-9]*\s+(?:Inc|Corp|Ltd|Co|Company|Group|Bank|Rail|Holdings|LLC)\b\.?"
)
_COMPANY_VERB_RE = re.compile(
    r"业绩|财报|年报|季报|发债|融资|增发|回购|并购|收购|中标|投产|开设|开通|推出|签约|增持|减持|营收|净利润|营业收|招股|上市|分红|股权激励|高管|董事会"
    r"|\b(?:earnings|opens|opened|launches|launched|acquires?|merger|acquisition|plans?|announces?|reports?)\b",
    re.I,
)
_GOV_ACTOR_RE = re.compile(
    r"(?:[\u4e00-\u9fff]{1,10}(?:部|委员会|部委|局|署|办公厅|国务院|省政府|市政府|人民政府|主管部门|央行|人民银行))|(?:财政部|发改委|证监会|央行)"
)


def _any_hit(cues: list[str], text: str) -> list[str]:
    return [c for c in cues if c and c in text]


def _regex_hit(pattern: re.Pattern, text: str) -> str | None:
    m = pattern.search(text)
    return m.group(0).strip() if m else None


def classify(title: str, content: str, cfg) -> Classification:
    cls_cfg = cfg.classification
    combined = f"{title}\n{content}"

    # structural detectors (work for zh and en)
    company = _regex_hit(_COMPANY_SUFFIX_RE, title) or _regex_hit(_COMPANY_SUFFIX_RE, content)
    gov_actor = _regex_hit(_GOV_ACTOR_RE, title) or _regex_hit(_GOV_ACTOR_RE, content)

    # 1. relevance floor: no cue, no named company, no gov actor → off-topic
    #    (off-topic articles are filtered out; no placeholder item is produced)
    relevance = _any_hit(cls_cfg.get("relevance_cues", []), combined)
    if not relevance and not company and not gov_actor:
        raise OffTopic("no government/financial relevance cue in title+content")

    evidence: list[str] = []

    # 2. ordered rules: title cue hit AND body confirmation
    for rule in cls_cfg.get("rules", []):
        title_hits = _any_hit(rule.get("title_any", []), title)
        if not title_hits:
            continue
        body_hits = _any_hit(rule.get("body_any", []), content)
        if not body_hits:
            continue
        evidence.append(f"{rule['rule_id']}:{title_hits[0]}+{body_hits[0]}")
        return Classification(section=rule["when_section"], evidence=evidence)

    # 3. company fallback: named single company with a corporate action in the
    #    title, unless the text carries an economy/market-wide scope cue
    if company and _regex_hit(_COMPANY_VERB_RE, title) and not _any_hit(
            cls_cfg.get("scope_tiers", {}).get("1.0", []), combined):
        evidence.append(f"company-news:{company}")
        return Classification(section="企业新闻", evidence=evidence)

    # 4. signal scoring fallback: title hit = 2, body hit = 1
    scores: dict[str, tuple[int, list[str]]] = {}
    for s in cfg.sections:
        th = _any_hit(s.title_signals, title)
        bh = _any_hit(s.body_signals, content)
        if s.fallback or (not th and len(bh) < 2):
            continue
        scores[s.name] = (2 * len(th) + len(bh), th + bh)
    if scores:
        best = max(scores.values(), key=lambda t: t[0])[0]
        candidates = sorted(name for name, (sc, _) in scores.items() if sc == best)
        tie_broken = len(candidates) > 1
        if tie_broken:
            winner = next((n for n in cfg.tie_break_order if n in candidates),
                          candidates[0])
        else:
            winner = candidates[0]
        evidence.append(f"signals:{'+'.join(scores[winner][1][:3])}")
        if tie_broken:
            evidence.append(f"tie_break:{winner}")
        return Classification(section=winner, evidence=evidence, tie_broken=tie_broken)

    # 5. in scope but no section matched → fallback section
    fallback = cfg.fallback_section()
    evidence.append("relevance:" + (relevance[0] if relevance else "structural"))
    return Classification(section=fallback, evidence=evidence)


def scope_impact(text: str, section: str, cfg) -> tuple[str | None, str]:
    """Impact scope I: explicit tier cues first, then the section default,
    then None (unverifiable → 0). Returns (decimal-string, evidence)."""
    cls_cfg = cfg.classification
    for tier in ("1.0", "0.5", "0.25"):
        hits = _any_hit(cls_cfg.get("scope_tiers", {}).get(tier, []), text)
        if hits:
            return tier, f"显式范围词“{hits[0]}”"
    default = cls_cfg.get("scope_defaults", {}).get(section)
    if default is not None:
        if str(default) == "0":
            return None, "范围无法核实（无范围证据）"
        return str(default), f"由板块“{section}”判据推断"
    return None, "范围无法核实（无范围证据）"
