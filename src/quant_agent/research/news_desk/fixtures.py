"""The desk's explicit, synthetic source catalog and replay adapter."""
from dataclasses import replace
from datetime import datetime, timedelta
import json

from ...config import PROJECT_ROOT
from ..news.adapters import run_adapter, SourceFetchError
from ..news.cleaning import ContentRejected
from ..news.classify import OffTopic
from ..news.config import SourceCfg, load_news_config
from ..news.http import FixtureTransport
from ..news.pipeline import process_raw_item

AS_OF = datetime.fromisoformat("2026-06-15T12:00:00+08:00")
FIXTURES = PROJECT_ROOT / "tests" / "fixtures" / "news"
SOURCES = {
    "demo-gov": {"name": "Demo Policy Office", "region": "China", "language": "zh"},
    "demo-fin": {"name": "Demo Financial Wire", "region": "Unspecified", "language": "en"},
}
ADAPTERS = {
    "demo-gov": SourceCfg(
        "demo-gov", SOURCES["demo-gov"]["name"], "gov_policy", "https://demo-gov.example/api",
        {"t": "zhengcelibrary_gw"}, "Asia/Shanghai", True, "zh", True, True,
        ['id="UCAP-CONTENT"'], ["demo-gov.example"], 0,
    ),
    "demo-fin": SourceCfg(
        "demo-fin", SOURCES["demo-fin"]["name"], "sina_7x24", "https://demo-fin.example/feed",
        {"zhibo_id": "demo"}, "Asia/Shanghai", True, "en", True, False, min_interval_s=0,
    ),
}
BLOCKS = {
    "global": "Global News",
    "macro": "Macro & Central Banks",
    "government": "Government & Regulation",
    "markets": "Markets & Capital",
    "industry": "Industry & Supply Chains",
    "companies": "Companies",
    "queue": "Research Queue",
    "saved": "Saved & Read",
}
SECTIONS = {
    "宏观政策": ("macro", "government"),
    "产业政策": ("industry", "government"),
    "资本市场": ("markets",),
    "企业新闻": ("companies",),
}


def collect(selected):
    if not isinstance(selected, list) or any(not isinstance(s, str) or s not in SOURCES for s in selected):
        raise ValueError("Select known fixture sources.")
    if not selected:
        return [], {}
    config = load_news_config()
    config = replace(config, run={**config.run, "page_size": 20, "max_pages_per_source": 2})
    mapping = json.loads((FIXTURES / "index.json").read_text(encoding="utf-8"))
    payloads = {url: (FIXTURES / name).read_bytes() for url, name in mapping.items()}
    url = "https://demo-fin.example/feed?zhibo_id=demo&page=1"
    fixture = json.loads(payloads[url])
    fixture["result"]["data"]["feed"]["list"].append({
        "id": 80, "create_time": "2026-06-14 08:30:00",
        "rich_text": "【Example Rail company announces depot expansion】Example Rail company plans to open a second depot and add 20 service bays. The company announced it on June 14.",
        "docurl": "https://demo-fin.example/news/80",
    })
    payloads[url] = json.dumps(fixture, ensure_ascii=False).encode("utf-8")
    transport = FixtureTransport(payloads)
    articles, statuses = {}, {}
    for source_id in dict.fromkeys(selected):
        source = ADAPTERS[source_id]
        try:
            outcome = run_adapter(source, transport, AS_OF - timedelta(hours=48), run_cfg=config.run)
        except SourceFetchError:
            statuses[source_id] = {"status": "failed", "accepted": 0, "rejected": 0}
            continue
        accepted, rejected = set(), 0
        for raw in outcome.items:
            try:
                item = process_raw_item(raw, source, config, AS_OF)
            except (ContentRejected, OffTopic):
                rejected += 1
                continue
            classification, factors = item.classification, item.factors
            accepted.add(item.article_id)
            articles[item.article_id] = {
                "article_id": item.article_id, "source_id": source_id, "title": item.title,
                "content": item.content, "url": raw.url, "content_hash": item.content_hash,
                "published": item.time_result.published.timestamp() if item.time_result.published else None,
                "raw_time": item.time_result.raw_value, "time_flags": item.time_result.flags,
                "section": classification.section, "blocks": SECTIONS.get(classification.section, ()),
                "score": float(factors.score), "rules_version": config.rules_version,
                "score_as_of": AS_OF.timestamp(), "rules_fingerprint": config.fingerprint,
                "factors": {"impact": str(factors.i), "completeness": str(factors.q),
                            "freshness": str(factors.f), "evidence": factors.evidence},
            }
        statuses[source_id] = {"status": "ok", "accepted": len(accepted), "rejected": rejected}
    return list(articles.values()), statuses
