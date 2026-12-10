#!/usr/bin/env python3
"""Glossary / Deep Research domain alignment guards (avoid cross-industry bleed)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

_INSURANCE_MARKERS = (
    "保险",
    "医保",
    "理赔",
    "核保",
    "免赔",
    "等待期",
    "既往症",
    "商业健康",
    "基本医疗保险",
    "health_insurance",
    "insurance_customer",
)

_FINANCE_SETTLEMENT_MARKERS = (
    "贷款",
    "结清",
    "还款",
    "借据",
    "违约金",
    "消费金融",
    "提前还",
    "提前结清",
    "足额",
    "电子协议",
)


def _blob(*parts: Any) -> str:
    return " ".join(str(p or "").strip() for p in parts if str(p or "").strip())


def _count_hits(text: str, markers: tuple[str, ...]) -> int:
    low = str(text or "").lower()
    return sum(1 for m in markers if m.lower() in low)


def business_expects_finance_settlement(*parts: Any) -> bool:
    blob = _blob(*parts)
    return _count_hits(blob, _FINANCE_SETTLEMENT_MARKERS) >= 1


def text_looks_insurance_domain(text: str) -> bool:
    return _count_hits(text, _INSURANCE_MARKERS) >= 2


def text_looks_finance_settlement_domain(text: str) -> bool:
    return _count_hits(text, _FINANCE_SETTLEMENT_MARKERS) >= 2


def deep_research_matches_business(
    dr_text: str,
    *,
    business_desc: str = "",
    business_scenario: str = "",
    industry: str = "",
) -> bool:
    """True when prefetched DR is plausibly on-topic for the current business."""
    dr = str(dr_text or "").strip()
    if not dr:
        return True
    biz = _blob(business_desc, business_scenario, industry)
    if business_expects_finance_settlement(biz):
        if text_looks_insurance_domain(dr) and not text_looks_finance_settlement_domain(dr):
            return False
    if text_looks_insurance_domain(biz) and text_looks_finance_settlement_domain(dr):
        return False
    return True


def glossary_terms_match_business(
    glossary_payload: Any,
    *,
    business_desc: str = "",
    business_scenario: str = "",
    industry: str = "",
) -> bool:
    """False when terms are clearly from another industry (e.g. insurance glossary for loan settlement)."""
    if isinstance(glossary_payload, list):
        terms = glossary_payload
        remark = ""
        agent_id = ""
    elif isinstance(glossary_payload, dict):
        terms = glossary_payload.get("terms") or []
        remark = str(glossary_payload.get("remark") or "")
        agent_id = str(glossary_payload.get("agent_id") or "")
    else:
        return False
    if not isinstance(terms, list) or not terms:
        return False

    term_blob = remark + " " + agent_id
    for t in terms:
        if not isinstance(t, dict):
            continue
        term_blob += " " + str(t.get("name") or "") + " " + str(t.get("description") or "")
        for s in t.get("synonyms") or []:
            term_blob += " " + str(s)

    biz = _blob(business_desc, business_scenario, industry)
    if business_expects_finance_settlement(biz):
        if text_looks_insurance_domain(term_blob) and not text_looks_finance_settlement_domain(term_blob):
            return False
        if "health_insurance" in agent_id.lower():
            return False
    return True


def coerce_glossary_for_business(
    glossary_payload: Any,
    *,
    business_desc: str = "",
    business_scenario: str = "",
    industry: str = "",
    use_case: str = "",
    agent_id: str = "",
    language: str = "zh-CN",
) -> Dict[str, Any]:
    """保留 LLM/DR 产出的 glossary；跨域时仅打标告警，不再注入行业模板。"""
    if isinstance(glossary_payload, dict):
        out = dict(glossary_payload)
    elif isinstance(glossary_payload, list):
        out = {"terms": glossary_payload}
    else:
        out = {"terms": []}
    if agent_id and not out.get("agent_id"):
        out["agent_id"] = agent_id
    if not glossary_terms_match_business(
        out,
        business_desc=business_desc,
        business_scenario=business_scenario,
        industry=industry,
    ):
        out["domain_guard_warning"] = (
            "glossary terms may not match current business domain; "
            "re-run GlossaryAgent/DeepResearch instead of template replacement"
        )
    return out
