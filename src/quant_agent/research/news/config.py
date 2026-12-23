"""News module configuration loading and validation.

All validation happens BEFORE any fetch or write: a broken config must fail
fast with exit code 1 and an empty stdout array (handover §5). Weights are
parsed as Decimal so the sum-to-1 check is exact (no binary float drift).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from ...config import PROJECT_ROOT

FALLBACK_SECTION = "其他研究"


class NewsConfigError(ValueError):
    """Raised for invalid news module configuration (before any IO)."""


@dataclass
class SourceCfg:
    source_id: str
    display_name: str
    adapter: str
    entry: str
    params: dict
    timezone: str
    timezone_trusted: bool
    language: str
    enabled: bool
    fetch_detail: bool
    detail_content_selectors: list[str] = field(default_factory=list)
    detail_allowed_hosts: list[str] = field(default_factory=list)
    min_interval_s: float = 2.0


@dataclass
class SectionCfg:
    name: str
    title_signals: list[str]
    body_signals: list[str]
    fallback: bool = False


@dataclass
class NewsConfig:
    path: Path
    rules_version: str
    category: str
    default_timezone: str
    run: dict
    sections: list[SectionCfg]
    tie_break_order: list[str]
    classification: dict
    scoring: dict
    sources: list[SourceCfg]
    fingerprint: str

    def section_names(self) -> list[str]:
        return [s.name for s in self.sections]

    def fallback_section(self) -> str:
        for s in self.sections:
            if s.fallback:
                return s.name
        return FALLBACK_SECTION

    def source(self, source_id: str) -> SourceCfg:
        for s in self.sources:
            if s.source_id == source_id:
                return s
        raise NewsConfigError(f"unknown source_id '{source_id}'")

    def db_path(self) -> Path:
        p = Path(self.run["storage_db"])
        return p if p.is_absolute() else PROJECT_ROOT / p

    def lock_path(self) -> Path:
        p = Path(self.run["lock_file"])
        return p if p.is_absolute() else PROJECT_ROOT / p

    def run_log_dir(self) -> Path:
        p = Path(self.run["run_log_dir"])
        return p if p.is_absolute() else PROJECT_ROOT / p


def _require(cond, msg: str) -> None:
    if not cond:
        raise NewsConfigError(msg)


def _decimal(value, what: str) -> Decimal:
    try:
        d = Decimal(str(value))
    except InvalidOperation as exc:
        raise NewsConfigError(f"{what}: not a decimal number: {value!r}") from exc
    _require(d.is_finite(), f"{what}: must be finite, got {value!r}")
    return d


def _resolve_tz(name: str) -> None:
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise NewsConfigError(f"unresolvable timezone '{name}'") from exc


def _load_sections(raw, tie_break: list[str]) -> list[SectionCfg]:
    _require(isinstance(raw, list) and raw, "sections: must be a non-empty list")
    out: list[SectionCfg] = []
    for item in raw:
        _require(isinstance(item, dict) and "name" in item, f"section entry missing name: {item!r}")
        out.append(SectionCfg(
            name=str(item["name"]),
            title_signals=[str(x) for x in item.get("title_signals", [])],
            body_signals=[str(x) for x in item.get("body_signals", [])],
            fallback=bool(item.get("fallback", False)),
        ))
    names = [s.name for s in out]
    _require(len(names) == len(set(names)), f"duplicate section names: {names}")
    for s in tie_break:
        _require(s in names, f"tie_break_order entry '{s}' is not a defined section")
    _require(any(s.fallback for s in out), "no fallback section defined (need one, e.g. 其他研究)")
    return out


def _load_scoring(raw: dict, section_names: list[str]) -> dict:
    _require(isinstance(raw, dict), "scoring: must be a mapping")
    w = raw.get("weights")
    _require(isinstance(w, dict), "scoring.weights: must be a mapping")
    keys = {"impact", "completeness", "freshness"}
    _require(set(w) == keys, f"scoring.weights must have exactly keys {sorted(keys)}")
    decs = {k: _decimal(v, f"scoring.weights.{k}") for k, v in w.items()}
    for k, d in decs.items():
        _require(d >= 0, f"scoring.weights.{k}: must be non-negative")
    total = sum(decs.values(), Decimal(0))
    _require(total == Decimal(1),
             f"scoring.weights must sum to exactly 1, got {total}")
    comp = raw.get("completeness", {})
    _require(isinstance(comp, dict) and comp.get("named_entity_cues")
             and comp.get("action_verbs") and comp.get("detail_patterns"),
             "scoring.completeness: needs named_entity_cues, action_verbs, detail_patterns")
    fr = raw.get("freshness", {})
    _require(isinstance(fr, dict) and "tier1_hours" in fr and "tier2_hours" in fr,
             "scoring.freshness: needs tier1_hours and tier2_hours")
    _require(0 < Decimal(str(fr["tier1_hours"])) < Decimal(str(fr["tier2_hours"])),
             "scoring.freshness: require 0 < tier1_hours < tier2_hours")
    cls = raw.get("scope_defaults", {})
    for name, val in cls.items():
        _require(name in section_names, f"scoring.scope_defaults: unknown section '{name}'")
        _decimal(val, f"scoring.scope_defaults.{name}")
    tiers = raw.get("scope_tiers", {})
    _require(set(tiers) <= {"1.0", "0.5", "0.25", "0"},
             "scoring.scope_tiers keys must be within 1.0/0.5/0.25/0")
    return raw


def _load_sources(raw) -> list[SourceCfg]:
    _require(isinstance(raw, list) and raw, "sources: must be a non-empty list")
    out: list[SourceCfg] = []
    seen: set[str] = set()
    for item in raw:
        _require(isinstance(item, dict), f"source entry must be a mapping: {item!r}")
        for k in ("source_id", "display_name", "adapter", "entry", "timezone", "language"):
            _require(k in item, f"source entry missing required key '{k}': {item.get('source_id')!r}")
        sid = str(item["source_id"])
        _require(sid and ":" not in sid,
                 f"source_id '{sid}' must be non-empty and must not contain ':' (used in article_id)")
        _require(sid not in seen, f"duplicate source_id '{sid}'")
        seen.add(sid)
        _require(item["adapter"] in ("gov_policy", "sina_7x24", "rss"),
                 f"source '{sid}': unknown adapter '{item['adapter']}'")
        _resolve_tz(str(item["timezone"]))
        out.append(SourceCfg(
            source_id=sid,
            display_name=str(item["display_name"]),
            adapter=str(item["adapter"]),
            entry=str(item["entry"]),
            params=dict(item.get("params", {})),
            timezone=str(item["timezone"]),
            timezone_trusted=bool(item.get("timezone_trusted", False)),
            language=str(item["language"]),
            enabled=bool(item.get("enabled", False)),
            fetch_detail=bool(item.get("fetch_detail", False)),
            detail_content_selectors=[str(x) for x in item.get("detail_content_selectors", [])],
            detail_allowed_hosts=[str(x) for x in item.get("detail_allowed_hosts", [])],
            min_interval_s=float(item.get("min_interval_s", 2.0)),
        ))
    enabled = [s.source_id for s in out if s.enabled]
    _require(enabled, "no enabled sources")
    return out


def load_news_config(path: str | Path | None = None) -> NewsConfig:
    p = Path(path) if path else PROJECT_ROOT / "configs" / "research" / "news.yaml"
    if not p.exists():
        raise NewsConfigError(f"news config not found: {p}")
    with open(p, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    _require(isinstance(raw, dict), f"news config must be a mapping: {p}")

    for k in ("rules_version", "category", "default_timezone", "run", "sections",
              "classification", "scoring", "sources"):
        _require(k in raw, f"news config missing required key '{k}'")
    _require(str(raw["category"]) == "research",
             f"category must be 'research', got {raw['category']!r}")
    _require(isinstance(raw["rules_version"], str) and raw["rules_version"].strip(),
             "rules_version must be a non-empty string")
    _resolve_tz(str(raw["default_timezone"]))
    _require(isinstance(raw["run"], dict), "run: must be a mapping")
    run = raw["run"]
    for k in ("storage_db", "lock_file", "run_log_dir", "overlap_hours",
              "max_pages_per_source", "page_size", "min_interval_s",
              "request_timeout_s", "max_retries", "lock_stale_seconds"):
        _require(k in run, f"run: missing required key '{k}'")
    _require(Decimal(str(run["overlap_hours"])) > 0, "run.overlap_hours must be positive")
    _require(int(run["max_pages_per_source"]) >= 1, "run.max_pages_per_source must be >= 1")

    tie_break = [str(x) for x in raw.get("tie_break_order", [])]
    sections = _load_sections(raw["sections"], tie_break)
    names = [s.name for s in sections]
    cls = raw["classification"]
    _require(isinstance(cls, dict), "classification: must be a mapping")
    _require(isinstance(cls.get("relevance_cues"), list) and cls["relevance_cues"],
             "classification.relevance_cues must be a non-empty list")
    rules = cls.get("rules", [])
    for r in rules:
        _require(isinstance(r, dict) and "rule_id" in r and "when_section" in r
                 and "title_any" in r and "body_any" in r,
                 f"classification.rules entry invalid: {r!r}")
        _require(r["when_section"] in names,
                 f"rule '{r['rule_id']}': when_section '{r['when_section']}' not defined")
    scoring = _load_scoring(raw["scoring"], names)
    sources = _load_sources(raw["sources"])

    import hashlib
    fp = hashlib.sha256(yaml.safe_dump(raw, sort_keys=True, allow_unicode=True)
                        .encode("utf-8")).hexdigest()[:16]
    return NewsConfig(
        path=p, rules_version=str(raw["rules_version"]), category=str(raw["category"]),
        default_timezone=str(raw["default_timezone"]), run=run,
        sections=sections, tie_break_order=tie_break,
        classification=cls, scoring=scoring, sources=sources, fingerprint=fp,
    )
