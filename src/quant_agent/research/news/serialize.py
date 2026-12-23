"""Item serialization per the handover §6 contract.

Field order is fixed (13 keys, conclusion last); ``reasoning`` is written
BEFORE score/section and always cites the evidence, the classification rule,
the three factor values and any anomaly handling. ``conclusion`` is generated
from the same final fields, so the block can never be inconsistent.
"""
from __future__ import annotations

from .scoring import Factors

_FIELD_ORDER = (
    "article_id", "source", "source_url", "timestamp", "title", "content",
    "rules_version", "as_of", "reasoning", "score", "section", "category",
    "conclusion",
)

_FLAG_EXPLANATIONS_ZH = {
    "date_only": None,          # rendered with the raw value below
    "time_missing": "来源未提供发布时间",
    "time_unparseable": "时间无法解析",
    "timezone_untrusted": "来源时区不可信，无法补全时刻",
    "naive_time_tz_assumed": None,   # rendered with the source timezone below
    "future_publish": "发布时间晚于批次基准，本批按时间不可用处理",
    "title_derived_from_content": "来源无标题字段，标题取自正文导语",
    "source_date_only": None,
}


def render_reasoning(*, classification, factors: Factors, time_result,
                     source_tz: str, content_basis: str) -> str:
    parts: list[str] = []
    rule_desc = "; ".join(classification.evidence) if classification.evidence else "无匹配规则"
    parts.append(f"主事件判据：{rule_desc}，归入“{classification.section}”")
    if classification.tie_broken:
        parts.append(f"并列候选按裁决顺序选中“{classification.section}”")
    parts.append(factors.evidence["i"] + f"，I={factors.i}")
    parts.append(f"信息完整性：{factors.evidence['q']}，Q={factors.q}")
    parts.append(factors.evidence["f"])
    anomalies = []
    flags = time_result.flags if time_result else []
    for flag in flags:
        if flag == "date_only" or flag == "source_date_only":
            anomalies.append(f"来源仅提供日期“{time_result.raw_value}”，已保留原始日期并将发布时间置空")
        elif flag == "naive_time_tz_assumed":
            anomalies.append(f"无偏移时间按来源可信时区{source_tz}补全")
        else:
            zh = _FLAG_EXPLANATIONS_ZH.get(flag)
            if zh:
                anomalies.append(zh)
    if content_basis == "list_summary":
        anomalies.append("正文来自来源列表摘要而非详情页")
    if anomalies:
        parts.append("异常处理：" + "；".join(anomalies))
    else:
        parts.append("无异常")
    return "。".join(parts) + "。"


def render_conclusion(*, section: str, score: float, category: str) -> str:
    return f"归入{section}，评分{score:.2f}，类别为{category}。"


def build_item(*, article_id: str, source_display: str, url: str | None,
               timestamp_text: str | None, title: str, content: str,
               rules_version: str, as_of_text: str, reasoning: str,
               score: float, section: str, category: str) -> dict:
    item = {
        "article_id": article_id,
        "source": source_display,
        "source_url": url,
        "timestamp": timestamp_text,
        "title": title,
        "content": content,
        "rules_version": rules_version,
        "as_of": as_of_text,
        "reasoning": reasoning,
        "score": score,
        "section": section,
        "category": category,
        "conclusion": render_conclusion(section=section, score=score, category=category),
    }
    assert tuple(item.keys()) == _FIELD_ORDER, "serialization contract violated"
    return item


def sort_items(items: list[dict]) -> list[dict]:
    """timestamp desc, null timestamps last, ties by article_id asc."""
    def key(item: dict):
        ts = item.get("timestamp")
        if ts is None:
            return (1, 0, item["article_id"])
        from datetime import datetime
        epoch = datetime.fromisoformat(ts).timestamp()
        return (0, -epoch, item["article_id"])
    return sorted(items, key=key)
