#!/usr/bin/env python3
"""Deterministic main SOP semantic enrichment from backbone + business context."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Tuple

from .business_text_utils import (
    cjk_ratio,
    dedupe_business_text,
    is_generic_exit_condition,
    is_placeholder_instruction,
)
from .language_utils import is_english_language


def _short_label(text: str, max_len: int = 48) -> str:
    s = " ".join(str(text or "").split())
    if len(s) <= max_len:
        return s
    return s[: max_len - 1].rstrip() + "…"


def _build_instruction(
    *,
    node_id: str,
    node_key_info: str,
    business_desc: str,
    primary_language: str,
) -> str:
    key = str(node_key_info or "").strip()
    if not key:
        return ""
    bd = _short_label(dedupe_business_text(business_desc), 36)
    lang = str(primary_language or "zh-CN").lower()
    if lang.startswith("zh"):
        prefix = f"【{bd}】" if bd else ""
        return f"{prefix}本节点（{node_id}）须完成：{key}"
    return key


def _build_exit_condition(
    *,
    node_key_info: str,
    instruction: str,
    primary_language: str,
) -> str:
    hint = _short_label(node_key_info or instruction, 56)
    lang = str(primary_language or "zh-CN").lower()
    if lang.startswith("zh"):
        return f"用户已明确确认本步处理完成（{hint}），且满足进入下一主流程节点的条件。"
    return f"User confirmed step completion ({hint}) and criteria met to proceed."


_NODE_HINT_KEYWORDS: Dict[str, List[str]] = {
    "node_001": ["greet", "intent", "unclear", "mix", "问候", "意图", "混杂"],
    "node_002": ["identity", "verif", "order number", "account", "身份", "核验", "验证", "订单号"],
    "node_003": ["product", "consult", "legal", "warranty", "origin", "商品", "咨询", "披露", "保修"],
    "node_004": ["tool", "inventory", "shipping", "delay", "stock", "物流", "库存", "延迟", "缺货", "订单状态"],
    "node_005": ["escalat", "human", "resolv", "complaint", "升级", "人工", "解决"],
    "node_006": ["close", "session", "follow", "survey", "收尾", "结束", "调研"],
}


def _hints_for_node(
    node_id: str,
    node_text: str,
    hints: List[Dict[str, str]],
    *,
    max_snippets: int = 2,
) -> List[str]:
    """Map high-signal clarification answers to main nodes by keyword overlap."""
    if not hints:
        return []
    keys = _NODE_HINT_KEYWORDS.get(node_id, [])
    blob = (node_text or "").lower()
    scored: List[tuple[int, str]] = []
    for item in hints:
        ans = str(item.get("answer") or "").strip()
        if not ans or len(ans) < 12:
            continue
        q = str(item.get("question") or "").strip().lower()
        a_low = ans.lower()
        score = sum(1 for k in keys if k in blob or k in q or k in a_low)
        if score > 0:
            scored.append((score, _short_label(ans, 100)))
    scored.sort(key=lambda x: (-x[0], x[1]))
    out: List[str] = []
    seen: set[str] = set()
    for _, snip in scored:
        if snip in seen:
            continue
        seen.add(snip)
        out.append(snip)
        if len(out) >= max_snippets:
            break
    return out


def _enrich_child_journey_triggers(state: Dict[str, Any], label: str) -> None:
    for cj in state.get("child_journeys") or []:
        if not isinstance(cj, dict):
            continue
        trigger = str(cj.get("trigger") or "")
        if "触发分支场景" not in trigger and "触发边缘场景" not in trigger:
            continue
        jtype = str(cj.get("journey_type") or "branch").lower()
        kind = "分支" if jtype == "branch" else "边缘"
        cj["trigger"] = f"在「{label}」步骤出现需走{kind}流程处理的业务情形"


def enrich_main_sop_business_semantics(
    main_sop: Dict[str, Any],
    *,
    main_backbone: Dict[str, Any],
    business_desc: str = "",
    business_scenario: str = "",
    primary_language: str = "zh-CN",
    clarification_hints: List[Dict[str, str]] | None = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Fill per-state instruction/exit_condition from backbone; never strip existing business text."""
    if not isinstance(main_sop, dict):
        return main_sop, {"enriched": False, "reason": "invalid_main_sop"}

    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    states = [s for s in (out.get("sop_states") or []) if isinstance(s, dict)]
    backbone_nodes = [
        n for n in (main_backbone or {}).get("main_sop_nodes", []) if isinstance(n, dict)
    ]
    by_id = {str(n.get("node_id") or ""): n for n in backbone_nodes}

    biz = dedupe_business_text(business_desc, business_scenario)
    touched = 0
    hints_used = 0

    for st in states:
        sid = str(st.get("state_id") or "").strip()
        bn = by_id.get(sid, {})
        key_info = str(
            bn.get("node_key_info") or bn.get("instruction") or st.get("state_name") or ""
        ).strip()

        # Prefer the shorter display label; never re-inflate state_name from a long seed line.
        bn_name = str(bn.get("node_name") or "").strip()
        cur_name = str(st.get("state_name") or "").strip()
        if bn_name and (not cur_name or len(bn_name) < len(cur_name)):
            st["state_name"] = bn_name

        instruction = str(st.get("instruction") or bn.get("instruction") or "").strip()
        if is_placeholder_instruction(instruction):
            instruction = ""
        lang = str(primary_language or "zh-CN").lower()
        needs_zh_wrap = lang.startswith("zh") and instruction and cjk_ratio(instruction) < 0.25
        if not instruction or needs_zh_wrap:
            instruction = _build_instruction(
                node_id=sid,
                node_key_info=key_info or instruction,
                business_desc=biz,
                primary_language=primary_language,
            )
            touched += 1
        # §24 R2-F3：不再把澄清答案以「（澄清要点：…）」来源标签形式拼进 instruction——
        # 澄清信息的正确路由：流程类由 step3 规划自然吸收为动作描述、规则类经 semantic_routing_map
        # 种子沉淀为 guideline；instruction 只写坐席动作，禁止来源注释（step8 gate 已设检查）。
        st["instruction"] = instruction

        exit_c = str(st.get("exit_condition") or bn.get("exit_condition") or "").strip()
        if is_generic_exit_condition(exit_c):
            st["exit_condition"] = _build_exit_condition(
                node_key_info=key_info,
                instruction=instruction,
                primary_language=primary_language,
            )
            touched += 1
        else:
            st["exit_condition"] = exit_c

        label = _short_label(st.get("state_name") or key_info or sid)
        _enrich_child_journey_triggers(st, label)

    out["sop_states"] = states
    return out, {
        "enriched": True,
        "fields_touched": touched,
        "clarification_hints_used": len(clarification_hints or []),
        "clarification_snippets_applied": hints_used,
    }
