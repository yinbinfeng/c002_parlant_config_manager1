#!/usr/bin/env python3
"""主 journey 权威：何时要子 journey、触发条件由主侧（蓝图）定义，子 journey 消费而非反写。"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_MAX_CHILD_TRIGGER_CHARS = 140
DEFAULT_MULTI_CONDITION_POLICY = "first_only"


def _ensure_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def blueprint_nodes_by_id(blueprint_doc: Dict[str, Any] | None) -> Dict[str, Dict[str, Any]]:
    if not isinstance(blueprint_doc, dict):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for item in _ensure_list(blueprint_doc.get("nodes")):
        if isinstance(item, dict):
            nid = str(item.get("node_id") or "").strip()
            if nid:
                out[nid] = item
    return out


def _authority_cfg_value(cfg: Optional[Dict[str, Any]], key: str, default: Any) -> Any:
    if not isinstance(cfg, dict):
        return default
    return cfg.get(key, default)


def _activation_part_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("condition", "text", "query", "description", "value"):
            inner = value.get(key)
            if isinstance(inner, str) and inner.strip():
                return inner.strip()
    return str(value or "").strip()


def resolve_single_child_activation_condition(
    parts: List[str],
    *,
    multi_condition_policy: str = DEFAULT_MULTI_CONDITION_POLICY,
    max_trigger_chars: int = DEFAULT_MAX_CHILD_TRIGGER_CHARS,
) -> Tuple[str, Dict[str, Any]]:
    """将蓝图多条激活语义收敛为 Parlant 单条 contextual query。"""
    meta: Dict[str, Any] = {
        "policy": str(multi_condition_policy or DEFAULT_MULTI_CONDITION_POLICY),
        "input_count": len(parts),
    }
    cleaned = [_activation_part_text(x) for x in parts]
    cleaned = [x for x in cleaned if x]
    if not cleaned:
        return "", meta

    policy = str(multi_condition_policy or DEFAULT_MULTI_CONDITION_POLICY).strip().lower()
    if policy == "join_semicolon":
        condition = "；".join(cleaned[:3])
        meta["legacy_join_semicolon"] = True
    else:
        condition = cleaned[0]
        if len(cleaned) > 1:
            meta["truncated_extra_count"] = len(cleaned) - 1
            meta["dropped_previews"] = [p[:80] for p in cleaned[1:3]]

    if "；" in condition:
        segments = [s.strip() for s in condition.split("；") if s.strip()]
        if len(segments) > 1:
            condition = segments[0]
            meta["split_inline_semicolon"] = True
            meta["inline_dropped_count"] = len(segments) - 1

    max_len = int(max_trigger_chars or DEFAULT_MAX_CHILD_TRIGGER_CHARS)
    if max_len > 0 and len(condition) > max_len:
        condition = condition[:max_len].rstrip()
        meta["truncated_chars"] = True

    meta["output_len"] = len(condition)
    return condition, meta


def primary_child_activation_from_blueprint_node(
    blueprint_node: Dict[str, Any] | None,
    *,
    journey_type: str = "branch",
    authority_cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[str, List[str]]:
    """从 Step3 蓝图节点取主侧定义的子 journey 激活条件（权威单条 + 示例）。"""
    if not isinstance(blueprint_node, dict):
        return "", []
    key = (
        "branch_activation_conditions"
        if str(journey_type).lower() == "branch"
        else "edge_activation_conditions"
    )
    parts = [
        _activation_part_text(x)
        for x in _ensure_list(blueprint_node.get(key))
    ]
    parts = [x for x in parts if x]
    if not parts:
        legacy = _ensure_list(blueprint_node.get("activation_conditions"))
        parts = [str(x).strip() for x in legacy if str(x).strip()]
    if not parts:
        return "", []
    condition, _ = resolve_single_child_activation_condition(
        parts,
        multi_condition_policy=str(
            _authority_cfg_value(
                authority_cfg,
                "multi_condition_policy",
                DEFAULT_MULTI_CONDITION_POLICY,
            )
        ),
        max_trigger_chars=int(
            _authority_cfg_value(
                authority_cfg,
                "max_trigger_chars",
                DEFAULT_MAX_CHILD_TRIGGER_CHARS,
            )
        ),
    )
    examples_key = (
        "branch_activation_trigger_examples"
        if str(journey_type).lower() == "branch"
        else "edge_activation_trigger_examples"
    )
    examples = [
        str(x).strip()
        for x in _ensure_list(blueprint_node.get(examples_key))
        if str(x).strip()
    ]
    if not examples:
        examples = [
            "用户提出与当前主节点相关的具体业务诉求",
            "用户要求先处理支线问题再回到主流程",
        ]
    return condition, examples[:4]


def apply_main_child_triggers_from_blueprint(
    main_sop: Dict[str, Any],
    blueprint_doc: Dict[str, Any] | None,
    *,
    authority_cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """将 main sop 上 child_journeys[].trigger 设为蓝图中的主侧激活条件（禁止子包反写）。"""
    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    by_node = blueprint_nodes_by_id(blueprint_doc)
    applied: List[Dict[str, str]] = []
    missing: List[Dict[str, str]] = []
    coerced_single: List[Dict[str, Any]] = []

    for st in out.get("sop_states") or []:
        if not isinstance(st, dict):
            continue
        sid = str(st.get("state_id") or "").strip()
        bp = by_node.get(sid) or {}
        for cj in st.get("child_journeys") or []:
            if not isinstance(cj, dict):
                continue
            jtype = str(cj.get("journey_type") or "branch").strip().lower()
            jname = str(cj.get("journey_name") or "").strip()
            cond, _ = primary_child_activation_from_blueprint_node(
                bp,
                journey_type=jtype,
                authority_cfg=authority_cfg,
            )
            key_name = (
                "branch_activation_conditions"
                if jtype == "branch"
                else "edge_activation_conditions"
            )
            raw_parts = [
                _activation_part_text(x)
                for x in _ensure_list(bp.get(key_name))
            ]
            raw_parts = [x for x in raw_parts if x]
            if len(raw_parts) > 1:
                _, coerce_meta = resolve_single_child_activation_condition(
                    raw_parts,
                    multi_condition_policy=str(
                        _authority_cfg_value(
                            authority_cfg,
                            "multi_condition_policy",
                            DEFAULT_MULTI_CONDITION_POLICY,
                        )
                    ),
                    max_trigger_chars=int(
                        _authority_cfg_value(
                            authority_cfg,
                            "max_trigger_chars",
                            DEFAULT_MAX_CHILD_TRIGGER_CHARS,
                        )
                    ),
                )
                coerced_single.append(
                    {
                        "state_id": sid,
                        "journey_type": jtype,
                        "journey_name": jname,
                        **coerce_meta,
                    }
                )
            if not cond:
                missing.append(
                    {
                        "state_id": sid,
                        "journey_type": jtype,
                        "journey_name": jname,
                    }
                )
                continue
            cj["trigger"] = cond
            applied.append(
                {
                    "state_id": sid,
                    "journey_type": jtype,
                    "journey_name": jname,
                    "trigger_len": str(len(cond)),
                }
            )

    meta = {
        "mode": "blueprint_main_authority",
        "applied_count": len(applied),
        "missing_count": len(missing),
        "coerced_single_count": len(coerced_single),
        "coerced_single": coerced_single,
        "applied": applied,
        "missing": missing,
    }
    return out, meta


def _is_mostly_english_trigger(text: str) -> bool:
    t = str(text or "").strip()
    if not t:
        return False
    cjk = len(re.findall(r"[\u4e00-\u9fff]", t))
    latin = len(re.findall(r"[A-Za-z]", t))
    return latin >= 10 and latin > cjk


def _fallback_child_trigger_zh(
    *,
    state_name: str,
    journey_type: str,
    blueprint_node: Dict[str, Any],
) -> str:
    jtype = str(journey_type or "branch").strip().lower()
    cond, _ = primary_child_activation_from_blueprint_node(
        blueprint_node,
        journey_type=jtype,
    )
    if cond and not _is_mostly_english_trigger(cond):
        return cond
    label = str(state_name or "当前主节点").strip()[:40]
    if jtype == "edge":
        return f"在主干节点「{label}」出现可判定的边缘异常或偏离信号，需优先处置后回归主流程"
    return f"在主干节点「{label}」出现需多轮分支处理的诉求，完成后回归主流程"


def ensure_main_child_journey_triggers_language(
    main_sop: Dict[str, Any],
    blueprint_doc: Dict[str, Any] | None,
    *,
    primary_language: str = "zh-CN",
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """When primary language is zh-CN, rewrite English child_journeys[].trigger from blueprint."""
    lang = str(primary_language or "zh-CN").lower()
    if lang.startswith("en"):
        return main_sop, {"mode": "skip_en_target", "rewritten": 0}
    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    by_node = blueprint_nodes_by_id(blueprint_doc)
    rewritten = 0
    for st in out.get("sop_states") or []:
        if not isinstance(st, dict):
            continue
        sid = str(st.get("state_id") or "").strip()
        bp = by_node.get(sid) or {}
        state_name = str(st.get("state_name") or sid)
        for cj in st.get("child_journeys") or []:
            if not isinstance(cj, dict):
                continue
            trig = str(cj.get("trigger") or "").strip()
            if not trig or not _is_mostly_english_trigger(trig):
                continue
            jtype = str(cj.get("journey_type") or "branch").strip().lower()
            cj["trigger"] = _fallback_child_trigger_zh(
                state_name=state_name,
                journey_type=jtype,
                blueprint_node=bp,
            )
            rewritten += 1
    return out, {"mode": "zh_cn_child_triggers", "rewritten": rewritten}


def child_should_generate_from_blueprint(
    blueprint_node: Dict[str, Any] | None,
    *,
    journey_type: str = "branch",
) -> bool:
    if not isinstance(blueprint_node, dict):
        return False
    if str(journey_type).lower() == "branch":
        return bool(blueprint_node.get("needs_branch"))
    return bool(blueprint_node.get("needs_edge"))
