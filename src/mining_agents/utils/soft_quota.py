#!/usr/bin/env python3
"""
soft_quota.py
文件格式: Python 源码

软阈值 + 价值兜底工具：
- 统一文本打分（业务价值、风险价值、可判定性、非重复性）
- 按 target/soft_cap 裁剪
- 允许少量高价值条目兜底保留
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple
import re


DEFAULT_SOFT_QUOTA_POLICY: Dict[str, Any] = {
    "enabled": False,
    "minimum_score_threshold": 60,
    "backstop_score_threshold": 75,
    "global_soft_overflow_ratio": 0.10,
}


def _ensure_non_empty_list(v: Any) -> bool:
    return isinstance(v, list) and any(str(x).strip() for x in v)


def _norm_text(text: str) -> str:
    s = (text or "").strip().lower()
    s = re.sub(r"\s+", " ", s)
    return s


def _flatten_text(item: Dict[str, Any]) -> str:
    parts = [
        str(item.get("guideline_id", "")),
        str(item.get("observation_id", "")),
        str(item.get("canned_response_id", "")),
        str(item.get("source_sop_id", "")),
        str(item.get("source_node_id", "")),
        str(item.get("node_name", "")),
        str(item.get("scene_description", "")),
        str(item.get("condition", "")),
        str(item.get("action", "")),
        str(item.get("instruction", "")),
        str(item.get("content", "")),
        " ".join([str(x) for x in (item.get("bind_guideline_ids") or [])]),
        " ".join([str(x) for x in (item.get("bind_observation_ids") or [])]),
        " ".join([str(x) for x in (item.get("bind_canned_response_ids") or [])]),
        " ".join([str(x) for x in (item.get("dependencies") or [])]),
    ]
    return " ".join([p for p in parts if p]).strip()


def _score_item(item: Dict[str, Any], seen_signatures: set[str]) -> Dict[str, Any]:
    text = _flatten_text(item)
    norm = _norm_text(text)
    tags: List[str] = []

    biz_keywords = (
        "受理",
        "办理",
        "确认",
        "校验",
        "核查",
        "状态",
        "进度",
        "结果",
        "回执",
        "条件",
        "规则",
        "限制",
        "路径",
        "材料",
        "金额",
        "费用",
        "明细",
        "商品",
        "库存",
        "价格",
        "订单",
        "下单",
        "支付",
        "配送",
        "退换",
    )
    risk_keywords = (
        "合规",
        "监管",
        "披露",
        "风险",
        "核验",
        "授权",
        "转人工",
        "投诉",
        "争议",
        "欺诈",
    )
    trigger_keywords = (
        "当",
        "若",
        "如果",
        "检测到",
        "用户",
        "系统",
        "状态",
        "超时",
        "失败",
        "成功",
    )
    vague_keywords = ("必要时", "视情况", "酌情", "尽量", "可考虑", "一般来说", "通常")

    biz_hits = sum(1 for k in biz_keywords if k in text)
    risk_hits = sum(1 for k in risk_keywords if k in text)
    trigger_hits = sum(1 for k in trigger_keywords if k in text)
    vague_hits = sum(1 for k in vague_keywords if k in text)

    if any(k in text for k in ("合规", "监管", "披露", "风险提示")):
        tags.append("compliance")
    if any(k in text for k in ("核验", "授权", "身份")):
        tags.append("identity")
    if any(k in text for k in ("转人工", "投诉", "争议")):
        tags.append("handoff")
    if any(k in text for k in ("条件", "规则", "限制", "受理", "状态", "进度")):
        tags.append("eligibility")

    biz = min(40, 10 + biz_hits * 6)
    risk = min(30, risk_hits * 6)
    determinism = min(20, 5 + trigger_hits * 4)
    if vague_hits > 0:
        determinism = max(0, determinism - 8)
    novelty = 10
    if norm in seen_signatures:
        novelty = 0
    elif len(norm) < 12:
        novelty = 4

    relation_bonus = 0
    if str(item.get("evidence", "")).strip():
        relation_bonus += 12
    if str(item.get("description", "")).strip():
        relation_bonus += 6
    if str(item.get("condition", "")).strip() and str(item.get("action", "")).strip():
        relation_bonus += 10
    if str(item.get("source_sop_id", "")).strip():
        relation_bonus += 4
    if str(item.get("source_node_id", "")).strip():
        relation_bonus += 3
    if _ensure_non_empty_list(item.get("bind_guideline_ids")):
        relation_bonus += 3
    if _ensure_non_empty_list(item.get("bind_observation_ids")) or _ensure_non_empty_list(item.get("dependencies")):
        relation_bonus += 3
    if _ensure_non_empty_list(item.get("bind_canned_response_ids")):
        relation_bonus += 2
    relation_bonus = min(30, relation_bonus)

    total = max(0, min(100, biz + risk + determinism + novelty + relation_bonus))
    seen_signatures.add(norm)
    return {
        "total": total,
        "biz": biz,
        "risk": risk,
        "determinism": determinism,
        "novelty": novelty,
        "relation_bonus": relation_bonus,
        "tags": tags,
        "signature": norm,
    }


def is_backstop_candidate(item: Dict[str, Any], score_detail: Dict[str, Any]) -> Tuple[bool, str]:
    tags = set(score_detail.get("tags", []))
    if "compliance" in tags:
        return True, "high_risk_compliance"
    if "identity" in tags:
        return True, "critical_identity_guard"
    if "handoff" in tags:
        return True, "high_risk_handoff"
    if "eligibility" in tags and score_detail.get("risk", 0) >= 12:
        return True, "critical_path_guard"
    return False, ""


def get_quota_config(soft_quota_policy: Dict[str, Any], key: str) -> Dict[str, Any]:
    base = dict(DEFAULT_SOFT_QUOTA_POLICY)
    base.update(soft_quota_policy or {})
    quota = dict(base.get(key, {}) or {})
    min_score = quota.get("min_score", base.get("minimum_score_threshold", 60))
    backstop_score = quota.get("backstop_score", base.get("backstop_score_threshold", 75))
    return {
        "enabled": bool(base.get("enabled", False)),
        "target": int(quota.get("target", 0) or 0),
        "soft_cap": int(quota.get("soft_cap", 0) or 0),
        "max_backstop": int(quota.get("max_backstop", 0) or 0),
        "minimum_keep": int(quota.get("minimum_keep", 0) or 0),
        "min_score": int(min_score or 60),
        "backstop_score": int(backstop_score or 75),
    }


def apply_soft_cap_with_backstop(
    items: List[Dict[str, Any]],
    quota_config: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    if not items:
        return [], {
            "enabled": bool(quota_config.get("enabled", False)),
            "input_count": 0,
            "selected_count": 0,
            "backstop_kept": 0,
        }

    enabled = bool(quota_config.get("enabled", False))
    target = int(quota_config.get("target", 0) or 0)
    soft_cap = int(quota_config.get("soft_cap", 0) or 0)
    max_backstop = int(quota_config.get("max_backstop", 0) or 0)
    minimum_keep = int(quota_config.get("minimum_keep", 0) or 0)
    min_score = int(quota_config.get("min_score", 60) or 60)
    backstop_score = int(quota_config.get("backstop_score", 75) or 75)

    if not enabled or target <= 0 or soft_cap <= 0:
        return list(items), {
            "enabled": enabled,
            "input_count": len(items),
            "selected_count": len(items),
            "target": target,
            "soft_cap": soft_cap,
            "backstop_kept": 0,
        }

    seen_signatures: set[str] = set()
    scored: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    all_scored: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    dropped_low_score = 0
    for item in items:
        score = _score_item(item, seen_signatures)
        all_scored.append((item, score))
        if score["total"] < min_score:
            dropped_low_score += 1
            continue
        scored.append((item, score))

    scored.sort(key=lambda x: x[1]["total"], reverse=True)
    selected = scored[:target]
    remaining = scored[target:]

    backstop_kept = 0
    for item, score in remaining:
        if len(selected) >= soft_cap:
            break
        if backstop_kept >= max_backstop:
            break
        ok, reason = is_backstop_candidate(item, score)
        if not ok:
            continue
        if score["total"] < backstop_score:
            continue
        cloned = dict(item)
        cloned["keep_mode"] = "backstop"
        cloned["keep_reason"] = reason
        selected.append((cloned, score))
        backstop_kept += 1

    result = [item for item, _ in selected]
    if minimum_keep > 0 and len(result) < minimum_keep:
        # 最小保留兜底：在排序结果中补齐到 minimum_keep（不突破 soft_cap）。
        ranked_all: List[Tuple[Dict[str, Any], Dict[str, Any]]] = sorted(
            all_scored,
            key=lambda pair: pair[1]["total"],
            reverse=True,
        )
        selected_ids = {id(x) for x, _ in selected}
        for item, score in ranked_all:
            if len(result) >= minimum_keep or len(result) >= soft_cap:
                break
            if id(item) in selected_ids:
                continue
            cloned = dict(item)
            cloned["keep_mode"] = "backstop"
            cloned["keep_reason"] = "minimum_keep_guard"
            selected.append((cloned, score))
            result.append(cloned)
            selected_ids.add(id(item))

    return result, {
        "enabled": enabled,
        "input_count": len(items),
        "scored_count": len(scored),
        "dropped_low_score": dropped_low_score,
        "selected_count": len(result),
        "target": target,
        "soft_cap": soft_cap,
        "minimum_keep": minimum_keep,
        "backstop_kept": backstop_kept,
    }
