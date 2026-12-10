"""主–子流程关系蓝图：Step3 定稿主 SOP 后由 DR+LLM 生成，供 Step5/6/7 消费。"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from json_repair import repair_json

from .branch_skeleton_templates import (
    ARCHETYPE_GENERIC,
    ARCHETYPE_INTENT_CLARIFICATION,
    ARCHETYPE_MULTI_PATH,
    build_skeleton_from_archetype,
    infer_branch_archetype,
    is_finance_settlement_business,
)
from .logger import logger
from .main_child_trigger_authority import resolve_single_child_activation_condition

CHILD_JOURNEY_BLUEPRINT_FILENAME = "child_journey_blueprint.json"


def _prompt_path(name: str) -> Path:
    return Path(__file__).resolve().parents[1] / "prompts" / name


def _load_prompt(name: str) -> str:
    p = _prompt_path(name)
    if not p.exists():
        return ""
    try:
        return p.read_text(encoding="utf-8")
    except Exception:
        return ""


def load_child_journey_blueprint(step3_dir: Path) -> Optional[Dict[str, Any]]:
    p = Path(step3_dir) / CHILD_JOURNEY_BLUEPRINT_FILENAME
    if not p.is_file():
        return None
    try:
        data = repair_json(p.read_text(encoding="utf-8"), return_objects=True)
        return data if isinstance(data, dict) else None
    except Exception as e:
        logger.warning("load_child_journey_blueprint failed: %s", e)
        return None


def _default_flags_for_node_id(node_id: str) -> Tuple[bool, bool]:
    """保守默认：(needs_branch, needs_edge)。

    子 Journey 必须由业务语义举证触发；缺少模型判断或触发条件时，
    使用主 Journey 的 state/transition 表达，避免为了生成而生成。
    """
    return False, False


def _strings(value: Any) -> List[str]:
    out: List[str] = []
    values = value if isinstance(value, list) else ([value] if value else [])
    for item in values:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _is_mostly_english_activation(text: str) -> bool:
    t = str(text or "").strip()
    if not t:
        return False
    cjk = len(re.findall(r"[\u4e00-\u9fff]", t))
    latin = len(re.findall(r"[A-Za-z]", t))
    return latin >= 8 and latin > cjk


def _zh_branch_activation_fallback(node_name: str) -> str:
    label = str(node_name or "当前主节点").strip()[:48]
    return (
        f"客户在主节点「{label}」提出需多轮澄清、异议处理或子任务展开的诉求，"
        "完成后应回归主流程继续办理"
    )


def _zh_edge_activation_fallback(node_name: str) -> str:
    label = str(node_name or "当前主节点").strip()[:48]
    return (
        f"在主干节点「{label}」出现沉默、情绪激化、身份/系统异常或合规高压等偏离信号，"
        "需优先走边缘处置后回归主流程"
    )


def normalize_blueprint_activation_language(
    blueprint_doc: Dict[str, Any],
    *,
    primary_language: str = "zh-CN",
) -> Dict[str, Any]:
    """Rewrite English blueprint activation_conditions when target language is Chinese."""
    lang = str(primary_language or "zh-CN").lower()
    if lang.startswith("en"):
        return blueprint_doc
    out = dict(blueprint_doc or {})
    nodes_out: List[Dict[str, Any]] = []
    for node in _ensure_list(out.get("nodes")):
        if not isinstance(node, dict):
            continue
        n = dict(node)
        name = str(n.get("node_name") or n.get("node_id") or "")
        branch_conds: List[str] = []
        for raw in _strings(n.get("branch_activation_conditions")):
            if _is_mostly_english_activation(raw):
                branch_conds.append(_zh_branch_activation_fallback(name))
            else:
                branch_conds.append(raw)
        edge_conds: List[str] = []
        for raw in _strings(n.get("edge_activation_conditions")):
            if _is_mostly_english_activation(raw):
                edge_conds.append(_zh_edge_activation_fallback(name))
            else:
                edge_conds.append(raw)
        if bool(n.get("needs_branch")):
            n["branch_activation_conditions"] = branch_conds or [_zh_branch_activation_fallback(name)]
        else:
            n["branch_activation_conditions"] = []
        if bool(n.get("needs_edge")):
            n["edge_activation_conditions"] = edge_conds or [_zh_edge_activation_fallback(name)]
        else:
            n["edge_activation_conditions"] = []
        nodes_out.append(n)
    out["nodes"] = nodes_out
    return out


def _ensure_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _default_role(needs_branch: bool, needs_edge: bool) -> str:
    if needs_branch:
        return "branch_journey"
    if needs_edge:
        return "edge_journey"
    return "main_transition"


def _default_relation(*, node_name: str, needs_branch: bool, needs_edge: bool) -> str:
    if needs_branch and needs_edge:
        return f"主节点「{node_name}」负责推进核心路径；branch 承接多轮细化/异议处理，edge 承接异常或高风险偏离。"
    if needs_branch:
        return f"主节点「{node_name}」保持主路径简洁；当需要多轮澄清、异议处理或子任务展开时激活独立 branch journey。"
    if needs_edge:
        return f"主节点「{node_name}」通常沿主路径推进；遇到沉默、情绪、拒绝或异常时激活 edge journey 后回归主流程。"
    return f"主节点「{node_name}」可由主流程 transition 直接表达，不需要独立子 journey。"


def _default_split_reason(*, needs_branch: bool, needs_edge: bool) -> str:
    if needs_branch:
        return "该场景可能需要多轮对话、补充信息或异议处理，按 Parlant Journey 建议拆成独立的可激活 journey。"
    if needs_edge:
        return "该场景属于理想路径偏离或异常补救，应作为独立 edge journey 以便用 conditions 精确激活。"
    return "该节点不需要独立多轮流程，使用主 Journey 的 state/transition 即可。"


def _default_conditions(*, node_name: str, kind: str) -> List[str]:
    if kind == "branch":
        return [
            f"The customer needs multi-turn clarification, objection handling, or a sub-task while the conversation is at {node_name}.",
            f"The customer asks a node-specific question that cannot be resolved by the main path state instruction alone.",
        ]
    return [
        f"The customer shows hesitation, silence, frustration, refusal, or another recoverable exception while the conversation is at {node_name}.",
        f"The conversation at {node_name} deviates from the ideal path and needs a brief recovery journey before returning to the main flow.",
    ]


def _required_transitions(value: Any) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        target = str(item.get("target_state_id") or item.get("target") or "").strip()
        condition = str(item.get("condition") or "").strip()
        if target and condition:
            out.append({"target_state_id": target, "condition": condition})
    return out


def _resolve_branch_soft_cap(sys_cfg: Optional[Dict[str, Any]]) -> int:
    """Read soft_quota_policy.branch_total.soft_cap (default 2)."""
    if not isinstance(sys_cfg, dict):
        return 2
    bp_cfg = (sys_cfg.get("child_journey_blueprint") or {}) if isinstance(sys_cfg.get("child_journey_blueprint"), dict) else {}
    hv = (bp_cfg.get("high_value_policy") or {}) if isinstance(bp_cfg.get("high_value_policy"), dict) else {}
    if hv.get("max_branch_nodes") is not None:
        try:
            return max(1, int(hv["max_branch_nodes"]))
        except (TypeError, ValueError):
            pass
    sq = sys_cfg.get("soft_quota_policy") or {}
    if not isinstance(sq, dict) or sq.get("enabled") is False:
        return 99
    bt = sq.get("branch_total") or {}
    if isinstance(bt, dict) and bt.get("soft_cap") is not None:
        try:
            return max(1, int(bt["soft_cap"]))
        except (TypeError, ValueError):
            pass
    return 2


def _resolve_high_value_policy(sys_cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Step3 高价值子流程策略（A+B）。"""
    defaults = {
        "max_branch_nodes": _resolve_branch_soft_cap(sys_cfg),
        "max_core_intents_per_branch": 2,
        "max_core_intents_per_edge": 1,
        "require_branch_value_score": False,
        "demote_below_score": 60,
    }
    if not isinstance(sys_cfg, dict):
        return defaults
    bp_cfg = sys_cfg.get("child_journey_blueprint") or {}
    if not isinstance(bp_cfg, dict):
        return defaults
    hv = bp_cfg.get("high_value_policy") or {}
    if not isinstance(hv, dict):
        hv = {}
    act = bp_cfg.get("activation_semantics") or {}
    if not isinstance(act, dict):
        act = {}
    out = dict(defaults)
    for key in ("max_branch_nodes", "max_core_intents_per_branch", "max_core_intents_per_edge", "demote_below_score"):
        if hv.get(key) is not None:
            try:
                out[key] = max(0, int(hv[key]))
            except (TypeError, ValueError):
                pass
    out["require_branch_value_score"] = bool(hv.get("require_branch_value_score", defaults["require_branch_value_score"]))
    out["forbid_semicolon_multi_scene"] = bool(act.get("forbid_semicolon_multi_scene", True))
    if act.get("max_activation_chars") is not None:
        try:
            out["max_activation_chars"] = max(40, int(act["max_activation_chars"]))
        except (TypeError, ValueError):
            out["max_activation_chars"] = 120
    else:
        out["max_activation_chars"] = 120
    return out


def _coerce_branch_value_score(raw: Any) -> Optional[int]:
    try:
        score = int(float(raw))
    except (TypeError, ValueError):
        return None
    return max(0, min(100, score))


def _heuristic_branch_value_score(
    node: Dict[str, Any],
    *,
    business_desc: str = "",
) -> int:
    """无 LLM 分数时的启发式排序（仅用于 guardrail 裁剪）。"""
    score = 45
    text = " ".join(
        [
            str(node.get("branch_rationale") or ""),
            str(node.get("split_decision_reason") or ""),
            " ".join(_strings(node.get("branch_activation_conditions"))),
            " ".join(_strings(node.get("core_user_intents"))),
            (business_desc or "")[:500],
        ]
    )
    high_markers = ("多轮", "异议", "子任务", "澄清", "竞品", "拒绝", "质疑", "投诉", "挽留", "协商")
    score += min(30, sum(6 for m in high_markers if m in text))
    if _strings(node.get("core_user_intents")):
        score += 12
    if _strings(node.get("branch_activation_conditions")):
        score += 8
    return max(0, min(100, score))


def _intents_from_activation_text(activation: str, *, max_intents: int = 2) -> List[str]:
    text = str(activation or "").strip()
    if not text:
        return []
    parts: List[str] = []
    for chunk in re.split(r"[；;]\s*", text):
        chunk = chunk.strip()
        if chunk and chunk not in parts:
            parts.append(chunk)
    if len(parts) <= 1 and "，" in text:
        comma_parts = [p.strip() for p in text.split("，") if p.strip()]
        if len(comma_parts) >= 2:
            parts = comma_parts[:max_intents]
    if not parts and text:
        parts = [text[:120]]
    return parts[:max_intents]


def _infer_branch_complexity(
    *,
    core_user_intents: List[str],
    branch_archetype: str,
    explicit: str = "",
) -> str:
    comp = str(explicit or "").strip().lower()
    if comp in {"low", "standard"}:
        return comp
    if branch_archetype in (ARCHETYPE_MULTI_PATH, ARCHETYPE_INTENT_CLARIFICATION):
        return "standard"
    return "low" if len(core_user_intents) <= 1 else "standard"


def _sanitize_activation_text(
    text: str,
    *,
    forbid_semicolon: bool,
    max_chars: int,
) -> Tuple[str, List[str]]:
    warnings: List[str] = []
    out = str(text or "").strip()
    if forbid_semicolon and "；" in out:
        segments = [s.strip() for s in out.split("；") if s.strip()]
        if len(segments) > 2:
            warnings.append(f"activation_semicolon_scenes_truncated:{len(segments)}→2")
        out = segments[0] if segments else out
        if len(segments) >= 2 and len(out) < 100:
            out = f"{segments[0]}，且{segments[1]}"
    if len(out) > max_chars:
        out = out[: max_chars - 1].rstrip() + "…"
        warnings.append(f"activation_chars_truncated:{max_chars}")
    return out, warnings


def _trim_branch_state_roles(roles: List[Dict[str, str]], *, max_roles: int) -> List[Dict[str, str]]:
    if max_roles < 1:
        return []
    cleaned: List[Dict[str, str]] = []
    for item in roles:
        if not isinstance(item, dict):
            continue
        cleaned.append(
            {
                "state_id": str(item.get("state_id") or "").strip(),
                "role": str(item.get("role") or item.get("state_role") or "").strip(),
                "purpose": str(item.get("purpose") or item.get("role_purpose") or "").strip(),
            }
        )
    return cleaned[:max_roles]


def _synthesize_activation_from_intents(intents: List[str], *, node_name: str) -> str:
    if not intents:
        return ""
    label = str(node_name or "当前主节点").strip()[:48]
    if len(intents) == 1:
        return (
            f"客户在主节点「{label}」出现「{intents[0][:80]}」类诉求，"
            "需多轮专项沟通后才能回归主流程"
        )
    return (
        f"客户在主节点「{label}」出现「{intents[0][:48]}」或「{intents[1][:48]}」类诉求，"
        "需多轮专项沟通后才能回归主流程"
    )


def summarize_high_value_blueprint(doc: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """供 API 返回的轻量蓝图摘要（A+B 验收）。"""
    if not isinstance(doc, dict):
        return {"needs_branch_count": 0, "branch_nodes": []}
    nodes = [n for n in (doc.get("nodes") or []) if isinstance(n, dict)]
    branch_rows: List[Dict[str, Any]] = []
    for n in nodes:
        if not bool(n.get("needs_branch")):
            continue
        intents = _strings(n.get("core_user_intents"))
        branch_rows.append(
            {
                "node_id": n.get("node_id"),
                "branch_value_score": n.get("branch_value_score"),
                "branch_complexity": n.get("branch_complexity"),
                "core_user_intents": intents[:2],
                "core_user_intents_count": len(intents),
                "branch_state_roles_count": len(_ensure_list(n.get("branch_state_roles"))),
                "activation_len": len(_strings(n.get("branch_activation_conditions"))[0])
                if _strings(n.get("branch_activation_conditions"))
                else 0,
            }
        )
    return {
        "needs_branch_count": len(branch_rows),
        "needs_edge_count": sum(1 for n in nodes if bool(n.get("needs_edge"))),
        "high_value_policy_applied": doc.get("high_value_policy_applied"),
        "integration_warnings": doc.get("integration_warnings") or [],
        "branch_nodes": branch_rows,
    }


def resolve_compliance_gate_cfg(sys_cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    block = (sys_cfg or {}).get("compliance_gate") or {}
    return block if isinstance(block, dict) else {}


def resolve_global_branch_state_bounds(
    pipeline_cfg: Dict[str, Any],
    *,
    sys_cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[int, int]:
    """Step5 合规门控用：合并 pipeline 默认与各 complexity 档位的全局 min/max。"""
    default_min = int(pipeline_cfg.get("min_states") or 5)
    default_max = int(pipeline_cfg.get("max_states") or 7)
    mins = [default_min]
    maxs = [default_max]
    caps_by = pipeline_cfg.get("state_caps_by_complexity") or {}
    if isinstance(caps_by, dict):
        for tier in caps_by.values():
            if not isinstance(tier, dict):
                continue
            try:
                mins.append(int(tier.get("min_states", default_min)))
                maxs.append(int(tier.get("max_states", default_max)))
            except (TypeError, ValueError):
                continue
    gate = resolve_compliance_gate_cfg(sys_cfg)
    ceiling = int(gate.get("branch_state_max_ceiling") or 10)
    slack = int(gate.get("branch_state_count_slack") or 0)
    return min(mins), max(max(maxs) + max(0, slack), ceiling)


def resolve_branch_state_caps_from_blueprint(
    blueprint_entry: Optional[Dict[str, Any]],
    pipeline_cfg: Dict[str, Any],
) -> Tuple[int, int]:
    """按蓝图 branch_complexity 分档 Step5 skeleton/state 数量上限。"""
    default_min = int(pipeline_cfg.get("min_states") or 5)
    default_max = int(pipeline_cfg.get("max_states") or 7)
    if not isinstance(blueprint_entry, dict) or not bool(blueprint_entry.get("needs_branch")):
        return default_min, default_max
    caps_by = pipeline_cfg.get("state_caps_by_complexity") or {}
    complexity = str(blueprint_entry.get("branch_complexity") or "").strip().lower()
    intents = _strings(blueprint_entry.get("core_user_intents"))
    if complexity not in {"low", "standard"}:
        archetype = str(blueprint_entry.get("branch_archetype") or ARCHETYPE_GENERIC)
        complexity = _infer_branch_complexity(
            core_user_intents=intents,
            branch_archetype=archetype,
        )
    tier = caps_by.get(complexity) if isinstance(caps_by, dict) else None
    if isinstance(tier, dict):
        try:
            t_min = int(tier.get("min_states", default_min))
            t_max = int(tier.get("max_states", default_max))
            if t_min <= t_max:
                return t_min, t_max
        except (TypeError, ValueError):
            pass
    return default_min, default_max


def _resolve_guardrail_mode(sys_cfg: Dict[str, Any] | None, section: str) -> str:
    cfg = sys_cfg if isinstance(sys_cfg, dict) else {}
    section_cfg = cfg.get(section, {}) if isinstance(cfg.get(section), dict) else {}
    policy_cfg = cfg.get("dehardcode_policy", {}) if isinstance(cfg.get("dehardcode_policy"), dict) else {}
    mode = str(
        section_cfg.get("guardrail_mode")
        or policy_cfg.get("guardrail_mode")
        or "off"
    ).strip().lower()
    if mode not in {"off", "fill_missing_only", "legacy_industry_templates"}:
        mode = "off"
    return mode


def coerce_blueprint_branch_archetypes_for_business(
    blueprint_doc: Dict[str, Any],
    *,
    business_desc: str = "",
    business_scenario: str = "",
) -> Dict[str, Any]:
    """金融结清等业务：蓝图勿锁定 multi_path / intent 硬骨架，统一为 generic。"""
    if not is_finance_settlement_business(business_desc, business_scenario):
        return blueprint_doc
    out = dict(blueprint_doc or {})
    nodes_out: List[Dict[str, Any]] = []
    for node in _ensure_list(out.get("nodes")):
        if not isinstance(node, dict):
            continue
        n = dict(node)
        if str(n.get("branch_archetype") or "") in (
            ARCHETYPE_MULTI_PATH,
            ARCHETYPE_INTENT_CLARIFICATION,
        ):
            n["branch_archetype"] = ARCHETYPE_GENERIC
        nodes_out.append(n)
    out["nodes"] = nodes_out
    return out


def normalize_blueprint_against_refined_sop(
    refined_sop: Dict[str, Any],
    parsed: Optional[Dict[str, Any]],
    *,
    business_desc: str = "",
    business_scenario: str = "",
) -> Dict[str, Any]:
    """确保 nodes 与 refined main_sop_nodes 一一对应，并补齐缺省字段。"""
    main_nodes = refined_sop.get("main_sop_nodes") or []
    if not isinstance(main_nodes, list):
        main_nodes = []
    by_id: Dict[str, Dict[str, Any]] = {}
    raw_nodes = (parsed or {}).get("nodes") if isinstance(parsed, dict) else None
    if isinstance(raw_nodes, list):
        for item in raw_nodes:
            if not isinstance(item, dict):
                continue
            nid = str(item.get("node_id") or "").strip()
            if nid:
                by_id[nid] = item

    main_node_ids = [
        str(n.get("node_id") or "").strip()
        for n in main_nodes
        if isinstance(n, dict) and str(n.get("node_id") or "").strip()
    ]
    terminal_node_id = main_node_ids[-1] if main_node_ids else "node_005"

    out_nodes: List[Dict[str, Any]] = []
    for mn in main_nodes:
        if not isinstance(mn, dict):
            continue
        nid = str(mn.get("node_id") or "").strip()
        if not nid:
            continue
        name = str(mn.get("node_name") or nid)
        src = by_id.get(nid, {})
        d_branch, d_edge = _default_flags_for_node_id(nid)
        nb = src.get("needs_branch")
        ne = src.get("needs_edge")
        force_no_child = nid in {"node_001", terminal_node_id}
        if force_no_child:
            nb, ne = False, False
        else:
            if not isinstance(nb, bool):
                nb = d_branch
            if not isinstance(ne, bool):
                ne = d_edge
        branch_conditions = _strings(src.get("branch_activation_conditions") or src.get("activation_conditions"))
        edge_conditions = _strings(src.get("edge_activation_conditions"))
        if bool(nb) and not branch_conditions:
            nb = False
        if bool(ne) and not edge_conditions:
            ne = False
        role = str(src.get("journey_role") or "").strip()
        if role not in {"main_transition", "branch_journey", "edge_journey"}:
            role = _default_role(bool(nb), bool(ne))
        edge_priority = str(src.get("edge_priority") or ("critical" if nid == "node_001" and bool(ne) else "normal")).strip().lower()
        if edge_priority not in {"critical", "normal", "optional"}:
            edge_priority = "normal"
        allow_child = src.get("allow_child_journey_on_node")
        if force_no_child:
            allow_child = False
        elif not isinstance(allow_child, bool):
            allow_child = nid != terminal_node_id
        branch_rationale = str(src.get("branch_rationale") or "").strip()
        parent_child_relation = str(src.get("parent_child_relation") or "").strip()
        split_decision_reason = str(src.get("split_decision_reason") or "").strip()
        edge_rationale = str(src.get("edge_rationale") or "").strip()
        if force_no_child:
            branch_rationale = f"主节点「{name}」由主流程 state/transition 表达；拒绝、投诉或结束风险通过主流程转移处理，不生成 branch。"
            parent_child_relation = _default_relation(node_name=name, needs_branch=False, needs_edge=False)
            split_decision_reason = _default_split_reason(needs_branch=False, needs_edge=False)
            edge_rationale = f"主节点「{name}」不挂载 edge；终止性风险应直接流转到安全结束节点。"

        branch_archetype = ARCHETYPE_GENERIC
        branch_state_roles: List[Dict[str, str]] = []
        core_user_intents: List[str] = []
        branch_value_score: Optional[int] = None
        branch_value_reason = str(src.get("branch_value_reason") or "").strip()
        branch_complexity = ""
        if bool(nb) and not force_no_child:
            core_user_intents = _strings(src.get("core_user_intents"))[:2]
            if not core_user_intents and branch_conditions:
                core_user_intents = _intents_from_activation_text(branch_conditions[0], max_intents=2)
            branch_archetype = infer_branch_archetype(
                node_id=nid,
                node_name=name,
                branch_activation_conditions=branch_conditions,
                blueprint_entry=src,
                business_desc=business_desc,
                business_scenario=business_scenario,
            )
            branch_complexity = _infer_branch_complexity(
                core_user_intents=core_user_intents,
                branch_archetype=branch_archetype,
                explicit=str(src.get("branch_complexity") or ""),
            )
            raw_roles = src.get("branch_state_roles")
            if isinstance(raw_roles, list) and raw_roles:
                branch_state_roles = _trim_branch_state_roles(
                    [r for r in raw_roles if isinstance(r, dict)],
                    max_roles=max(3, len(core_user_intents) + 2),
                )
            if not branch_state_roles:
                sk_tpl = build_skeleton_from_archetype(
                    branch_archetype,
                    node_name=name,
                    parent_state_id=nid,
                )
                for st in sk_tpl.get("states") or []:
                    if not isinstance(st, dict):
                        continue
                    branch_state_roles.append(
                        {
                            "state_id": str(st.get("state_id") or "").strip(),
                            "role": str(st.get("state_role") or "").strip(),
                            "purpose": str(st.get("role_purpose") or "").strip(),
                        }
                    )
                branch_state_roles = _trim_branch_state_roles(
                    branch_state_roles,
                    max_roles=max(3, len(core_user_intents) + 2),
                )
            branch_value_score = _coerce_branch_value_score(src.get("branch_value_score"))
            if branch_value_score is None and bool(nb):
                branch_value_score = _heuristic_branch_value_score(
                    {**src, "core_user_intents": core_user_intents, "branch_activation_conditions": branch_conditions},
                    business_desc=business_desc,
                )

        out_nodes.append(
            {
                "node_id": nid,
                "node_name": str(src.get("node_name") or name),
                "branch_archetype": branch_archetype if bool(nb) and not force_no_child else ARCHETYPE_GENERIC,
                "branch_state_roles": branch_state_roles,
                "core_user_intents": core_user_intents if bool(nb) and not force_no_child else [],
                "branch_value_score": branch_value_score if bool(nb) and not force_no_child else None,
                "branch_value_reason": branch_value_reason if bool(nb) and not force_no_child else "",
                "branch_complexity": branch_complexity if bool(nb) and not force_no_child else "",
                "needs_branch": bool(nb),
                "branch_rationale": branch_rationale or "（未提供，已按默认策略补齐）",
                "parent_child_relation": parent_child_relation
                or _default_relation(node_name=name, needs_branch=bool(nb), needs_edge=bool(ne)),
                "journey_role": role,
                "split_decision_reason": split_decision_reason
                or _default_split_reason(needs_branch=bool(nb), needs_edge=bool(ne)),
                "allow_child_journey_on_node": allow_child,
                "required_transitions": _required_transitions(src.get("required_transitions")),
                "branch_activation_conditions": branch_conditions if bool(nb) else [],
                "needs_edge": bool(ne),
                "edge_rationale": edge_rationale or "（未提供，已按默认策略补齐）",
                "edge_priority": edge_priority if bool(ne) else "optional",
                "edge_activation_conditions": edge_conditions if bool(ne) else [],
            }
        )

    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "main_sop_id": str(refined_sop.get("sop_id") or "main_sop_backbone_v2"),
        "nodes": out_nodes,
    }


def _apply_high_value_node_semantics(
    node: Dict[str, Any],
    *,
    hv_policy: Dict[str, Any],
    integration_warnings: List[str],
) -> None:
    """B：单节点 core_user_intents ≤2，activation 单条且控复杂度。"""
    nid = str(node.get("node_id") or "").strip()
    max_branch_intents = int(hv_policy.get("max_core_intents_per_branch") or 2)
    max_edge_intents = int(hv_policy.get("max_core_intents_per_edge") or 1)
    max_act_chars = int(hv_policy.get("max_activation_chars") or 120)
    forbid_semi = bool(hv_policy.get("forbid_semicolon_multi_scene", True))

    if bool(node.get("needs_branch")):
        intents = _strings(node.get("core_user_intents"))[:max_branch_intents]
        if len(_strings(node.get("core_user_intents"))) > max_branch_intents:
            integration_warnings.append(
                f"{nid}:core_user_intents truncated ({len(_strings(node.get('core_user_intents')))}→{max_branch_intents})"
            )
        branch_parts = _strings(node.get("branch_activation_conditions"))
        if len(branch_parts) > 1:
            single, _ = resolve_single_child_activation_condition(branch_parts)
            branch_parts = [single] if single else []
            integration_warnings.append(
                f"{nid}:branch_activation_conditions truncated to single ({len(branch_parts)}→1)"
            )
        activation = branch_parts[0] if branch_parts else ""
        if activation:
            activation, act_warns = _sanitize_activation_text(
                activation,
                forbid_semicolon=forbid_semi,
                max_chars=max_act_chars,
            )
            for w in act_warns:
                integration_warnings.append(f"{nid}:{w}")
        if not intents and activation:
            intents = _intents_from_activation_text(activation, max_intents=max_branch_intents)
        if intents and not activation:
            activation = _synthesize_activation_from_intents(
                intents,
                node_name=str(node.get("node_name") or nid),
            )
        if not intents and not activation:
            node["needs_branch"] = False
            node["branch_activation_conditions"] = []
            node["core_user_intents"] = []
            integration_warnings.append(f"{nid}:needs_branch cleared (no intents/activation)")
            return
        node["core_user_intents"] = intents
        node["branch_activation_conditions"] = [activation] if activation else []
        archetype = str(node.get("branch_archetype") or ARCHETYPE_GENERIC)
        node["branch_complexity"] = _infer_branch_complexity(
            core_user_intents=intents,
            branch_archetype=archetype,
            explicit=str(node.get("branch_complexity") or ""),
        )
        max_roles = max(3, len(intents) + 2)
        roles = node.get("branch_state_roles")
        if isinstance(roles, list):
            trimmed = _trim_branch_state_roles([r for r in roles if isinstance(r, dict)], max_roles=max_roles)
            if len(trimmed) < len(roles):
                integration_warnings.append(f"{nid}:branch_state_roles trimmed to {len(trimmed)}")
            node["branch_state_roles"] = trimmed
        score = _coerce_branch_value_score(node.get("branch_value_score"))
        if score is None:
            score = _heuristic_branch_value_score(node)
            node["branch_value_score"] = score
        demote_below = int(hv_policy.get("demote_below_score") or 0)
        if demote_below > 0 and score < demote_below:
            node["needs_branch"] = False
            node["branch_activation_conditions"] = []
            node["core_user_intents"] = []
            node["branch_state_roles"] = []
            integration_warnings.append(f"{nid}:needs_branch demoted (score {score}<{demote_below})")

    if bool(node.get("needs_edge")):
        edge_parts = _strings(node.get("edge_activation_conditions"))
        if len(edge_parts) > 1:
            single, _ = resolve_single_child_activation_condition(edge_parts)
            edge_parts = [single] if single else []
        activation = edge_parts[0] if edge_parts else ""
        if activation:
            activation, act_warns = _sanitize_activation_text(
                activation,
                forbid_semicolon=forbid_semi,
                max_chars=max_act_chars,
            )
            for w in act_warns:
                integration_warnings.append(f"{nid}:edge_{w}")
        node["edge_activation_conditions"] = [activation] if activation else []
        if not bool(node.get("needs_branch")):
            edge_intents = _intents_from_activation_text(activation, max_intents=max_edge_intents)
            if edge_intents:
                node["core_user_intents"] = edge_intents


def apply_blueprint_guardrails(
    doc: Dict[str, Any],
    *,
    sys_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Apply structural-only guardrails without injecting industry semantics."""
    if not isinstance(doc, dict):
        return doc
    mode = _resolve_guardrail_mode(sys_cfg, "child_journey_blueprint")
    doc["guardrail_mode"] = mode
    doc["guardrail_applied"] = mode != "off"
    if mode == "legacy_industry_templates":
        doc["guardrail_warning"] = "legacy_industry_templates is deprecated; no industry template is injected."
    hv_policy = _resolve_high_value_policy(sys_cfg)
    doc["high_value_policy_applied"] = hv_policy
    nodes = [node for node in (doc.get("nodes") or []) if isinstance(node, dict)]
    node_ids = [str(node.get("node_id") or "").strip() for node in nodes if str(node.get("node_id") or "").strip()]
    terminal_node_id = node_ids[-1] if node_ids else "node_005"
    integration_warnings: List[str] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        nid = str(node.get("node_id") or "").strip()
        if nid == terminal_node_id:
            node["needs_branch"] = False
            node["needs_edge"] = False
            node["allow_child_journey_on_node"] = False
            node["branch_activation_conditions"] = []
            node["edge_activation_conditions"] = []
            node["core_user_intents"] = []
            node["journey_role"] = "main_transition"
            node["parent_child_relation"] = str(node.get("parent_child_relation") or "安全结束节点不承接子 Journey。")
            node["split_decision_reason"] = str(node.get("split_decision_reason") or "结束态必须保持无 transitions、无 child_journeys。")
        _apply_high_value_node_semantics(node, hv_policy=hv_policy, integration_warnings=integration_warnings)

    branch_cap = int(hv_policy.get("max_branch_nodes") or _resolve_branch_soft_cap(sys_cfg))
    branch_flagged = [
        node
        for node in nodes
        if isinstance(node, dict) and bool(node.get("needs_branch"))
    ]
    if len(branch_flagged) > branch_cap:
        branch_flagged.sort(
            key=lambda n: (
                -int(_coerce_branch_value_score(n.get("branch_value_score")) or _heuristic_branch_value_score(n)),
                str(n.get("node_id") or ""),
            )
        )
        for node in branch_flagged[branch_cap:]:
            nid = str(node.get("node_id") or "").strip()
            node["needs_branch"] = False
            node["branch_activation_conditions"] = []
            node["core_user_intents"] = []
            node["branch_state_roles"] = []
            if str(node.get("journey_role") or "") == "branch_journey":
                node["journey_role"] = "main_transition"
            integration_warnings.append(
                f"{nid}:needs_branch demoted (branch value rank > cap {branch_cap})"
            )
    if integration_warnings:
        doc["integration_warnings"] = integration_warnings
    return doc


def enrich_blueprint_for_business(
    doc: Dict[str, Any],
    *,
    business_desc: str = "",
    business_scenario: str = "",
    clarification_snippet: str = "",
) -> Dict[str, Any]:
    """Backward-compatible alias. Industry enrichment is disabled; only structural guardrails remain."""
    return apply_blueprint_guardrails(doc, sys_cfg=None)


def build_heuristic_blueprint(refined_sop: Dict[str, Any], *, source: str = "heuristic") -> Dict[str, Any]:
    doc = normalize_blueprint_against_refined_sop(refined_sop, {"nodes": []})
    doc["source"] = source
    doc["guardrail_mode"] = "off"
    return doc


async def generate_and_write_child_journey_blueprint(
    *,
    orchestrator: Any,
    refined_sop: Dict[str, Any],
    business_desc: str,
    business_scenario: str,
    step3_output_dir: Path,
    mock_mode: bool,
    sys_cfg: Dict[str, Any],
    main_sop_markdown: str = "",
    clarification_snippet: str = "",
    primary_language: str = "zh-CN",
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """生成并写入 child_journey_blueprint.json；disabled 时返回 (None, meta)。"""
    bp_cfg = (sys_cfg.get("child_journey_blueprint", {}) or {}) if isinstance(sys_cfg, dict) else {}
    if not bool(bp_cfg.get("enabled", True)):
        return None, {"mode": "disabled"}

    out_path = Path(step3_output_dir) / CHILD_JOURNEY_BLUEPRINT_FILENAME
    meta: Dict[str, Any] = {"path": str(out_path), "mode": "unknown"}

    if mock_mode:
        doc = build_heuristic_blueprint(refined_sop, source="heuristic_mock")
        doc = normalize_blueprint_activation_language(doc, primary_language=primary_language)
        meta["mode"] = "heuristic_mock"
        out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return doc, meta

    dr_snippet = ""
    deep_research_tool = (
        orchestrator.get_tool("deep_research")
        if hasattr(orchestrator, "list_tools") and "deep_research" in (orchestrator.list_tools() or [])
        else None
    )
    if deep_research_tool is not None:
        try:
            dr_query = (
                "基于已定稿的主 SOP 节点与业务描述，提炼：各主节点是否适合拆二级分支（异议/子任务）、"
                "哪些节点需要边缘场景（沉默/情绪/系统失败/合规高压），并给出可判定的触发语义要点。"
                f" 业务描述={(business_desc or 'N/A')[:800]}; 场景={(business_scenario or 'N/A')[:400]};"
            )
            dr_snippet = str(
                await deep_research_tool.search(
                    dr_query,
                    audit_output_dir=str(step3_output_dir),
                    caller_agent="Step3_ChildJourneyBlueprint",
                    query_tag="child_journey_blueprint_dr",
                )
            )
        except Exception as e:
            logger.warning("Child journey blueprint DR failed: %s", e)

    main_nodes_json = json.dumps(refined_sop.get("main_sop_nodes") or [], ensure_ascii=False, indent=2)[:12000]
    sys_p = _load_prompt("child_journey_blueprint_system.txt")
    usr_tpl = _load_prompt("child_journey_blueprint_user.txt")
    if not sys_p or not usr_tpl:
        doc = normalize_blueprint_against_refined_sop(
            refined_sop,
            {"nodes": []},
        )
        doc["source"] = "normalize_only_prompt_missing"
        meta["mode"] = "prompt_missing_normalize"
        out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return doc, meta

    branch_quota_max = str(_resolve_branch_soft_cap(sys_cfg))
    sys_p = sys_p.replace("{branch_quota_max}", branch_quota_max)

    lang_note = (
        "所有 branch_activation_conditions / edge_activation_conditions 必须使用简体中文自然语言，"
        "禁止输出英文示例句式。"
        if not str(primary_language or "zh-CN").lower().startswith("en")
        else "Write activation conditions in English."
    )
    user_prompt = (
        usr_tpl.replace("{business_desc}", (business_desc or "")[:4000])
        .replace("{business_scenario}", (business_scenario or "")[:2000])
        .replace("{main_nodes_json}", main_nodes_json)
        .replace("{deep_research_snippet}", (dr_snippet or "无")[:4500])
        .replace("{clarification_snippet}", (clarification_snippet or "无")[:4500])
        .replace("{branch_quota_max}", branch_quota_max)
    )
    full_prompt = f"{sys_p}\n\n{lang_note}\n\n{user_prompt}"
    timeout_sec = float(bp_cfg.get("llm_timeout_sec", 180))

    parsed: Optional[Dict[str, Any]] = None
    try:
        await orchestrator.initialize_agent(agent_type="CoordinatorAgent", agent_name="ChildJourneyBlueprintPlanner")
        agent = orchestrator.agents.get("ChildJourneyBlueprintPlanner")
        if agent is None:
            raise RuntimeError("ChildJourneyBlueprintPlanner init failed")

        response = await asyncio.wait_for(
            agent.call_llm(full_prompt, context={"task": "child_journey_blueprint"}),
            timeout=timeout_sec,
        )
        parsed = repair_json(str(response or "").strip(), return_objects=True)
        if not isinstance(parsed, dict):
            parsed = None
    except Exception as e:
        logger.warning("Child journey blueprint LLM failed: %s", e)
        meta["llm_error"] = f"{type(e).__name__}: {e}"

    doc = normalize_blueprint_against_refined_sop(
        refined_sop,
        parsed,
        business_desc=business_desc,
        business_scenario=business_scenario,
    )
    doc = apply_blueprint_guardrails(doc, sys_cfg=sys_cfg)
    doc = normalize_blueprint_activation_language(doc, primary_language=primary_language)
    doc = apply_blueprint_guardrails(doc, sys_cfg=sys_cfg)
    doc = coerce_blueprint_branch_archetypes_for_business(
        doc,
        business_desc=business_desc,
        business_scenario=business_scenario,
    )
    doc["deep_research_snippet"] = (dr_snippet or "")[:8000]
    doc["source"] = "llm" if parsed else "normalize_after_llm_failure"
    meta["mode"] = "llm" if parsed else "normalize_after_llm_failure"
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return doc, meta
