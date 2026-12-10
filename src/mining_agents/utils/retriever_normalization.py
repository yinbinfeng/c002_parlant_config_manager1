#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Retriever 记录归一化：统一 id/title/description/scope 字段。"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple


_SCOPE_ALIASES = {
    "global": "global",
    "agent": "global",
    "agent_global": "global",
    "node": "node",
    "journey": "node",
    "journey_state": "node",
    "state": "node",
}


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _title_from_query_intent(query_intent: str, *, fallback: str) -> str:
    text = _clean_text(query_intent)
    if not text:
        return fallback
    if len(text) <= 32:
        return text
    return text[:31].rstrip("，,;； ") + "…"


def normalize_retriever_record(
    item: dict,
    *,
    primary_language: str = "zh-CN",
    force_scope: Optional[str] = None,
) -> dict:
    """将单条 retriever 规范为统一契约（保留 query_intent / source_node_id 等扩展字段）。"""
    row = dict(item or {})
    rid = _clean_text(row.get("id") or row.get("retriever_id") or row.get("name"))
    if not rid:
        return {}
    row["id"] = rid
    row["retriever_id"] = _clean_text(row.get("retriever_id") or rid)

    query_intent = _clean_text(row.get("query_intent") or row.get("description"))
    title = _clean_text(row.get("title"))
    if not title or title == rid:
        title = _title_from_query_intent(query_intent, fallback=rid)
    row["title"] = title

    description = _clean_text(row.get("description") or query_intent)
    if description:
        row["description"] = description
    if query_intent:
        row["query_intent"] = query_intent

    raw_scope = _clean_text(force_scope or row.get("scope") or "").lower()
    scope = _SCOPE_ALIASES.get(raw_scope, "")
    if not scope:
        if _clean_text(row.get("source_node_id") or row.get("source_journey")):
            scope = "node"
        else:
            scope = "global"
    row["scope"] = scope
    return row


def _retriever_identity(item: dict) -> str:
    return _clean_text(item.get("id") or item.get("retriever_id") or item.get("title"))


def dedupe_retrievers(items: List[dict]) -> List[dict]:
    out: List[dict] = []
    seen: set[str] = set()
    for raw in items:
        if not isinstance(raw, dict):
            continue
        key = _retriever_identity(raw)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(raw)
    return out


def normalize_retriever_list(
    items: List[dict],
    primary_language: str = "zh-CN",
    *,
    force_scope: Optional[str] = None,
) -> List[dict]:
    normalized: List[dict] = []
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        row = normalize_retriever_record(
            raw,
            primary_language=primary_language,
            force_scope=force_scope,
        )
        if row.get("id"):
            normalized.append(row)
    return dedupe_retrievers(normalized)


def build_default_retrievers(primary_language: str) -> List[dict]:
    """Agent 级默认 retriever（无蓝图时的最小兜底，非行业硬编码话术）。"""
    lang = str(primary_language or "zh-CN").strip().lower()
    if lang.startswith("en"):
        rows = [
            {
                "id": "retriever_business_knowledge",
                "title": "Business Knowledge Retriever",
                "description": "Retrieve business FAQs, product explanations, and process facts for the current scenario.",
                "scope": "global",
            },
            {
                "id": "retriever_policy_knowledge",
                "title": "Policy Knowledge Retriever",
                "description": "Retrieve compliance disclosures, approved scripts, and regulatory boundaries.",
                "scope": "global",
            },
        ]
    else:
        rows = [
            {
                "id": "retriever_business_knowledge",
                "title": "业务知识检索器",
                "description": "检索与当前业务场景相关的产品说明、流程要点与客户常见问答。",
                "scope": "global",
            },
            {
                "id": "retriever_policy_knowledge",
                "title": "合规知识检索器",
                "description": "检索合规披露、审批话术边界与监管要求。",
                "scope": "global",
            },
        ]
    return normalize_retriever_list(rows, primary_language, force_scope="global")
