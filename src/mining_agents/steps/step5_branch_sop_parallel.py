#!/usr/bin/env python3
"""
step5_branch_sop_parallel.py
文件格式: Python 源码

Step 5（v2）: 二级分支 SOP 挖掘（核心优化点）
- 基于 Step2 的主干 SOP 节点，为每个节点派生“二级 Journey 子任务”（可选并发）
- 产出：二级 branch journey（5-10 个节点）、局部 guidelines、术语、工具、总结
- 规则要求：局部 guidelines 不应与 Step3 全局 guidelines 重复（做启发式剔除）
- 工程化：每个 node 独立目录，避免并发写冲突
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import asyncio
import json
import re

from json_repair import repair_json

from ..utils.logger import logger
from ..utils.language_utils import (
    build_final_sop_language_instruction,
    build_language_instruction,
    is_generated_placeholder_text,
)
from ..utils.business_context import scenario_block_markdown
from ..utils.guideline_quality import (
    filter_vague_guidelines,
    is_vague_condition,
    normalize_composition_mode,
)
from ..utils.runtime_payload_shape import ensure_guideline_description, ensure_guidelines_descriptions
from ..utils.soft_quota import apply_soft_cap_with_backstop, get_quota_config
from ..utils.parlant_element_policy import (
    generate_sop_observations_enabled,
    strip_sop_observations_from_journey,
    strip_sop_observations_from_package,
)
from ..utils.parlant_journey_shape import _finalize_branch_journey_parlant_shape
from ..utils.child_journey_activation_builder import (
    finalize_child_journey_with_activation,
    resolve_child_activation_sync,
)
from ..utils.child_journey_blueprint import (
    load_child_journey_blueprint,
    resolve_branch_state_caps_from_blueprint,
    resolve_global_branch_state_bounds,
)
from ..utils.main_child_trigger_authority import primary_child_activation_from_blueprint_node
from ..utils.context_element_blueprint import load_context_element_blueprint
from ..utils.child_sop_graph_validator import (
    coerce_meta_dict,
    resolve_child_sop_generation_cfg,
    validate_and_patch_branch_journey,
)
from ..utils.child_sop_id import build_branch_sop_id, build_branch_sop_id_skipped
from ..utils.child_sop_transition_compiler import suggest_branch_state_name
from ..utils.child_sop_deep_research import fetch_child_sop_deep_research_for_node
from ..utils.child_sop_generation_pipeline import (
    ChildSopPipelineError,
    call_branch_llm,
    extract_use_case_script_hints,
    format_branch_activation_context,
    format_child_journey_trigger,
    generate_child_branch_sop,
)
from ..utils.child_sop_parent_dedup import parent_scope_hard_requirements
from ..utils.glossary_policy import branch_glossary_enabled, resolve_glossary_policy_cfg


def _norm_text(s: str) -> str:
    s = (s or "").strip().lower()
    s = re.sub(r"\s+", " ", s)
    return s


def _policy_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _child_activation_cfg_from_context(context: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(context, dict):
        return {}
    raw_cfg = context.get("config")
    if not isinstance(raw_cfg, dict):
        return {}
    sys_cfg = (
        raw_cfg.get("system_config")
        if isinstance(raw_cfg.get("system_config"), dict)
        else raw_cfg
    )
    return dict(_policy_dict(sys_cfg.get("child_journey_activation")))


def _activation_context_for_step5(
    pipeline_context: Optional[Dict[str, Any]],
    *,
    deep_research_results: str = "",
) -> Dict[str, Any]:
    ctx = dict(pipeline_context or {})
    if deep_research_results and not ctx.get("step5_deep_research_results"):
        ctx["step5_deep_research_results"] = deep_research_results
    return ctx


_MACHINE_TOKEN_PATTERNS = [
    re.compile(r"\bAND\b", re.IGNORECASE),
    re.compile(r"\bOR\b", re.IGNORECASE),
    re.compile(r"\bIN\s*\(", re.IGNORECASE),
    re.compile(r"\bIS\s+NOT\s+NULL\b", re.IGNORECASE),
    re.compile(r"=\s*(true|false)\b", re.IGNORECASE),
    re.compile(r"&&|\|\|"),
    re.compile(r"\bcustomer_[a-z0-9_]+\b", re.IGNORECASE),
    re.compile(r"\breason_[a-z0-9_]+\b", re.IGNORECASE),
    re.compile(r"\btransition_to_state\b", re.IGNORECASE),
    re.compile(r"\bexecute_[a-z0-9_]+\b", re.IGNORECASE),
    re.compile(r"\bask_[a-z0-9_]+\b", re.IGNORECASE),
]


def _contains_machine_tokens(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    return any(p.search(t) for p in _MACHINE_TOKEN_PATTERNS)


def _is_acceptable_local_guideline_condition(
    condition: str,
    *,
    guideline_quality_policy: Optional[Dict[str, Any]] = None,
) -> bool:
    cond = str(condition or "").strip()
    if not cond:
        return False
    if is_vague_condition(cond, policy=guideline_quality_policy):
        return False
    if _contains_machine_tokens(cond):
        return False
    return True


def _pick_minimum_backstop_guideline(
    *,
    candidates: List[dict],
    template_guidelines: List[dict],
    guideline_quality_policy: Optional[Dict[str, Any]] = None,
) -> Optional[dict]:
    """Pick one acceptable guideline for quota backstop; prefer template over LLM junk."""
    for pool in (template_guidelines, candidates):
        for item in pool:
            if not isinstance(item, dict):
                continue
            if _is_acceptable_local_guideline_condition(
                str(item.get("condition") or ""),
                guideline_quality_policy=guideline_quality_policy,
            ):
                return dict(item)
    for pool in (template_guidelines, candidates):
        for item in pool:
            if isinstance(item, dict) and str(item.get("condition") or "").strip():
                return dict(item)
    return None


def _ensure_list(x: Any) -> List[Any]:
    if x is None:
        return []
    if isinstance(x, list):
        return x
    return [x]


def _safe_id(text: str) -> str:
    t = re.sub(r"[^a-z0-9_]+", "_", (text or "").lower()).strip("_")
    return t or "id"


def _compact_requirement_text(value: Any, max_len: int = 240) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:max_len]


def _business_blueprint_terms(*parts: Any, max_terms: int = 12) -> List[str]:
    """从蓝图文本中抽取轻量关键词，用于语义门禁；不编码行业词库。"""
    text = " ".join(str(p or "") for p in parts if str(p or "").strip())
    if not text:
        return []
    seen: set[str] = set()
    terms: List[str] = []
    for token in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2,12}", text):
        token = token.strip()
        if token in seen:
            continue
        seen.add(token)
        terms.append(token)
        if len(terms) >= max_terms:
            break
    return terms


def _build_node_must_cover_requirements(
    node_id: str,
    business_desc: str = "",
    *,
    blueprint_entry: Optional[Dict[str, Any]] = None,
    context_element_entry: Optional[Dict[str, Any]] = None,
    node_specific_clarification: str = "",
    main_sop_nodes: Optional[List[dict]] = None,
) -> List[str]:
    """从 Step3 蓝图与澄清问答构建节点级要求，避免在 Step5 写死行业知识。"""
    requirements: List[str] = []

    if isinstance(blueprint_entry, dict):
        for label, key in (
            ("branch 业务理由", "branch_rationale"),
            ("父子 Journey 关系", "parent_child_relation"),
            ("拆分决策依据", "split_decision_reason"),
        ):
            value = _compact_requirement_text(blueprint_entry.get(key))
            if value:
                requirements.append(f"必须体现{label}：{value}")
        conditions = [
            _compact_requirement_text(x)
            for x in _ensure_list(blueprint_entry.get("branch_activation_conditions"))
            if _compact_requirement_text(x)
        ]
        if conditions:
            requirements.append("必须将 branch 激活条件写成可判定的 journey_conditions/contextual queries：" + "；".join(conditions[:4]))
        transitions = []
        for item in _ensure_list(blueprint_entry.get("required_transitions")):
            if isinstance(item, dict):
                target = _compact_requirement_text(item.get("target_state_id"), 60)
                condition = _compact_requirement_text(item.get("condition"))
                if target and condition:
                    transitions.append(f"{target}: {condition}")
        if transitions:
            requirements.append("必须体现主流程回归/流转合同：" + "；".join(transitions[:5]))

    if isinstance(context_element_entry, dict):
        tool_names = [
            _compact_requirement_text(x.get("tool_name") or x.get("name"), 80)
            for x in _ensure_list(context_element_entry.get("needed_tools"))
            if isinstance(x, dict) and _compact_requirement_text(x.get("tool_name") or x.get("name"), 80)
        ]
        variable_names = [
            _compact_requirement_text(x.get("name") or x.get("variable_name"), 80)
            for x in _ensure_list(context_element_entry.get("needed_variables"))
            if isinstance(x, dict) and _compact_requirement_text(x.get("name") or x.get("variable_name"), 80)
        ]
        glossary_names = [
            _compact_requirement_text(x.get("name"), 80)
            for x in _ensure_list(context_element_entry.get("needed_glossary"))
            if isinstance(x, dict) and _compact_requirement_text(x.get("name"), 80)
        ]
        if tool_names:
            requirements.append("必须只在满足可观测前置条件时使用这些蓝图规划的 tools：" + "、".join(tool_names[:8]))
        if variable_names:
            requirements.append("必须维护这些会影响状态流转/工具入参/guideline 条件的 variables：" + "、".join(variable_names[:12]))
        if glossary_names:
            requirements.append("必须正确使用这些节点相关术语：" + "、".join(glossary_names[:10]))

    clarification = _compact_requirement_text(node_specific_clarification, 900)
    if clarification:
        requirements.append("必须优先覆盖当前节点澄清问答中已确认的完成标准、触发条件、阻断条件和记录字段：" + clarification)

    nodes = [n for n in _ensure_list(main_sop_nodes) if isinstance(n, dict)]
    if nodes:
        requirements.extend(parent_scope_hard_requirements(nodes, node_id))

    if not requirements:
        node_hint = _compact_requirement_text(node_id, 80)
        business_hint = _compact_requirement_text(business_desc, 260)
        requirements.append(
            f"必须紧扣当前主节点 {node_hint} 与业务场景生成 branch，不得复用其他行业模板。"
            + (f" 业务摘要：{business_hint}" if business_hint else "")
        )
    return requirements


def _branch_semantic_quality_check(
    *,
    node_id: str,
    journey: Dict[str, Any],
    business_desc: str,
    blueprint_entry: Optional[Dict[str, Any]] = None,
    context_element_entry: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, List[str]]:
    """检查分支语义是否与业务蓝图绑定，不做行业硬编码词表。"""
    issues: List[str] = []
    states = [s for s in (journey.get("sop_states") or []) if isinstance(s, dict)]
    text = "\n".join(
        [
            str(journey.get("sop_title") or ""),
            str(journey.get("sop_description") or ""),
            *[
                " ".join(
                    [
                        str(s.get("instruction") or ""),
                        str(s.get("condition") or ""),
                        str(s.get("transition_compiler_legacy_condition") or ""),
                        " ".join(str(x) for x in _ensure_list(s.get("condition_examples"))),
                        *[
                            str(t.get("condition") or "")
                            for t in _ensure_list(s.get("transitions"))
                            if isinstance(t, dict)
                        ],
                    ]
                )
                for s in states
            ],
        ]
    )

    probe_terms: List[str] = []
    if isinstance(blueprint_entry, dict):
        probe_terms.extend(
            _business_blueprint_terms(
                blueprint_entry.get("branch_rationale"),
                blueprint_entry.get("parent_child_relation"),
                blueprint_entry.get("split_decision_reason"),
                *(_ensure_list(blueprint_entry.get("branch_activation_conditions"))[:4]),
                max_terms=16,
            )
        )
    if isinstance(context_element_entry, dict):
        for key in ("needed_tools", "needed_variables", "needed_glossary"):
            for item in _ensure_list(context_element_entry.get(key)):
                if not isinstance(item, dict):
                    continue
                probe_terms.extend(
                    _business_blueprint_terms(
                        item.get("tool_name") or item.get("name"),
                        item.get("description") or item.get("reason"),
                        max_terms=4,
                    )
                )
    unique_terms: List[str] = []
    seen: set[str] = set()
    for term in probe_terms:
        if term in seen:
            continue
        seen.add(term)
        unique_terms.append(term)
    if unique_terms:
        hit_count = sum(1 for term in unique_terms if term in text)
        min_hits = min(3, max(1, len(unique_terms) // 4))
        if hit_count < min_hits:
            issues.append(
                f"缺少业务蓝图语义锚点: 命中 {hit_count}/{len(unique_terms)}，示例要求={unique_terms[:8]}"
            )

    return len(issues) == 0, issues


def _postprocess_branch_journey_graph(
    journey: Dict[str, Any],
    pipeline_context: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], bool, List[str]]:
    """Compile transitions, validate graph; optional via child_sop_generation config."""
    cfg = resolve_child_sop_generation_cfg(pipeline_context)
    if not cfg.get("enabled", True):
        return journey, True, []
    patch_cfg = {
        "transition_compiler_enabled": cfg["transition_compiler_enabled"],
        "transition_compiler": cfg.get("transition_compiler") or {},
        "require_fork": cfg["require_fork"],
        "auto_fork": cfg["auto_fork"],
        "keep_legacy_condition": cfg.get("keep_legacy_condition", True),
    }
    ok, issues, out = validate_and_patch_branch_journey(journey, cfg=patch_cfg)
    return out, ok, issues


def _extract_node_specific_clarification_context(
    clarification_answers_text: str,
    *,
    node_id: str,
    node_name: str,
    max_len: int = 1800,
) -> str:
    """从 Step2 澄清问答中提取当前节点的高相关片段，避免整包截断导致语义丢失。"""
    raw = str(clarification_answers_text or "").strip()
    if not raw:
        return ""
    try:
        data = repair_json(raw, return_objects=True)
    except Exception:
        data = None
    lines: List[str] = []
    if isinstance(data, dict) and isinstance(data.get("questions"), list):
        node_tag = node_id.lower()
        node_name_short = (node_name or "").strip()[:20]
        for qa in data.get("questions", []):
            if not isinstance(qa, dict):
                continue
            q = str(qa.get("question") or "")
            a = str(qa.get("answer") or "")
            text = f"{q}\n{a}"
            if node_tag in text.lower() or (node_name_short and node_name_short in text):
                lines.append(f"Q: {q}\nA: {a}")
        if lines:
            return ("\n\n".join(lines))[:max_len]
    # 回退：无法结构化解析时使用原文截断
    return raw[:max_len]


def _build_private_knowledge_snippet(context: Dict[str, Any], max_items: int = 3) -> str:
    if not bool(context.get("private_knowledge_enabled", False)):
        return ""
    payload = context.get("private_knowledge") or {}
    if not isinstance(payload, dict):
        return ""
    lines: List[str] = ["## 私域知识补充（可选注入）"]
    journey_hints = payload.get("journey_hints") or []
    objections = payload.get("objections") or []
    canned_hints = payload.get("canned_response_hints") or []
    if isinstance(journey_hints, list) and journey_hints:
        lines.append("- 分支线索：")
        for item in journey_hints[:max_items]:
            if isinstance(item, dict):
                lines.append(
                    f"  - 节点={item.get('main_node', '')}, 分支={item.get('branch_type', '')}, 提示={item.get('hint', '')}"
                )
    if isinstance(objections, list) and objections:
        lines.append("- 异议模式：")
        for item in objections[:max_items]:
            if isinstance(item, dict):
                lines.append(f"  - {item.get('pattern', '')} => {item.get('response_hint', '')}")
    if isinstance(canned_hints, list) and canned_hints:
        lines.append("- 话术偏好：")
        for item in canned_hints[:max_items]:
            if isinstance(item, dict):
                lines.append(f"  - 意图={item.get('intent', '')}, 模板={item.get('template', '')}")
    if len(lines) == 1:
        return ""
    return "\n".join(lines)


def _build_user_profile_snippet(context: Dict[str, Any], max_items: int = 2) -> str:
    """读取 Step4 用户画像，提炼为 Step5 分支生成的上下文提示。"""
    output_base_dir = Path(context.get("output_base_dir", Path(context.get("output_dir", "./output")).parent))
    profile_file = output_base_dir / "step4_user_profile" / "agent_user_profiles.json"
    if not profile_file.exists():
        return ""
    try:
        data = repair_json(profile_file.read_text(encoding="utf-8"), return_objects=True) or {}
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    segments = _ensure_list(data.get("user_segments"))
    personas = _ensure_list(data.get("personas"))
    lines: List[str] = ["## 用户画像补充（来自 Step4）"]
    if segments:
        lines.append("- 用户分群：")
        for seg in segments[:max_items]:
            if not isinstance(seg, dict):
                continue
            lines.append(
                f"  - {seg.get('segment_name', '')}: {seg.get('description', '')}"
            )
    if personas:
        lines.append("- 典型画像：")
        for p in personas[:max_items]:
            if not isinstance(p, dict):
                continue
            lines.append(
                f"  - {p.get('persona_name', '')}: 目标={p.get('goals', '')}; 痛点={p.get('pain_points', '')}"
            )
    return "\n".join(lines) if len(lines) > 1 else ""


def _load_step2_result(context: Dict[str, Any]) -> Dict[str, Any]:
    output_base_dir = Path(context.get("output_base_dir", Path(context.get("output_dir", "./output")).parent))
    step2_dir = output_base_dir / "step2_objective_alignment_main_sop"
    step2_result_file = step2_dir / "result.json"
    if step2_result_file.exists():
        try:
            return repair_json(step2_result_file.read_text(encoding="utf-8"), return_objects=True) or {}
        except Exception:
            return {}
    return {}


def _norm_texts_from_guideline_dicts(gl: List[dict]) -> List[str]:
    texts: List[str] = []
    for g in gl:
        if not isinstance(g, dict):
            continue
        c = _norm_text(str(g.get("condition", "")))
        a = _norm_text(str(g.get("action", "")))
        if c:
            texts.append(c)
        if a:
            texts.append(a)
    return texts


def _load_agent_guidelines_payload(context: Dict[str, Any], step3_dir: Path) -> Tuple[List[dict], Optional[dict]]:
    """优先 context['agent_guidelines']（Step3 内存产物），否则读磁盘。"""
    payload = context.get("agent_guidelines")
    if isinstance(payload, dict) and payload.get("agent_guidelines") is not None:
        gl = [g for g in _ensure_list(payload.get("agent_guidelines")) if isinstance(g, dict)]
        return gl, payload
    file = step3_dir / "agent_guidelines.json"
    if file.exists():
        try:
            data = repair_json(file.read_text(encoding="utf-8"), return_objects=True) or {}
            if isinstance(data, dict):
                gl = [g for g in _ensure_list(data.get("agent_guidelines")) if isinstance(g, dict)]
                return gl, data
        except Exception:
            pass
    return [], None


def _load_agent_observations_payload(context: Dict[str, Any], step3_dir: Path) -> Tuple[List[dict], Optional[dict]]:
    payload = context.get("agent_observations")
    if isinstance(payload, dict) and payload.get("agent_observations") is not None:
        obs = [o for o in _ensure_list(payload.get("agent_observations")) if isinstance(o, dict)]
        return obs, payload
    file = step3_dir / "agent_observations.json"
    if file.exists():
        try:
            data = repair_json(file.read_text(encoding="utf-8"), return_objects=True) or {}
            if isinstance(data, dict):
                obs = [o for o in _ensure_list(data.get("agent_observations")) if isinstance(o, dict)]
                return obs, data
        except Exception:
            pass
    return [], None


def _load_global_guidelines(step3_dir: Path) -> Tuple[List[dict], List[str]]:
    """读取 Step3 agent_guidelines.json，返回 guidelines 列表与 action/condition 文本集合。"""
    file = step3_dir / "agent_guidelines.json"
    if not file.exists():
        return [], []
    try:
        data = repair_json(file.read_text(encoding="utf-8"), return_objects=True) or {}
    except Exception:
        return [], []
    gl = _ensure_list(data.get("agent_guidelines"))
    gl_dicts = [g for g in gl if isinstance(g, dict)]
    return gl_dicts, _norm_texts_from_guideline_dicts(gl_dicts)


def _resolve_refined_main_sop(context: Dict[str, Any], step3_dir: Path) -> Optional[Dict[str, Any]]:
    """优先 context['refined_main_sop']，便于流水线直连 Step3；CLI 续跑时回落磁盘。"""
    data = context.get("refined_main_sop")
    if isinstance(data, dict) and _ensure_list(data.get("main_sop_nodes")):
        return data
    refined_file = step3_dir / "step3_refined_main_sop.json"
    if refined_file.exists():
        try:
            disk = json.loads(refined_file.read_text(encoding="utf-8"))
            if isinstance(disk, dict) and _ensure_list(disk.get("main_sop_nodes")):
                return disk
        except Exception:
            pass
    return None


def _merge_refined_nodes_into_backbone_nodes(
    nodes: List[dict],
    refined_data: Optional[Dict[str, Any]],
) -> List[dict]:
    if not refined_data:
        return nodes
    refined_nodes = _ensure_list(refined_data.get("main_sop_nodes"))
    refined_by_id = {
        str(n.get("node_id") or "").strip(): n
        for n in refined_nodes
        if isinstance(n, dict) and str(n.get("node_id") or "").strip()
    }
    merged_nodes: List[dict] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_id = str(node.get("node_id") or "").strip()
        refined = refined_by_id.get(node_id, {})
        merged = dict(node)
        if refined:
            if refined.get("node_key_info") and not merged.get("node_key_info"):
                merged["node_key_info"] = refined.get("node_key_info")
            if refined.get("exit_condition"):
                merged["exit_condition"] = refined.get("exit_condition")
            if not merged.get("instruction") and refined.get("node_key_info"):
                merged["instruction"] = refined.get("node_key_info")
        merged_nodes.append(merged)
    return merged_nodes if merged_nodes else nodes


def _build_parlant_relation_snippet_for_node(
    *,
    node_id: str,
    context: Dict[str, Any],
    step3_dir: Path,
    max_chars: int = 3200,
) -> str:
    """基于 Step3 全局 guideline + observation，构造 Parlant 语义关系片段（condition/action、dependencies、canned bind）。"""
    gl_list, _ = _load_agent_guidelines_payload(context, step3_dir)
    obs_list, _ = _load_agent_observations_payload(context, step3_dir)
    obs_by_id = {
        str(o.get("observation_id") or "").strip(): o
        for o in obs_list
        if isinstance(o, dict) and str(o.get("observation_id") or "").strip()
    }
    nid = str(node_id).strip()
    blocks: List[str] = []
    for g in gl_list:
        if not isinstance(g, dict):
            continue
        tnodes = [str(x).strip() for x in _ensure_list(g.get("target_node_ids")) if str(x).strip()]
        if not tnodes or nid not in tnodes:
            continue
        deps = _ensure_list(g.get("dependencies"))
        dep_lines: List[str] = []
        for oid in deps:
            o = obs_by_id.get(str(oid), {})
            cond = str(o.get("condition", ""))[:280]
            dep_lines.append(f"    - {oid}: {cond}")
        cans = _ensure_list(g.get("bind_canned_response_ids"))
        gid = g.get("guideline_id", "")
        cond_g = str(g.get("condition", ""))[:520]
        act_g = str(g.get("action", ""))[:520]
        rs = g.get("relation_strength", "")
        rr = str(g.get("relation_reason", ""))[:220]
        blocks.append(
            "\n".join(
                [
                    f"- guideline_id: {gid}",
                    "  Parlant: guideline = 自然语言 condition + action；observations 仅用于 dependencies 门控。",
                    f"  condition: {cond_g}",
                    f"  action: {act_g}",
                    f"  dependencies (observation ids): {deps}",
                    *(
                        dep_lines
                        if dep_lines
                        else ["    （Step3 未提供对应 observation 定义或 id 不匹配）"]
                    ),
                    f"  bind_canned_response_ids: {cans}",
                    f"  relation_strength: {rs}; relation_reason: {rr}",
                ]
            )
        )
    header = (
        "## Step3 与本节点相关的全局规则与关系（Parlant）\n"
        "- Guidelines：When X → Do Y（自然语言 condition + action；对标 Parlant Guidelines）。\n"
        "- Observations：可检测状态/事实；guideline.dependencies 引用 observation id 作为门控（对标 Parlant Observations）。\n"
        "- Canned：bind_canned_response_ids 将固定话术绑定到 guideline（对标 Parlant Canned responses）。\n"
        "- Journeys：二级 branch 状态机叙事应与上述关系一致，勿机械复述全局话术（对标 Parlant Journeys）。\n\n"
    )
    body = "\n\n".join(blocks)
    if not body.strip():
        return (
            header
            + "（无 target_node_ids 命中本节点的 Step3 全局 guideline；"
            "分支生成仍须遵守业务描述、硬约束与可判定的 condition。）"
        )
    text = header + body
    return text[:max_chars]


def _load_existing_glossary_names(step3_dir: Path) -> List[str]:
    """读取 Step3 主术语库中的术语名，用于 Step5 分支术语防重。"""
    file = step3_dir / "step3_glossary_master.json"
    if not file.exists():
        return []
    try:
        data = repair_json(file.read_text(encoding="utf-8"), return_objects=True) or {}
    except Exception:
        return []
    terms = _ensure_list(data.get("terms"))
    names: List[str] = []
    for t in terms:
        if not isinstance(t, dict):
            continue
        n = str(t.get("name", "")).strip()
        if n:
            names.append(n)
    # 保序去重
    return list(dict.fromkeys(names))


def _heuristic_dedupe_local_guidelines(local: List[dict], global_texts: List[str]) -> List[dict]:
    """启发式去重：若 local 的 condition 或 action 与全局完全相同（规范化后），则剔除。"""
    if not global_texts:
        return local
    global_set = set(global_texts)
    kept: List[dict] = []
    for g in local:
        if not isinstance(g, dict):
            continue
        c = _norm_text(str(g.get("condition", "")))
        a = _norm_text(str(g.get("action", "")))
        if c and c in global_set:
            continue
        if a and a in global_set:
            continue
        kept.append(g)
    return kept


@dataclass
class NodeTaskOutput:
    node_id: str
    node_name: str
    journey_file: Path
    guidelines_file: Path
    glossary_file: Path
    tools_file: Path
    summary_file: Path
    observations_file: Path
    skipped_by_model: bool = False
    skip_reason: str = ""
    removed_vague_guidelines_count: int = 0
    quota_trimmed: bool = False


def _strip_branch_glossary_from_journey(journey: Dict[str, Any]) -> None:
    """子节点不生成术语时，清除 journey 内嵌的 sop_glossary_terms。"""
    if not isinstance(journey, dict):
        return
    journey.pop("sop_glossary_terms", None)
    journey["sop_glossary_terms"] = []


def _extract_embedded_branch_package(
    *,
    journey: Dict[str, Any],
    node_id: str,
    node_name: str,
    language: str,
    include_glossary: bool = True,
) -> Optional[Dict[str, Any]]:
    """从 BranchSOPGenerator 同步输出中提取 journey-scoped 元素并补齐契约字段。"""
    if not isinstance(journey, dict):
        return None
    sop_id = str(journey.get("sop_id") or "").strip()
    if not sop_id:
        return None
    raw_guidelines = [x for x in _ensure_list(journey.get("sop_scoped_guidelines")) if isinstance(x, dict)]
    raw_canned = [x for x in _ensure_list(journey.get("sop_canned_responses")) if isinstance(x, dict)]
    raw_observations = [x for x in _ensure_list(journey.get("sop_observations")) if isinstance(x, dict)]
    raw_glossary = (
        [x for x in _ensure_list(journey.get("sop_glossary_terms")) if isinstance(x, dict)]
        if include_glossary
        else []
    )
    raw_tools = [x for x in _ensure_list(journey.get("sop_tools")) if isinstance(x, dict)]
    raw_variables = [x for x in _ensure_list(journey.get("sop_variables")) if isinstance(x, dict)]
    if not any((raw_guidelines, raw_canned, raw_observations, raw_glossary, raw_tools, raw_variables)):
        return None

    guidelines: List[dict] = []
    for idx, g in enumerate(raw_guidelines, start=1):
        gid = str(g.get("guideline_id") or f"{_safe_id(sop_id)}_gl_{idx:03d}").strip()
        condition = str(g.get("condition") or "").strip()
        action = str(g.get("action") or "").strip()
        if not condition or not action:
            continue
        item = dict(g)
        item["guideline_id"] = gid
        item["scope"] = "sop_only"
        item["condition"] = condition
        item["action"] = action
        item["description"] = str(item.get("description") or "").strip()
        item["composition_mode"] = normalize_composition_mode(item.get("composition_mode"))
        item["source_sop_id"] = sop_id
        item["source_node_id"] = node_id
        item["source_node_name"] = node_name
        item["bind_canned_response_ids"] = [
            str(x).strip() for x in _ensure_list(item.get("bind_canned_response_ids")) if str(x).strip()
        ]
        item["bind_observation_ids"] = [
            str(x).strip() for x in _ensure_list(item.get("bind_observation_ids")) if str(x).strip()
        ]
        item["dependencies"] = [
            str(x).strip() for x in _ensure_list(item.get("dependencies") or item.get("bind_observation_ids")) if str(x).strip()
        ]
        guidelines.append(ensure_guideline_description(item, language=language))

    canned: List[dict] = []
    for idx, c in enumerate(raw_canned, start=1):
        cid = str(c.get("canned_response_id") or c.get("response_id") or f"{_safe_id(sop_id)}_cr_{idx:03d}").strip()
        content = str(c.get("content") or c.get("text") or "").strip()
        if not content:
            continue
        item = dict(c)
        item["canned_response_id"] = cid
        item["content"] = content
        item["language"] = str(item.get("language") or language)
        item["source_sop_id"] = sop_id
        item["source_node_id"] = node_id
        item["source_node_name"] = node_name
        item["bind_guideline_ids"] = [
            str(x).strip() for x in _ensure_list(item.get("bind_guideline_ids")) if str(x).strip()
        ]
        canned.append(item)

    observations: List[dict] = []
    for idx, o in enumerate(raw_observations, start=1):
        oid = str(o.get("observation_id") or f"{_safe_id(sop_id)}_obs_{idx:03d}").strip()
        condition = str(o.get("condition") or "").strip()
        if not condition:
            continue
        item = dict(o)
        item["observation_id"] = oid
        item["condition"] = condition
        item["source_sop_id"] = sop_id
        item["source_node_id"] = node_id
        item["source_node_name"] = node_name
        item["bind_guideline_ids"] = [
            str(x).strip() for x in _ensure_list(item.get("bind_guideline_ids")) if str(x).strip()
        ]
        observations.append(item)

    glossary_terms: List[dict] = []
    for idx, t in enumerate(raw_glossary, start=1):
        name = str(t.get("name") or "").strip()
        desc = str(t.get("description") or "").strip()
        if not name or not desc:
            continue
        item = dict(t)
        item["term_id"] = str(item.get("term_id") or f"{_safe_id(sop_id)}_term_{idx:03d}")
        item["name"] = name
        item["description"] = desc
        item["synonyms"] = [str(x).strip() for x in _ensure_list(item.get("synonyms")) if str(x).strip()]
        item["source_sop_id"] = sop_id
        item["source_node_id"] = node_id
        item["source_node_name"] = node_name
        glossary_terms.append(item)

    tools: List[dict] = []
    for idx, tool in enumerate(raw_tools, start=1):
        name = str(tool.get("tool_name") or tool.get("name") or "").strip()
        desc = str(tool.get("description") or "").strip()
        if not name or not desc:
            continue
        item = dict(tool)
        item["tool_id"] = str(item.get("tool_id") or f"{_safe_id(sop_id)}_tool_{idx:03d}")
        item["tool_name"] = name
        item["description"] = desc
        item["source_sop_id"] = sop_id
        item["source_node_id"] = node_id
        item["source_node_name"] = node_name
        item.setdefault("inputs_schema", {"type": "object", "properties": {}})
        item.setdefault("outputs_schema", {"type": "object", "properties": {}})
        tools.append(item)

    variables: List[dict] = []
    for idx, v in enumerate(raw_variables, start=1):
        name = str(v.get("name") or v.get("variable_name") or "").strip()
        desc = str(v.get("description") or "").strip()
        if not name or not desc:
            continue
        item = dict(v)
        item["name"] = name
        item["variable_id"] = str(item.get("variable_id") or f"{_safe_id(sop_id)}_var_{idx:03d}")
        item["description"] = desc
        item["source_sop_id"] = sop_id
        item["source_node_id"] = node_id
        item["source_node_name"] = node_name
        item["used_by"] = [str(x).strip() for x in _ensure_list(item.get("used_by")) if str(x).strip()]
        variables.append(item)

    if not any((guidelines, canned, observations, glossary_terms, tools, variables)):
        return None
    return {
        "sop_id": sop_id,
        "sop_title": str(journey.get("sop_title") or f"{node_name} 二级分支 Journey"),
        "remark": "BranchSOPGenerator 同步生成：与本 branch journey 状态流同源的局部元素",
        "sop_scoped_guidelines": guidelines,
        "sop_canned_responses": canned,
        "sop_observations": observations,
        "sop_glossary_terms": glossary_terms,
        "sop_tools": tools,
        "sop_variables": variables,
    }


def _context_element_entry_to_branch_package(
    *,
    context_element_entry: Dict[str, Any],
    sop_id: str,
    node_id: str,
    node_name: str,
    include_glossary: bool = True,
) -> Optional[Dict[str, Any]]:
    """将 Step3 context_element_blueprint 的节点规划转换为 Step5 局部元素包。"""
    if not isinstance(context_element_entry, dict) or not sop_id:
        return None
    tools = []
    for item in _ensure_list(context_element_entry.get("needed_tools")):
        if isinstance(item, dict):
            mapped = dict(item)
            mapped["tool_name"] = mapped.get("tool_name") or mapped.get("name")
            mapped["description"] = mapped.get("description") or mapped.get("reason") or mapped.get("availability_observation")
            tools.append(mapped)
    glossary_terms: List[dict] = []
    if include_glossary:
        for item in _ensure_list(context_element_entry.get("needed_glossary")):
            if isinstance(item, dict):
                mapped = dict(item)
                mapped["description"] = (
                    mapped.get("description")
                    or mapped.get("reason")
                    or f"{mapped.get('name', '')} 在当前分支中的业务术语"
                )
                glossary_terms.append(mapped)
    variables = []
    for item in _ensure_list(context_element_entry.get("needed_variables")):
        if isinstance(item, dict):
            mapped = dict(item)
            mapped["description"] = mapped.get("description") or mapped.get("reason") or f"{mapped.get('name', '')} 运行时变量"
            variables.append(mapped)
    journey = {
        "sop_id": sop_id,
        "sop_title": f"{node_name} 二级分支 Journey",
        "sop_tools": tools,
        "sop_variables": variables,
        "sop_glossary_terms": glossary_terms,
    }
    package = _extract_embedded_branch_package(
        journey=journey,
        node_id=node_id,
        node_name=node_name,
        language="zh-CN",
        include_glossary=include_glossary,
    )
    if package:
        package["remark"] = "Step3 context_element_blueprint 规划转换：与本 branch journey 相关的上下文元素"
    return package


def _is_empty_value(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _merge_unique_list_values(left: List[Any], right: List[Any]) -> List[Any]:
    merged: List[Any] = []
    seen = set()
    for item in [*left, *right]:
        marker = json.dumps(item, ensure_ascii=False, sort_keys=True) if isinstance(item, (dict, list)) else str(item)
        if marker in seen:
            continue
        seen.add(marker)
        merged.append(item)
    return merged


def _merge_richer_dict(left: Dict[str, Any], right: Dict[str, Any]) -> Dict[str, Any]:
    """Merge semantically identical local element records, keeping the richer fields."""
    merged = dict(left)
    for key, value in right.items():
        if _is_empty_value(value):
            continue
        current = merged.get(key)
        if _is_empty_value(current):
            merged[key] = value
        elif isinstance(current, list) and isinstance(value, list):
            merged[key] = _merge_unique_list_values(current, value)
        elif isinstance(current, str) and isinstance(value, str) and key in {"query_intent", "description", "reason"}:
            if len(value.strip()) > len(current.strip()):
                merged[key] = value
    return merged


def _merge_branch_packages(
    *packages: Optional[Dict[str, Any]],
    include_observations: bool = False,
) -> Optional[Dict[str, Any]]:
    """合并同一 branch 的 LLM 同源包与 Step3 context element 规划包。"""
    base: Optional[Dict[str, Any]] = None
    list_keys: tuple[str, ...] = (
        "sop_scoped_guidelines",
        "sop_canned_responses",
        "sop_glossary_terms",
        "sop_tools",
        "sop_variables",
    )
    if include_observations:
        list_keys = (
            "sop_scoped_guidelines",
            "sop_canned_responses",
            "sop_observations",
            "sop_glossary_terms",
            "sop_tools",
            "sop_variables",
        )
    for package in packages:
        if not isinstance(package, dict):
            continue
        if base is None:
            base = {
                "sop_id": package.get("sop_id"),
                "sop_title": package.get("sop_title"),
                "remark": package.get("remark", ""),
                **{k: [] for k in list_keys},
            }
        for key in list_keys:
            existing = base.setdefault(key, [])
            for item in _ensure_list(package.get(key)):
                if isinstance(item, dict) and item not in existing:
                    existing.append(item)
    return base


def _stabilize_local_guideline_conditions(
    guidelines: List[dict],
    *,
    node_id: str,
    node_name: str,
    journey: Dict[str, Any],
) -> List[dict]:
    """将局部 guideline 的泛化 condition 收口为可观测、节点/状态明确的条件。"""
    states = [s for s in _ensure_list((journey or {}).get("sop_states")) if isinstance(s, dict)]
    state_ids = [str(s.get("state_id") or "").strip() for s in states if str(s.get("state_id") or "").strip()]
    first_two = state_ids[:2] or ["branch_state_000", "branch_state_001"]
    state_phrase = "或".join(first_two)
    stabilized: List[dict] = []
    vague_tokens = ("任意", "任何", "相关情况", "适当时候", "用户有问题时")
    for raw in guidelines:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        condition = str(item.get("condition") or "").strip()
        if any(token in condition for token in vague_tokens):
            item["condition"] = (
                f"用户在[{node_name}]分支的{state_phrase}中，"
                "明确提出当前节点相关疑问、异议或需要补充说明"
            )
            item["condition_stabilized_from"] = condition
        stabilized.append(item)
    return stabilized


def _skipped_branch_journey_blueprint(
    *,
    main_journey_name: str,
    node_id: str,
    node_name: str,
    reason: str,
) -> Dict[str, Any]:
    """蓝图判定不需要 branch 时的占位 journey（禁止再走 fallback 覆盖）。"""
    return {
        "sop_id": build_branch_sop_id_skipped(main_journey_name, node_id),
        "sop_type": "branch",
        "parent_sop_id": f"{main_journey_name}_sop_001",
        "parent_state_id": node_id,
        "sop_title": f"{node_name} - 蓝图无需二级分支",
        "sop_description": reason or "child_journey_blueprint: needs_branch=false",
        "sop_states": [],
        "skipped_by_model": True,
        "skip_reason": reason or "child_journey_blueprint",
        "blueprint_skipped": True,
    }


def _build_branch_journey_fallback(
    *,
    main_journey_name: str,
    node_id: str,
    node_name: str,
    node_key_info: str = "",
    node_exit_condition: str = "",
    user_profile_snippet: str = "",
    business_desc: str,
) -> dict:
    """Fallback模板：当Agent动态生成失败时使用。
    
    注意：这是固化模板，输出中会标记fallback_source。
    """
    sop_id = build_branch_sop_id(main_journey_name, node_id)
    node_focus = node_key_info or node_name or "当前节点目标"
    detail_example = f"用户要求先确认{node_name}中的某个细节" if node_name else "用户要求先确认当前节点中的某个细节"
    states: List[dict] = [
        {
            "state_id": "branch_state_000",
            "state_name": "分支接管",
            "state_type": "chat",
            "instruction": (
                f"当主干节点[{node_name}]出现偏离/阻塞/特殊需求时，接管并明确分支目的。"
                f"本节点关键语义：{node_key_info or '按主SOP定义执行'}。"
            ),
            "description": (
                "Parlant Chat State：先对齐分支诉求与用户期望 outcome，必要时多轮澄清；"
                "instruction 描述意图即可，具体合规与例外由本分支 guidelines 覆盖。"
            ),
            "bind_guideline_ids": [],
            "transitions": [
                {
                    "target_state_id": "branch_state_001",
                    "condition": "用户已说明当前分支问题、需补充的信息或希望确认的结果",
                    "condition_examples": [detail_example, "用户补充了与当前节点相关的信息", "用户明确表达需要先处理的事项"],
                }
            ],
        },
        {
            "state_id": "branch_state_001",
            "state_name": "信息澄清",
            "state_type": "chat",
            "instruction": (
                "补齐完成该分支所需的最小信息与约束条件，避免超出已确认规则和权限；"
                f"优先围绕主节点退出条件推进：{node_exit_condition or '完成当前节点目标'}。"
            ),
            "bind_guideline_ids": [],
            "transitions": [
                {
                    "target_state_id": "branch_state_002",
                    "condition": "已获取用户的关键信息（至少包含：具体问题、期望结果、相关背景），且用户确认信息无误",
                    "condition_examples": ["用户回答了至少2个关键问题", "用户说：就这些了", "用户确认信息正确"],
                }
            ],
        },
        {
            "state_id": "branch_state_002",
            "state_name": "提供可执行说明",
            "state_type": "chat",
            "instruction": (
                f"基于已确认信息说明可执行处理路径、阻断原因或后续选择，并与当前业务语义一致：{node_focus[:80]}。"
                f"{' 结合用户画像做分层表达。' if user_profile_snippet else ''}"
            ),
            "bind_guideline_ids": [],
            "transitions": [
                {
                    "target_state_id": "branch_state_003",
                    "condition": "用户已理解处理路径、阻断原因或后续选择，并给出明确反馈",
                    "condition_examples": ["用户说：明白了", "用户确认下一步选择", "用户继续追问当前节点相关细节"],
                }
            ],
        },
        {
            "state_id": "branch_state_003",
            "state_name": "确认与风险提示",
            "state_type": "chat",
            "instruction": "再次确认关键点，说明必要规则、时效或结果边界；确保可满足主节点退出条件。",
            "bind_guideline_ids": [],
            "transitions": [
                {
                    "target_state_id": "branch_state_004",
                    "condition": "用户已确认理解风险提示，且分支问题已得到解决或用户明确表示可以继续主流程",
                    "condition_examples": ["用户说：好的我明白了", "用户说：没问题了，继续吧", "用户确认风险提示内容"],
                }
            ],
        },
        {
            "state_id": "branch_state_004",
            "state_name": "回归主干",
            "state_type": "chat",
            "instruction": "总结分支结论并回归主流程继续执行。",
            "is_end_state": True,
            "return_to_parent": True,
        },
    ]

    journey = {
        "sop_id": sop_id,
        "sop_type": "branch",
        "parent_sop_id": f"{main_journey_name}_sop_001",
        "parent_state_id": node_id,
        "sop_title": f"{node_name} 二级分支 Journey",
        "sop_description": "",
        "trigger_conditions": [
            {
                "trigger": f"用户在[{node_name}]节点提出特定需求或问题，需要分支处理",
                "trigger_examples": [
                    detail_example,
                    "用户说：我有个问题想先确认",
                    "用户表达与当前节点相关的补充需求",
                ],
            }
        ],
        "timeout": 900,
        "sop_states": states,
        "fallback_source": "node_semantic_template",  # 标识：节点语义驱动模板
        "fallback_warning": "此分支SOP由节点语义模板生成，已注入主节点语义与画像摘要",
    }
    act_cfg = _child_activation_cfg_from_context(None)
    act_cond, act_ex, _meta = resolve_child_activation_sync(
        journey=journey,
        journey_type="branch",
        cfg=act_cfg,
        parent_state_id=node_id,
        parent_state_summary=node_name,
        node_id=node_id,
        node_name=node_name,
        node_key_info=node_key_info,
        business_desc=business_desc,
        primary_language="zh-CN",
    )
    journey, _, _ = _postprocess_branch_journey_graph(journey, None)
    _finalize_branch_journey_parlant_shape(
        journey=journey,
        sop_data={},
        node_id=node_id,
        node_name=node_name,
        node_key_info=node_key_info,
        business_desc=business_desc,
        parent_state_id=node_id,
        sop_type="branch",
        min_conditions=1,
        activation_condition=act_cond,
        activation_examples=act_ex or None,
    )
    return journey


# Step5 分支产物对齐 Parlant：Journey（多轮状态图） vs Guideline（情境化 condition+action）
# 参考：https://www.parlant.io/docs/concepts/customization/journeys
#      https://www.parlant.io/docs/concepts/customization/guidelines
_PARLANT_BRANCH_JOURNEY_GUIDELINE_COACHING = '''
【Parlant：Journey 与 Guideline 的分工（生成时必须遵守）】
- Journey 四要素（见 https://www.parlant.io/docs/concepts/customization/journeys ）落盘后体现在：
  · Title → `parlant_journey.title`（与 `sop_title` 一致）
  · Description → `parlant_journey.description`（与 `sop_description` 一致）
  · Conditions → `parlant_journey.conditions`（字符串数组，多条 contextual queries；与 `trigger_conditions` 逐条对应）
  · States & Transitions → 理想流状态图在顶层 `sop_states`；`parlant_journey.states_and_transitions_ref` 固定为 `"sop_states"`（避免重复序列化）
  状态 instruction = Chat State 指引；引擎可自适应推进。同一状态多条外出迁移时，条件宜互斥且尽量完备。
- Guideline（本步另产出 sop_only）：情境化 condition+action；勿复述整张状态图；与全局 Step3 冲突时以全局为准。
- 运行时：匹配到的 Guideline 往往相对 state instruction 更具行为优先级（Instruction precedence）。
- Canned Response（见 https://www.parlant.io/docs/concepts/customization/canned-responses ）必须是客户可直接听到/看到的完整话术模板；content 不得写内部动作指令。
- 若输出 sop_scoped_guidelines，则每条 guideline 必须绑定一个 sop_canned_responses 中真实存在的 canned_response_id，且 canned_response.bind_guideline_ids 必须反向绑定该 guideline。
- 禁止把 guideline.action 复制到 canned_response.content；如果 action 是“暂停流程/转人工/记录/调用工具/触发策略/执行阻断”等内部动作，content 必须改写为对客户的解释、安抚、确认或下一步说明。
- canned_response.content 禁止出现“立即暂停、转由坐席、标记工单、更新变量、调用工具、执行策略、触发流程、不得、必须”等内部指令式表达；应使用“我理解您… / 我先为您说明… / 如果您愿意，我可以为您…”这类客服口吻。
'''


def _normalize_branch_state_parlant_fields(state: dict) -> None:
    """将 LLM 可能返回的 state_description 规范为 Parlant 文档中的 state description 字段。"""
    if not isinstance(state, dict):
        return
    sd = state.get("state_description")
    if sd is not None:
        s = str(sd).strip()
        if s:
            state["description"] = s
        state.pop("state_description", None)
    cleaned_examples: List[str] = []
    for raw in _ensure_list(state.get("condition_examples")):
        example = str(raw or "").strip()
        if not example:
            continue
        if _contains_machine_tokens(example) or re.search(r"[A-Za-z_]+\.[A-Za-z_]+\s*=", example):
            cleaned_examples.append("系统返回的业务校验结果显示当前条件不满足，需向用户说明原因并确认下一步")
        else:
            cleaned_examples.append(example)
    if cleaned_examples:
        state["condition_examples"] = cleaned_examples


_BRANCH_SOP_FEW_SHOT_EXAMPLE = '''
【Few-Shot 示例：跨行业多轮分支 SOP】

主节点：node_xxx 当前主流程节点
分支目的：当用户在当前主节点提出需要多轮信息澄清、确认、异常处理或下一步决策的问题时，短暂接管并在完成后回到主流程。
分支SOP节点（5个）：
1. branch_state_000 分支接管：确认用户当前诉求、触发原因和希望达成的结果
   - transition condition: 用户已说明当前分支问题或需要补充处理的事项
   - condition_examples: ["用户提出一个当前节点相关问题", "用户要求先确认某个细节"]

2. branch_state_001 必要信息澄清：只采集完成该分支所需的最小信息
   - transition condition: 必要字段、限制条件或用户偏好已被确认
   - condition_examples: ["用户补充了关键信息", "用户确认前置信息无误"]

3. branch_state_002 方案或说明提供：基于业务输入和已确认信息给出可执行说明
   - transition condition: 用户理解说明，并表达接受、拒绝、继续询问或需要转人工
   - condition_examples: ["用户说：明白了", "用户继续追问一个细节"]

4. branch_state_003 结果确认与风险边界：复述关键结果，说明必要边界或阻断条件
   - transition condition: 用户确认分支结果，或明确选择停止/转人工/稍后处理
   - condition_examples: ["用户确认下一步", "用户表示暂时不继续"]

5. branch_state_004 回归主干：总结分支结论并回归主流程
   - is_end_state: true
   - return_to_parent: true

【节点抽象度原则】
- 每个分支节点代表一个处理步骤，不是具体话术
- 节点数量控制在5-10个
- transition condition必须可判定
- Parlant：旅程为理想路径，运行时可自适应推进；多条迁移时条件宜互斥、尽量完备

'''


async def _force_generate_branch_states_when_rejected(
    *,
    agent: Any,
    node_id: str,
    node_name: str,
    node_key_info: str,
    node_exit_condition: str,
    business_desc: str,
    business_scenario: str,
    user_profile_snippet: str,
    primary_language: str,
    supported_languages: List[str],
    parlant_relation_snippet: str = "",
) -> List[dict]:
    """当模型判定无需分支时，二次强制请求最小可用分支（5节点）。"""
    language_instruction = build_final_sop_language_instruction(primary_language, supported_languages)
    prompt = f"""
请直接生成该主节点的“最小可用二级分支SOP”，不要返回 need_branch=false。

## 主节点
- node_id: {node_id}
- node_name: {node_name}
- node_key_info: {node_key_info or "（无）"}
- node_exit_condition: {node_exit_condition or "（无）"}

## 业务描述
{business_desc}

{scenario_block_markdown(business_scenario)}

## 用户画像（可选）
{user_profile_snippet or "无"}

## Step3 与本节点相关的全局规则与关系（Parlant）
{parlant_relation_snippet or "（无）"}

{_PARLANT_BRANCH_JOURNEY_GUIDELINE_COACHING}

## 强制要求
1) 必须输出 5 个状态；
2) 前4个状态包含 condition 和 condition_examples；
3) 第5个状态为回归主干结束态；
4) 可选：每条状态含 description（对 instruction 的简短展开，对标 Parlant state description）；
5) 禁止输出解释、禁止输出 need_branch 字段，只输出 JSON 数组。

## 输出格式（JSON数组）
[
  {{
    "state_name": "节点名称",
    "instruction": "节点指令",
    "description": "可选",
    "condition": "转换条件",
    "condition_examples": ["示例1","示例2"]
  }}
]

## Language
{language_instruction}
"""
    try:
        response = await agent.call_llm(
            prompt=prompt,
            context={
                "node_id": node_id,
                "node_name": node_name,
                "node_key_info": node_key_info,
                "node_exit_condition": node_exit_condition,
                "business_desc": business_desc,
                "business_scenario": business_scenario,
            },
        )
        data = repair_json((response or "").strip(), return_objects=True)
        if not isinstance(data, list):
            return []
        valid = [x for x in data if isinstance(x, dict)]
        if len(valid) < 5:
            return []
        return valid[:8]
    except Exception:
        return []


async def _generate_branch_journey_via_agent(
    *,
    main_journey_name: str,
    node_id: str,
    node_name: str,
    node_key_info: str = "",
    node_exit_condition: str = "",
    business_desc: str,
    business_scenario: str = "",
    private_knowledge_snippet: str,
    user_profile_snippet: str = "",
    main_sop_markdown: str = "",
    clarification_answers_text: str = "",
    deep_research_results: str = "",
    parlant_relation_snippet: str = "",
    node_contract: Dict[str, Any] | None = None,
    child_generation_anchor: Dict[str, Any] | None = None,
    must_generate_branch: bool = False,
    blueprint_entry: Dict[str, Any] | None = None,
    context_element_entry: Dict[str, Any] | None = None,
    blueprint_plan_snippet: str = "",
    context_element_plan_snippet: str = "",
    primary_language: str,
    supported_languages: List[str],
    orchestrator,
    pipeline_context: Optional[Dict[str, Any]] = None,
) -> dict:
    """通过Agent动态生成分支SOP。
    
    策略：
    1. 先让模型判断该主节点是否需要二级分支
    2. 如果需要，让模型生成完整JSON
    3. 如果不需要，返回空标记，跳过该节点
    4. 失败时使用模板填空模式
    5. 所有fallback输出都会标记fallback_source字段
    """
    
    language_instruction = build_final_sop_language_instruction(primary_language, supported_languages)
    branch_glossary_on = branch_glossary_enabled(context=pipeline_context)
    branch_glossary_prompt_line = (
        ""
        if branch_glossary_on
        else (
            "16. **sop_glossary_terms 必须返回空数组 []**（系统策略：子节点不生成专属术语，统一使用 Step3 全局 glossary_master）。\n"
        )
    )
    node_specific_clarification = _extract_node_specific_clarification_context(
        clarification_answers_text,
        node_id=node_id,
        node_name=node_name,
    )
    hard_requirements = _build_node_must_cover_requirements(
        node_id,
        business_desc,
        blueprint_entry=blueprint_entry,
        context_element_entry=context_element_entry,
        node_specific_clarification=node_specific_clarification,
    )
    prompt = f'''
请根据以下信息，判断是否需要为该主节点生成二级分支SOP。

## 业务描述
{business_desc}

{scenario_block_markdown(business_scenario)}

## 私域知识（可选）
{private_knowledge_snippet or "无"}

## 用户画像（可选）
{user_profile_snippet or "无"}

## Step1 人工确认主SOP（可选）
{(main_sop_markdown or "无")[:1200]}

## Step2 澄清问答（可选）
{(clarification_answers_text or "无")[:1200]}

## Step2 节点级澄清（高优先级，必须优先遵循）
{node_specific_clarification or "无"}

## Deep Research（可选）
{(deep_research_results or "无")[:1200]}

## Step3 与本节点相关的全局规则与关系（Parlant）
{parlant_relation_snippet or "（无）"}

## 主节点信息
- node_id: {node_id}
- node_name: {node_name}
- node_key_info: {node_key_info or "（无）"}
- node_exit_condition: {node_exit_condition or "（无）"}

## 节点契约（来自 Step3）
{json.dumps(node_contract or {}, ensure_ascii=False)}

## 子流程生成锚点（来自 Step3）
{json.dumps(child_generation_anchor or {}, ensure_ascii=False)}

## Step3 主–子流程统一规划（高优先级，必须与之一致）
{(blueprint_plan_snippet or "（未提供蓝图条目；按其余信息判断）")[:2800]}

## Step3 Context Element Blueprint（Tools/Glossary/Variables；高优先级，按需生成，禁止凑数）
{(context_element_plan_snippet or "（未提供上下文元素蓝图；仅在业务确实需要时生成局部元素）")[:3200]}

## 必须覆盖要求（硬约束）
{json.dumps(hard_requirements, ensure_ascii=False)}

## 判断标准
请根据以下标准判断是否需要生成二级分支：
1. 该主节点是否有复杂的子流程需要展开？（例如：需要多步骤处理、需要收集多个信息、需要多次确认）
2. 该主节点是否可能触发用户特殊需求或问题？（例如：用户可能需要详细解释、可能有异议需要处理）
3. 该主节点是否有明显的分支场景？（例如：成功/失败分支、同意/拒绝分支、不同选项分支）

如果以上条件都不满足，说明该主节点足够简单，不需要二级分支，请返回 need_branch: false。
{"注意：该节点被标记为必须生成分支，不允许返回 need_branch=false。" if must_generate_branch else ""}

{_PARLANT_BRANCH_JOURNEY_GUIDELINE_COACHING}

## Few-Shot 示例
{_BRANCH_SOP_FEW_SHOT_EXAMPLE}

## 输出格式（JSON）
如果需要生成二级分支：
{{
  "need_branch": true,
  "reason": "需要二级分支的原因",
  "sop_title": "分支 Journey 标题（对标 Parlant Title：短名称，与其它 journey 区分）",
  "sop_description": "2-5句：对标 Parlant Description——目的、边界、成功/结束条件、与主干节点「{node_name}」的关系",
  "journey_conditions": [
    "对标 Parlant Conditions：恰好 1 条 contextual query——何种对话上下文应激活本 branch journey（自然语言、可判定）；多种子场景差异写在 sop_states 的 condition/condition_examples，不要拆成多条 conditions"
  ],
  "journey_activation_condition": "可选：若仅写一条激活语义，将与 journey_conditions 合并去重",
  "journey_activation_triggers": ["可选：与 journey_conditions 合并的去重补充表述"],
  "journey_activation_trigger_examples": ["激活条件的用户原话或简短示例1", "示例2"],
  "sop_states": [
    {{
      "state_name": "节点名称",
      "instruction": "当前 Chat State 的对话指引（理想路径上的行为，简洁可执行）",
      "description": "可选：对 instruction 的展开说明，便于引擎理解（对标 Parlant state description）",
      "condition": "转换到下一节点的条件（条件迁移；宜可判定、与业务相关）",
      "condition_examples": ["示例1", "示例2"]
    }}
  ],
  "sop_scoped_guidelines": [
    {{
      "guideline_id": "可选；若为空系统会补齐",
      "condition": "必须贴合本 branch 的具体触发场景或某个 state 的风险/例外",
      "action": "必须是运行时可执行规则，不要复述整张状态表",
      "bind_canned_response_ids": ["可选：绑定下方 canned_response_id"],
      "bind_observation_ids": ["可选：绑定下方 observation_id"],
      "related_state_ids": ["branch_state_001"]
    }}
  ],
  "sop_canned_responses": [
    {{
      "canned_response_id": "可选；若为空系统会补齐",
      "content": "面向客户的可直接复用完整话术；必须是客服可直接说出口的内容，不得复制 guideline.action，不得写内部动作指令",
      "bind_guideline_ids": ["可选：绑定上方 guideline_id"]
    }}
  ],
  "sop_observations": [
    {{
      "observation_id": "可选；若为空系统会补齐",
      "condition": "可观测的用户行为/话语/上下文，用于触发本 branch 内 guideline",
      "bind_guideline_ids": ["可选：绑定上方 guideline_id"]
    }}
  ],
  "sop_glossary_terms": [
    {{
      "name": "可选：本 branch 独有业务术语",
      "description": "该术语在本 branch 场景下的定义",
      "synonyms": ["同义词"]
    }}
  ],
  "sop_tools": [
    {{
      "tool_name": "可选：动作型工具名",
      "description": "该工具执行什么动作，何时可用",
      "availability_observation": "必须说明由哪个 observation/guideline/state 带入",
      "consequential": false,
      "inputs_schema": {{"type": "object", "properties": {{}}}},
      "outputs_schema": {{"type": "object", "properties": {{}}}}
    }}
  ],
  "sop_variables": [
    {{
      "name": "可选：运行时变量名",
      "description": "该客户/会话变量如何影响本 branch 决策",
      "source": "manual | tool:<tool_name>",
      "used_by": ["state_transition", "guideline_condition"]
    }}
  ],
  "relationship_map": [
    {{
      "state_id": "branch_state_001",
      "guideline_ids": ["..."],
      "canned_response_ids": ["..."],
      "observation_ids": ["..."],
      "reason": "这些元素为什么服务于该状态/场景"
    }}
  ]
}}

如果不需要生成二级分支：
{{
  "need_branch": false,
  "reason": "不需要二级分支的原因（例如：该节点流程简单，无需展开；该节点是终点节点，无需分支等）"
}}

## 重要提示
1. **journey_conditions** 恰好 **1 条** activation contextual query（与 Parlant Quickstart 一致）；子场景/多入口语义写在 **sop_states** 转移条件中，禁止拆成 2–5 条并列 conditions
2. 节点数量：5-8个（严格控制）
3. 非结束节点须包含：state_name, instruction, condition, condition_examples；可选 description 切忌堆砌话术脚本
4. 最后一个节点不需要 condition（为回归主干结束态）
5. 节点必须与主节点[{node_name}]的业务场景相关；instruction 描述步骤意图即可，细则交给后续 sop_only guidelines 处理合规/例外
6. 多条外出迁移时条件宜互斥且尽量完备（Parlant 最佳实践）
7. 如果确实没有需要展开的内容，请诚实返回 need_branch: false，不要强行生成无意义的内容
8. 必须覆盖“必须覆盖要求（硬约束）”中的内容；若无法覆盖则视为无效输出
9. 必须优先遵循“Step2 节点级澄清（高优先级）”，不得用通用模板替代
10. 必须生成 sop_scoped_guidelines / sop_canned_responses（与本 branch 同源）；**禁止生成 sop_observations**，该字段必须省略或返回空数组 []。
11. canned response 必须是客户可见话术；guideline 必须是 condition+action 行为规则；observation 必须是可观测触发条件。
12. 若输出任意 guideline，必须同步输出与其绑定的 canned response；canned_response.content 必须是客户可直接听到/看到的话术模板，不得等同或近似复制 guideline.action。
13. 若 guideline.action 是内部动作（如“暂停信息采集、转人工、记录、调用工具、触发策略、执行阻断、标记工单”），canned_response.content 必须改写为客户口吻，例如：“我理解您对这个推荐有疑问。为了确保说明准确合规，我先为您说明推荐依据；如果您希望进一步确认，我也可以为您转接人工坐席。”
14. canned_response.content 禁止使用内部指令式表达：立即暂停、转由坐席、标记工单、更新变量、调用工具、执行策略、触发流程、不得、必须。
15. Tools/Glossary/Variables 也必须按需生成：Tool 是动作，Glossary 是业务概念定义，Variable 是运行时客户/会话状态。三者不需要时必须返回空数组，不允许为了完整性生成无关元素。
{branch_glossary_prompt_line}
请只输出JSON，不要输出其他内容。

## Language
{language_instruction}
'''

    try:
        await orchestrator.initialize_agent(agent_type="CoordinatorAgent", agent_name="BranchSOPGenerator")
        agent = orchestrator.agents.get("BranchSOPGenerator")
        if not agent:
            logger.warning("无法获取BranchSOPGenerator agent实例，使用fallback模板填空模式")
            return await _generate_branch_journey_via_fallback(
                main_journey_name=main_journey_name,
                node_id=node_id,
                node_name=node_name,
                node_key_info=node_key_info,
                node_exit_condition=node_exit_condition,
                business_desc=business_desc,
                business_scenario=business_scenario,
                private_knowledge_snippet=private_knowledge_snippet,
                user_profile_snippet=user_profile_snippet,
                primary_language=primary_language,
                supported_languages=supported_languages,
                parlant_relation_snippet=parlant_relation_snippet,
                blueprint_entry=blueprint_entry,
                context_element_entry=context_element_entry,
                agent=None,
            )
        
        legacy_sys = (
            "你是 Parlant 二级分支（branch）客服旅程设计专家。"
            "根据用户消息输出单个 JSON 对象（不要 markdown），字段须符合提示中的 need_branch / sop_states 等结构；"
            "禁止输出任务分解、辩论记录或与 branch SOP 无关的协调员文案。"
        )
        response = await call_branch_llm(
            orchestrator=orchestrator,
            system_prompt=legacy_sys,
            user_prompt=prompt,
            context={
                "business_desc": business_desc,
                "business_scenario": business_scenario,
                "node_id": node_id,
                "node_name": node_name,
                "node_key_info": node_key_info,
                "node_exit_condition": node_exit_condition,
                "main_sop_markdown": main_sop_markdown,
                "clarification_answers_text": clarification_answers_text,
                "deep_research_results": deep_research_results,
                "legacy_branch_sop": True,
            },
        )
        
        if not response:
            logger.warning("Agent call_llm返回空响应，使用fallback模板填空模式")
            return await _generate_branch_journey_via_fallback(
                main_journey_name=main_journey_name,
                node_id=node_id,
                node_name=node_name,
                node_key_info=node_key_info,
                node_exit_condition=node_exit_condition,
                business_desc=business_desc,
                business_scenario=business_scenario,
                private_knowledge_snippet=private_knowledge_snippet,
                user_profile_snippet=user_profile_snippet,
                primary_language=primary_language,
                supported_languages=supported_languages,
                parlant_relation_snippet=parlant_relation_snippet,
                blueprint_entry=blueprint_entry,
                context_element_entry=context_element_entry,
                agent=agent,
            )

        sop_data = repair_json(response.strip(), return_objects=True)
        
        if not isinstance(sop_data, dict):
            logger.warning("Agent返回的结果不是有效JSON对象，使用fallback模板填空模式")
            return await _generate_branch_journey_via_fallback(
                main_journey_name=main_journey_name,
                node_id=node_id,
                node_name=node_name,
                node_key_info=node_key_info,
                node_exit_condition=node_exit_condition,
                business_desc=business_desc,
                business_scenario=business_scenario,
                private_knowledge_snippet=private_knowledge_snippet,
                user_profile_snippet=user_profile_snippet,
                primary_language=primary_language,
                supported_languages=supported_languages,
                parlant_relation_snippet=parlant_relation_snippet,
                blueprint_entry=blueprint_entry,
                context_element_entry=context_element_entry,
                agent=agent,
            )

        need_branch = sop_data.get("need_branch", True)
        if need_branch is False:
            reason = sop_data.get("reason", "模型判断不需要二级分支")
            logger.info(f"【模型决策】主节点[{node_name}]不需要二级分支。原因: {reason}")
            return {
                "sop_id": build_branch_sop_id_skipped(main_journey_name, node_id),
                "sop_type": "branch",
                "parent_sop_id": f"{main_journey_name}_sop_001",
                "parent_state_id": node_id,
                "sop_title": f"{node_name} - 无需二级分支",
                "sop_description": f"模型判断该节点不需要二级分支: {reason}",
                "sop_states": [],
                "skipped_by_model": True,
                "skip_reason": reason,
            }
        
        if "sop_states" not in sop_data and isinstance(sop_data.get("states"), list):
            sop_data["sop_states"] = sop_data["states"]
        if "sop_states" not in sop_data:
            logger.warning("Agent返回的结果不包含sop_states，使用fallback模板填空模式")
            return await _generate_branch_journey_via_fallback(
                main_journey_name=main_journey_name,
                node_id=node_id,
                node_name=node_name,
                node_key_info=node_key_info,
                node_exit_condition=node_exit_condition,
                business_desc=business_desc,
                business_scenario=business_scenario,
                private_knowledge_snippet=private_knowledge_snippet,
                user_profile_snippet=user_profile_snippet,
                primary_language=primary_language,
                supported_languages=supported_languages,
                parlant_relation_snippet=parlant_relation_snippet,
                blueprint_entry=blueprint_entry,
                context_element_entry=context_element_entry,
                agent=agent,
            )

        states = [s for s in sop_data.get("sop_states", []) if isinstance(s, dict)]
        if not (5 <= len(states) <= 10):
            logger.warning(f"Agent生成的节点数量{len(states)}不在5-10范围内，使用fallback模板填空模式")
            return await _generate_branch_journey_via_fallback(
                main_journey_name=main_journey_name,
                node_id=node_id,
                node_name=node_name,
                node_key_info=node_key_info,
                node_exit_condition=node_exit_condition,
                business_desc=business_desc,
                business_scenario=business_scenario,
                private_knowledge_snippet=private_knowledge_snippet,
                user_profile_snippet=user_profile_snippet,
                primary_language=primary_language,
                supported_languages=supported_languages,
                parlant_relation_snippet=parlant_relation_snippet,
                blueprint_entry=blueprint_entry,
                context_element_entry=context_element_entry,
                agent=agent,
            )

        for i, state in enumerate(states):
            _normalize_branch_state_parlant_fields(state)
            state["state_id"] = f"branch_state_{i:03d}"
            state["state_type"] = "chat"
            state["bind_guideline_ids"] = []
            if not str(state.get("state_name") or "").strip():
                state["state_name"] = suggest_branch_state_name(
                    i, str(state.get("instruction") or "")
                )
            if i == len(states) - 1:
                state["is_end_state"] = True
                state["return_to_parent"] = True
        
        sop_id = build_branch_sop_id(main_journey_name, node_id)
        journey = {
            "sop_id": sop_id,
            "sop_type": "branch",
            "parent_sop_id": f"{main_journey_name}_sop_001",
            "parent_state_id": node_id,
            "sop_title": sop_data.get("sop_title", f"{node_name} 二级分支 Journey"),
            "sop_description": "",
            "trigger_conditions": [
                {
                    "trigger": f"用户在[{node_name}]节点提出特定需求或问题，需要分支处理",
                    "trigger_examples": ["用户表达特殊需求", "用户提出问题", "用户需要额外帮助"],
                }
            ],
            "timeout": 900,
            "sop_states": states,
            "fallback_source": None,  # 标识：非fallback生成
        }
        for embedded_key in (
            "sop_scoped_guidelines",
            "sop_canned_responses",
            "sop_observations",
                "sop_glossary_terms",
                "sop_tools",
                "sop_variables",
            "relationship_map",
        ):
            if isinstance(sop_data.get(embedded_key), list):
                journey[embedded_key] = sop_data.get(embedded_key)

        journey, graph_ok, graph_issues = _postprocess_branch_journey_graph(
            journey, pipeline_context
        )
        if not graph_ok:
            logger.warning(
                "分支图结构校验未通过(node=%s): %s，使用fallback模板填空模式",
                node_id,
                "; ".join(graph_issues[:6]),
            )
            return await _generate_branch_journey_via_fallback(
                main_journey_name=main_journey_name,
                node_id=node_id,
                node_name=node_name,
                node_key_info=node_key_info,
                node_exit_condition=node_exit_condition,
                business_desc=business_desc,
                business_scenario=business_scenario,
                private_knowledge_snippet=private_knowledge_snippet,
                user_profile_snippet=user_profile_snippet,
                main_sop_markdown=main_sop_markdown,
                clarification_answers_text=clarification_answers_text,
                deep_research_results=deep_research_results,
                parlant_relation_snippet=parlant_relation_snippet,
                blueprint_entry=blueprint_entry,
                context_element_entry=context_element_entry,
                primary_language=primary_language,
                supported_languages=supported_languages,
                agent=agent,
                pipeline_context=pipeline_context,
            )

        act_cfg = _child_activation_cfg_from_context(pipeline_context)
        await finalize_child_journey_with_activation(
            journey=journey,
            sop_data=sop_data,
            journey_type="branch",
            orchestrator=orchestrator,
            context=_activation_context_for_step5(
                pipeline_context, deep_research_results=deep_research_results
            ),
            activation_cfg=act_cfg,
            node_id=node_id,
            node_name=node_name,
            node_key_info=node_key_info,
            business_desc=business_desc,
            business_scenario=business_scenario,
            parent_state_id=node_id,
            parent_state_summary=node_name or node_key_info,
            primary_language=primary_language,
            min_conditions=1,
        )
        raw_jc = sop_data.get("journey_conditions") if isinstance(sop_data.get("journey_conditions"), list) else []
        if len([x for x in raw_jc if str(x).strip()]) > 1:
            issues = journey.setdefault("integration_issues", [])
            if isinstance(issues, list):
                issues.append(
                    {
                        "code": "branch_conditions_merged",
                        "message": "LLM 输出多条 journey_conditions，已合并为单条 activation condition",
                    }
                )

        semantic_ok, semantic_issues = _branch_semantic_quality_check(
            node_id=node_id,
            journey=journey,
            business_desc=business_desc,
            blueprint_entry=blueprint_entry,
            context_element_entry=context_element_entry,
        )
        if not semantic_ok:
            sop_cfg = resolve_child_sop_generation_cfg(pipeline_context)
            issues = journey.setdefault("integration_issues", [])
            if isinstance(issues, list):
                for msg in semantic_issues:
                    issues.append({"code": "branch_semantic_anchor_miss", "message": msg})
            if sop_cfg.get("semantic_fail_closed", False):
                logger.warning(
                    "分支语义门禁未通过(node=%s): %s，使用fallback模板填空模式",
                    node_id,
                    "; ".join(semantic_issues),
                )
                return await _generate_branch_journey_via_fallback(
                    main_journey_name=main_journey_name,
                    node_id=node_id,
                    node_name=node_name,
                    node_key_info=node_key_info,
                    node_exit_condition=node_exit_condition,
                    business_desc=business_desc,
                    business_scenario=business_scenario,
                    private_knowledge_snippet=private_knowledge_snippet,
                    user_profile_snippet=user_profile_snippet,
                    main_sop_markdown=main_sop_markdown,
                    clarification_answers_text=clarification_answers_text,
                    deep_research_results=deep_research_results,
                    parlant_relation_snippet=parlant_relation_snippet,
                    blueprint_entry=blueprint_entry,
                    context_element_entry=context_element_entry,
                    primary_language=primary_language,
                    supported_languages=supported_languages,
                    agent=agent,
                    pipeline_context=pipeline_context,
                )
            logger.warning(
                "分支语义门禁未通过(node=%s)，保留 LLM 图并记录 integration_issues: %s",
                node_id,
                "; ".join(semantic_issues),
            )

        logger.info(
            "Agent动态生成分支SOP成功，节点数: %s",
            len(journey.get("sop_states") or []),
        )
        return journey
        
    except Exception as e:
        logger.warning(f"Agent动态生成分支SOP失败: {e}，使用fallback模板填空模式")
        return await _generate_branch_journey_via_fallback(
            main_journey_name=main_journey_name,
            node_id=node_id,
            node_name=node_name,
            node_key_info=node_key_info,
            node_exit_condition=node_exit_condition,
            business_desc=business_desc,
            business_scenario=business_scenario,
            private_knowledge_snippet=private_knowledge_snippet,
            user_profile_snippet=user_profile_snippet,
            primary_language=primary_language,
            supported_languages=supported_languages,
            parlant_relation_snippet=parlant_relation_snippet,
            blueprint_entry=blueprint_entry,
            context_element_entry=context_element_entry,
            agent=orchestrator.agents.get("CoordinatorAgent") if orchestrator.agents else None,
        )


async def _generate_branch_journey_via_fallback(
    *,
    main_journey_name: str,
    node_id: str,
    node_name: str,
    node_key_info: str = "",
    node_exit_condition: str = "",
    business_desc: str,
    business_scenario: str = "",
    private_knowledge_snippet: str = "",
    user_profile_snippet: str = "",
    main_sop_markdown: str = "",
    clarification_answers_text: str = "",
    deep_research_results: str = "",
    parlant_relation_snippet: str = "",
    blueprint_entry: Dict[str, Any] | None = None,
    context_element_entry: Dict[str, Any] | None = None,
    primary_language: str = "zh-CN",
    supported_languages: List[str] | None = None,
    agent: Any = None,
    pipeline_context: Optional[Dict[str, Any]] = None,
) -> dict:
    """Fallback模板填空模式：让模型只填写关键字段。"""
    logger.warning("=" * 60)
    logger.warning(f"【FALLBACK模式】使用模板填空模式生成分支SOP - {node_name}")
    logger.warning("=" * 60)
    
    language_instruction = build_final_sop_language_instruction(primary_language, supported_languages or [primary_language])
    node_specific_clarification = _extract_node_specific_clarification_context(
        clarification_answers_text,
        node_id=node_id,
        node_name=node_name,
    )
    hard_requirements = _build_node_must_cover_requirements(
        node_id,
        business_desc,
        blueprint_entry=blueprint_entry,
        context_element_entry=context_element_entry,
        node_specific_clarification=node_specific_clarification,
    )
    fallback_prompt = f'''
请根据以下信息，生成分支SOP的关键字段。

## 业务描述
{business_desc}

{scenario_block_markdown(business_scenario)}

## 私域知识（可选）
{private_knowledge_snippet or "无"}

## 用户画像（可选）
{user_profile_snippet or "无"}

## Step1 人工确认主SOP（可选）
{(main_sop_markdown or "无")[:1200]}

## Step2 澄清问答（可选）
{(clarification_answers_text or "无")[:1200]}

## Step2 节点级澄清（高优先级，必须优先遵循）
{node_specific_clarification or "无"}

## Deep Research（可选）
{(deep_research_results or "无")[:1200]}

## Step3 与本节点相关的全局规则与关系（Parlant）
{parlant_relation_snippet or "（无）"}

## 主节点
- node_name: {node_name}
- node_key_info: {node_key_info or "（无）"}
- node_exit_condition: {node_exit_condition or "（无）"}

## 必须覆盖要求（硬约束）
{json.dumps(hard_requirements, ensure_ascii=False)}

{_PARLANT_BRANCH_JOURNEY_GUIDELINE_COACHING}

## 任务
请生成5-6个分支SOP节点，每个节点只需要提供：
1. state_name: 节点名称（简洁，4-8个字）
2. instruction: 节点指令（一句话描述）
3. condition: 转换到下一节点的条件
4. condition_examples: 判定示例（1-2个）

## 输出格式（JSON数组）
[
  {{
    "state_name": "节点名称",
    "instruction": "节点指令",
    "condition": "转换条件",
    "condition_examples": ["示例1"]
  }}
]

注意：
- 节点数量控制在5-6个
- 最后一个节点不需要condition
- 可选 description：简要展开 instruction（Parlant state description）
- 只输出JSON数组
- 必须覆盖“必须覆盖要求（硬约束）”，否则输出无效

## Language
{language_instruction}
'''
    
    states_data = None
    
    if agent:
        try:
            response = await agent.call_llm(
                prompt=fallback_prompt,
                context={
                    "business_desc": business_desc,
                    "business_scenario": business_scenario,
                    "node_name": node_name,
                    "node_key_info": node_key_info,
                    "node_exit_condition": node_exit_condition,
                    "user_profile_snippet": user_profile_snippet,
                },
            )
            if response:
                states_data = repair_json(response.strip(), return_objects=True)
        except Exception as e:
            logger.warning(f"Fallback模式LLM调用失败: {e}")
    
    if not states_data or not isinstance(states_data, list):
        logger.warning("Fallback模式LLM未返回有效数据，使用完全固化模板")
        return _build_branch_journey_fallback(
            main_journey_name=main_journey_name,
            node_id=node_id,
            node_name=node_name,
            node_key_info=node_key_info,
            node_exit_condition=node_exit_condition,
            user_profile_snippet=user_profile_snippet,
            business_desc=business_desc,
        )
    
    if not (5 <= len(states_data) <= 10):
        logger.warning(f"Fallback模式节点数量{len(states_data)}不在范围内，使用完全固化模板")
        return _build_branch_journey_fallback(
            main_journey_name=main_journey_name,
            node_id=node_id,
            node_name=node_name,
            node_key_info=node_key_info,
            node_exit_condition=node_exit_condition,
            user_profile_snippet=user_profile_snippet,
            business_desc=business_desc,
        )
    
    states = []
    for i, state_data in enumerate(states_data):
        if not isinstance(state_data, dict):
            continue
        _normalize_branch_state_parlant_fields(state_data)
        state = {
            "state_id": f"branch_state_{i:03d}",
            "state_name": state_data.get("state_name", f"节点{i+1}"),
            "state_type": "chat",
            "instruction": state_data.get("instruction", ""),
            "bind_guideline_ids": [],
        }
        desc = str(state_data.get("description") or "").strip()
        if desc:
            state["description"] = desc
        
        if i < len(states_data) - 1:
            state["transitions"] = [
                {
                    "target_state_id": f"branch_state_{i+1:03d}",
                    "condition": state_data.get("condition", ""),
                    "condition_examples": state_data.get("condition_examples", []),
                }
            ]
        else:
            state["is_end_state"] = True
            state["return_to_parent"] = True
        
        states.append(state)
    
    if len(states) < 5:
        logger.warning(f"Fallback模式有效节点不足5个，使用完全固化模板")
        return _build_branch_journey_fallback(
            main_journey_name=main_journey_name,
            node_id=node_id,
            node_name=node_name,
            node_key_info=node_key_info,
            node_exit_condition=node_exit_condition,
            user_profile_snippet=user_profile_snippet,
            business_desc=business_desc,
        )
    
    sop_id = build_branch_sop_id(main_journey_name, node_id)
    journey = {
        "sop_id": sop_id,
        "sop_type": "branch",
        "parent_sop_id": f"{main_journey_name}_sop_001",
        "parent_state_id": node_id,
        "sop_title": f"{node_name} 二级分支 Journey",
        "sop_description": "",
        "trigger_conditions": [
            {
                "trigger": f"用户在[{node_name}]节点提出特定需求或问题，需要分支处理",
                "trigger_examples": ["用户表达特殊需求", "用户提出问题"],
            }
        ],
        "timeout": 900,
        "sop_states": states,
        "fallback_source": "template_fill_mode",  # 标识：fallback模板填空模式
        "fallback_warning": "此分支SOP由fallback模板填空模式生成",
    }
    journey, _graph_ok, _graph_issues = _postprocess_branch_journey_graph(
        journey, pipeline_context
    )
    act_cfg = _child_activation_cfg_from_context(pipeline_context)
    act_cond, act_ex, _meta = resolve_child_activation_sync(
        journey=journey,
        journey_type="branch",
        cfg=act_cfg,
        parent_state_id=node_id,
        parent_state_summary=node_name,
        node_id=node_id,
        node_name=node_name,
        node_key_info=node_key_info,
        business_desc=business_desc,
        business_scenario=business_scenario,
        primary_language=primary_language,
    )
    _finalize_branch_journey_parlant_shape(
        journey=journey,
        sop_data={},
        node_id=node_id,
        node_name=node_name,
        node_key_info=node_key_info,
        business_desc=business_desc,
        parent_state_id=node_id,
        sop_type="branch",
        primary_language=primary_language,
        min_conditions=1,
        activation_condition=act_cond,
        activation_examples=act_ex or None,
    )
    
    logger.warning(
        "【FALLBACK模式】分支SOP生成完成，节点数: %s",
        len(journey.get("sop_states") or []),
    )
    
    return journey


def _build_local_guidelines(*, main_journey_name: str, node_id: str, node_name: str, language: str) -> dict:
    prefix = f"{_safe_id(main_journey_name)}_{_safe_id(node_id)}"
    cr_takeover = f"{prefix}_cr_takeover_001"
    cr_no_overpromise = f"{prefix}_cr_no_overpromise_002"
    cr_return_main = f"{prefix}_cr_return_main_003"
    cr_clarify_evidence = f"{prefix}_cr_clarify_evidence_004"
    cr_privacy_min = f"{prefix}_cr_privacy_min_005"
    gl_takeover = f"{prefix}_branch_takeover_001"
    gl_no_overpromise = f"{prefix}_branch_no_overpromise_002"
    gl_return_main = f"{prefix}_branch_return_main_003"
    gl_clarify_evidence = f"{prefix}_branch_clarify_evidence_004"
    gl_privacy_min = f"{prefix}_branch_privacy_min_005"
    source_sop_id = f"{main_journey_name}__branch_{node_id}"
    obs_user_needs_detail = f"{prefix}_obs_user_needs_detail_001"
    obs_user_hesitant = f"{prefix}_obs_user_hesitant_001"
    obs_user_ready_proceed = f"{prefix}_obs_user_ready_proceed_001"
    obs_branch_completed = f"{prefix}_obs_branch_completed_001"

    is_en = language == "en-US"
    takeover_content = (
        f"Let me quickly confirm your top priority in '{node_name}'. "
        "I will ask 1-2 key questions and handle it first."
        if is_en
        else f"我先确认一下：您现在在「{node_name}」这个环节，主要希望我优先帮您处理哪一点？我可以用 1-2 个问题快速确认。"
    )
    no_overpromise_content = (
        "I will explain as clearly as possible, but any final result or interpretation "
        "must follow official terms, system records, or manual verification."
        if is_en
        else "我会尽力为您说明，但涉及具体结果/最终解释仍需以正式条款、系统记录或人工核验为准，避免造成误解。"
    )
    return_main_content = (
        f"Great, your '{node_name}' issue is handled. Let's continue the main flow."
        if is_en
        else f"好的，关于「{node_name}」的问题已经处理完毕。我们继续主流程吧。"
    )
    clarify_evidence_content = (
        "You can verify this via official channels or policy terms. "
        "I can share the exact lookup path or send supporting materials."
        if is_en
        else "您提到的信息可以在我们的官方网站或正式条款中查到，我可以为您提供具体的查询方式或发送相关材料给您。"
    )
    privacy_min_content = (
        "To continue your request, I need to confirm only the minimum required information. "
        "It will be used for this service only and kept confidential. Is that okay?"
        if is_en
        else "为了继续处理您的请求，我需要确认几个必要信息。这些信息仅用于本次服务，我们会严格保密。请问您方便提供吗？"
    )
    parlant_gl_remark = (
        "Parlant: journey-scoped (sop_only) rule — condition+action; when matched, often overrides rigid step-following; "
        "do not restate the entire branch state chart in action."
        if is_en
        else "Parlant：本分支 journey 内 sop_only 规则（condition+action）；匹配时常优先于机械逐步执行状态 instruction；"
        "action 勿复述整张 sop_states 状态表。"
    )

    sop_canned_responses: List[dict] = [
        {
            "canned_response_id": cr_takeover,
            "content": takeover_content,
            "language": language,
            "bind_guideline_ids": [gl_takeover],
            "source_sop_id": source_sop_id,
            "source_node_id": node_id,
            "source_node_name": node_name,
        },
        {
            "canned_response_id": cr_no_overpromise,
            "content": no_overpromise_content,
            "language": language,
            "bind_guideline_ids": [gl_no_overpromise],
            "source_sop_id": source_sop_id,
            "source_node_id": node_id,
            "source_node_name": node_name,
        },
        {
            "canned_response_id": cr_return_main,
            "content": return_main_content,
            "language": language,
            "bind_guideline_ids": [gl_return_main],
            "source_sop_id": source_sop_id,
            "source_node_id": node_id,
            "source_node_name": node_name,
        },
        {
            "canned_response_id": cr_clarify_evidence,
            "content": clarify_evidence_content,
            "language": language,
            "bind_guideline_ids": [gl_clarify_evidence],
            "source_sop_id": source_sop_id,
            "source_node_id": node_id,
            "source_node_name": node_name,
        },
        {
            "canned_response_id": cr_privacy_min,
            "content": privacy_min_content,
            "language": language,
            "bind_guideline_ids": [gl_privacy_min],
            "source_sop_id": source_sop_id,
            "source_node_id": node_id,
            "source_node_name": node_name,
        },
    ]
    
    gl: List[dict] = [
        {
            "guideline_id": gl_takeover,
            "scope": "sop_only",
                "condition": (
                    f"User enters [{node_name}] branch and intent remains unclear"
                    if is_en
                    else f"进入[{node_name}]二级分支且用户意图不清晰"
                ),
                "action": (
                    "Use takeover template to clarify branch goal and ask key questions."
                    if is_en
                    else "使用分支接管模板话术，确认分支处理目标并提出关键澄清问题，引导用户明确需求。"
                ),
            "priority": 1,
            "composition_mode": "FLUID",
            "bind_canned_response_ids": [cr_takeover],
            "exclusions": [],
            "dependencies": [obs_user_needs_detail],
            "bind_observation_ids": [obs_user_needs_detail],
            "source_sop_id": source_sop_id,
            "source_node_id": node_id,
            "source_node_name": node_name,
            "remark": parlant_gl_remark,
        },
        {
            "guideline_id": gl_no_overpromise,
            "scope": "sop_only",
                "condition": (
                    "User asks for explicit guarantees, payout promises, or final outcomes"
                    if is_en
                    else "用户要求明确承诺、赔付或结果保证"
                ),
                "action": (
                    "Use compliance-safe wording, avoid absolute promises, and refer to official terms/records."
                    if is_en
                    else "使用合规免责模板话术，避免绝对化承诺，说明需要以正式条款/系统记录/人工核验为准，并引导获取权威信息。"
                ),
            "priority": 1,
            "composition_mode": "FLUID",
            "bind_canned_response_ids": [cr_no_overpromise],
            "exclusions": [],
            "dependencies": [obs_user_hesitant],
            "bind_observation_ids": [obs_user_hesitant],
            "source_sop_id": source_sop_id,
            "source_node_id": node_id,
            "source_node_name": node_name,
            "remark": parlant_gl_remark,
        },
        {
            "guideline_id": gl_return_main,
            "scope": "sop_only",
                "condition": (
                    "Branch case is completed or user declines further branch handling"
                    if is_en
                    else "分支场景已处理完成或用户拒绝继续分支"
                ),
                "action": (
                    "Summarize branch outcome and guide user back to main journey."
                    if is_en
                    else "使用回归主流程模板话术，总结分支结论并引导用户返回主干节点继续流程。"
                ),
            "priority": 1,
            "composition_mode": "FLUID",
            "bind_canned_response_ids": [cr_return_main],
            "exclusions": [],
            "dependencies": [obs_branch_completed],
            "bind_observation_ids": [obs_branch_completed],
            "source_sop_id": source_sop_id,
            "source_node_id": node_id,
            "source_node_name": node_name,
            "remark": parlant_gl_remark,
        },
        {
            "guideline_id": gl_clarify_evidence,
            "scope": "sop_only",
                "condition": (
                    "User questions source credibility, compliance, or trustworthiness"
                    if is_en
                    else "用户对信息来源/合规性/可信度提出质疑"
                ),
                "action": (
                    "Provide verifiable sources (official materials/terms/contact), avoid fabricated references."
                    if is_en
                    else "使用证据澄清模板话术，提供可核验来源（官方材料/条款/联系方式），避免编造法规或机构背书。"
                ),
            "priority": 1,
            "composition_mode": "FLUID",
            "bind_canned_response_ids": [cr_clarify_evidence],
            "exclusions": [],
            "dependencies": [obs_user_hesitant],
            "bind_observation_ids": [obs_user_hesitant],
            "source_sop_id": source_sop_id,
            "source_node_id": node_id,
            "source_node_name": node_name,
            "remark": parlant_gl_remark,
        },
        {
            "guideline_id": gl_privacy_min,
            "scope": "sop_only",
                "condition": (
                    "Additional user information is needed to proceed"
                    if is_en
                    else "需要收集用户信息以继续分支处理"
                ),
                "action": (
                    "Use privacy-safe wording, collect minimum required data, and explain usage."
                    if is_en
                    else "使用隐私保护模板话术，最小化收集必要字段，告知用途与保留方式，避免索取无关敏感信息。"
                ),
            "priority": 1,
            "composition_mode": "FLUID",
            "bind_canned_response_ids": [cr_privacy_min],
            "exclusions": [],
            "dependencies": [obs_user_ready_proceed],
            "bind_observation_ids": [obs_user_ready_proceed],
            "source_sop_id": source_sop_id,
            "source_node_id": node_id,
            "source_node_name": node_name,
            "remark": parlant_gl_remark,
        },
    ]
    gl = ensure_guidelines_descriptions(gl, language=language)
    return {
        "sop_id": source_sop_id,
        "sop_title": f"{node_name} 二级分支 Journey",
        "remark": "Step5 生成：二级分支局部 guidelines（sop_only；Parlant journey-scoped，见各条 guideline.remark）",
        "sop_canned_responses": sop_canned_responses,
        "sop_scoped_guidelines": gl,
    }


_GLOSSARY_FEW_SHOT_EXAMPLE = '''
【Few-Shot 示例：跨行业分支术语表】

业务描述：某行业的客户服务/销售/预约/办理场景，当前分支负责处理用户在主节点中提出的多轮澄清、异常处理或下一步确认。

生成的术语（示例，仅展示格式，不代表必须输出这些词）：

1. 服务对象：当前业务中被服务、咨询或办理事项关联的用户/客户/患者/申请人。
   - 同义词：客户、用户、申请人

2. 前置条件：进入当前分支前必须已经满足的身份、授权、资料或上下文要求。
   - 同义词：准入条件、触发前提、必要条件

3. 阻断条件：导致当前分支不能继续推进、必须停止、转人工或安全收尾的条件。
   - 同义词：中止条件、停止条件、不可继续条件

4. 下一步动作：用户确认后的后续安排，例如预约、回访、发送资料、转人工或结束。
   - 同义词：后续动作、下一步安排、转化动作

5. 记录字段：为质检、回溯或后续流转而需要保存的结构化信息。
   - 同义词：质检字段、业务字段、运行变量

【术语定义原则】
- 术语必须是专业名词或概念，不能是句子或短语
- 术语长度通常在2-8个字（中文）或2-15个字符（英文）
- 每个术语必须有明确的定义，说明其在业务场景中的含义
- 同义词应该是该术语的其他表达方式，不是解释
- 术语必须与当前行业、场景和当前节点直接相关，有实际参考价值
- 输出语言必须与业务描述的语言保持一致
- 分支术语数量要求：按需输出0-5个，避免复用上面的示例词替代真实业务词
'''


async def _generate_glossary_via_agent(
    *,
    main_journey_name: str,
    node_id: str,
    node_name: str,
    business_desc: str,
    business_scenario: str = "",
    primary_language: str,
    supported_languages: List[str],
    existing_glossary_names: List[str],
    orchestrator,
) -> dict:
    """通过Agent动态生成分支术语表。
    
    策略：
    1. 让模型判断该分支是否需要专属术语
    2. 如果需要，生成2-5个专业术语
    3. 如果不需要，返回空术语表
    """
    
    language_instruction = build_final_sop_language_instruction(primary_language, supported_languages)
    prompt = f'''
请根据以下信息，判断该分支是否需要专属术语，并生成术语表。

## 业务描述
{business_desc}

{scenario_block_markdown(business_scenario)}

## 分支节点
- node_id: {node_id}
- node_name: {node_name}

## 判断标准
请判断该分支是否需要专属术语：
1. 该分支是否涉及专业概念或行业术语？（例如：服务规则、合规要求、业务流程）
2. 该分支是否有特定的业务实体需要定义？（例如：产品名称、服务类型、客户分类）
3. 该分支是否有需要统一理解的专有名词？

如果以上条件都不满足，说明该分支不需要专属术语，请返回空术语表。

## 已有主术语库（禁止重复输出）
{json.dumps(existing_glossary_names[:120], ensure_ascii=False)}

## Few-Shot 示例
{_GLOSSARY_FEW_SHOT_EXAMPLE}

## 输出格式（JSON）
如果需要生成术语：
{{
  "need_glossary": true,
  "reason": "需要术语的原因",
  "terms": [
    {{
      "name": "术语名称",
      "description": "术语在业务场景中的定义和含义",
      "synonyms": ["同义词1", "同义词2"]
    }}
  ]
}}

如果不需要生成术语：
{{
  "need_glossary": false,
  "reason": "不需要术语的原因"
}}

## 重要提示
1. 分支术语仅用于补充，数量控制在 0-5 个（0 个时返回 need_glossary=false）
2. 术语必须是专业名词或概念，不能是句子或短语
3. 术语长度通常在2-8个字（中文）或2-15个字符（日文/英文）
4. 每个术语必须有明确的定义
5. 同义词应该是该术语的其他表达方式
6. 如果确实没有需要定义的术语，请诚实返回 need_glossary: false
7. **输出语言必须与业务描述的语言保持一致**：如果业务描述是中文，术语名称、描述、同义词都必须是中文；如果是日文，则全部使用日文；如果是英文，则全部使用英文
8. **禁止重复**：不要输出主术语库中已存在的术语名（包括同义词近似表达）
9. 分支术语要与当前节点[{node_name}]强相关，优先输出该节点新增概念，而不是宽泛的通用术语

请只输出JSON，不要输出其他内容。

## Language
{language_instruction}
'''

    try:
        await orchestrator.initialize_agent(agent_type="CoordinatorAgent", agent_name="GlossaryGenerator")
        agent = orchestrator.agents.get("GlossaryGenerator")
        if not agent:
            logger.warning("无法获取GlossaryGenerator agent实例，使用空术语表")
            return _build_empty_glossary(main_journey_name=main_journey_name, node_id=node_id, node_name=node_name)
        
        response = await agent.call_llm(
            prompt=prompt,
            context={
                "business_desc": business_desc,
                "business_scenario": business_scenario,
                "node_id": node_id,
                "node_name": node_name,
            },
        )
        
        if not response:
            logger.warning("Agent call_llm返回空响应，使用空术语表")
            return _build_empty_glossary(main_journey_name=main_journey_name, node_id=node_id, node_name=node_name)
        
        result = repair_json(response.strip(), return_objects=True)
        
        if not isinstance(result, dict):
            logger.warning("Agent返回的结果不是有效JSON对象，使用空术语表")
            return _build_empty_glossary(main_journey_name=main_journey_name, node_id=node_id, node_name=node_name)
        
        need_glossary = result.get("need_glossary", True)
        if need_glossary is False:
            reason = result.get("reason", "模型判断不需要专属术语")
            logger.info(f"【模型决策】分支[{node_name}]不需要专属术语，原因: {reason}")
            return _build_empty_glossary(main_journey_name=main_journey_name, node_id=node_id, node_name=node_name)
        
        terms_data = result.get("terms", [])
        if not terms_data or not isinstance(terms_data, list):
            logger.info(f"【模型决策】分支[{node_name}]没有有效的术语")
            return _build_empty_glossary(main_journey_name=main_journey_name, node_id=node_id, node_name=node_name)
        
        # 构建术语表
        prefix = _safe_id(main_journey_name)
        terms = []
        for i, term_data in enumerate(terms_data, start=1):
            if not isinstance(term_data, dict):
                continue
            name = term_data.get("name", "")
            if not name or len(name) > 20:  # 术语名称不能为空或过长
                continue
            terms.append({
                "term_id": f"{prefix}_{_safe_id(node_id)}_term_{i:03d}",
                "name": name,
                "description": term_data.get("description", f"在[{node_name}]分支场景中的术语：{name}"),
                "synonyms": term_data.get("synonyms", []),
                "language": primary_language,
            })
        
        if len(terms) == 0:
            logger.info(f"【模型决策】分支[{node_name}]没有有效的术语")
            return _build_empty_glossary(main_journey_name=main_journey_name, node_id=node_id, node_name=node_name)
        
        logger.info(f"Agent动态生成分支术语成功，术语数: {len(terms)}")
        return {
            "agent_id": f"{main_journey_name}_agent_001",
            "remark": f"Step5 节点[{node_name}]分支术语（Agent动态生成）",
            "terms": terms,
        }
        
    except Exception as e:
        logger.warning(f"Agent动态生成分支术语失败: {e}，使用空术语表")
        return _build_empty_glossary(main_journey_name=main_journey_name, node_id=node_id, node_name=node_name)


def _build_empty_glossary(
    *,
    main_journey_name: str,
    node_id: str,
    node_name: str,
    skip_reason: str = "no_terms_needed",
) -> dict:
    """构建空术语表。"""
    remarks = {
        "branch_glossary_disabled": (
            f"Step5 节点[{node_name}]：子节点术语生成已关闭（system_config.glossary.branch_nodes.generate_glossary=false）"
        ),
        "no_terms_needed": f"Step5 节点[{node_name}]分支术语（模型判断无需专属术语）",
    }
    return {
        "agent_id": f"{main_journey_name}_agent_001",
        "remark": remarks.get(skip_reason, remarks["no_terms_needed"]),
        "terms": [],
        "skipped": True,
        "skipped_by_model": skip_reason == "no_terms_needed",
        "skip_reason": skip_reason,
    }


def _build_node_glossary(*, main_journey_name: str, node_id: str, node_name: str, business_desc: str) -> dict:
    """已废弃：保留此函数签名以兼容旧代码，实际调用 _generate_glossary_via_agent。"""
    return _build_empty_glossary(main_journey_name=main_journey_name, node_id=node_id, node_name=node_name)


def _build_node_tools(*, main_journey_name: str, node_id: str, node_name: str) -> dict:
    """无蓝图/LLM 规划时 fail-closed，避免无依据地注入行业工具。"""
    return {
        "tools": [],
        "variables": [],
        "remark": (
            f"Step5 节点[{node_name}]未从 BranchSOPGenerator 或 context_element_blueprint "
            "获得专属 Tools/Variables 规划；按 fail-closed 策略保持为空。"
        ),
    }


def _build_sop_observations(*, main_journey_name: str, node_id: str, node_name: str, business_desc: str) -> dict:
    """生成SOP专属observation。
    
    Observation是只有condition没有action的guideline，用于建立规则之间的依赖关系。
    SOP专属observation用于检测该分支场景下的特定状态，供后续规则依赖。
    """
    prefix = f"{_safe_id(main_journey_name)}_{_safe_id(node_id)}"
    
    scene_hint = _compact_requirement_text(business_desc, 16) or "当前业务"
    
    source_sop_id = f"{main_journey_name}__branch_{node_id}"
    return {
        "sop_id": source_sop_id,
        "sop_title": f"{node_name} 二级分支 Journey",
        "remark": f"Step5 生成：[{node_name}]分支专属observation，用于建立规则依赖关系",
        "sop_observations": [
            {
                "observation_id": f"{prefix}_obs_user_needs_detail_001",
                "condition": f"用户在[{node_name}]节点询问具体细节、要求解释、需要更多信息，在{scene_hint}场景中表现出深入了解的意愿",
                "remark": f"观测用户是否需要[{node_name}]相关的详细信息，用于后续信息提供规则的依赖",
                "source_sop_id": source_sop_id,
                "source_node_id": node_id,
                "source_node_name": node_name,
                "bind_guideline_ids": [f"{prefix}_branch_takeover_001"],
            },
            {
                "observation_id": f"{prefix}_obs_user_hesitant_001",
                "condition": f"用户在[{node_name}]节点犹豫不决、反复询问、表达顾虑，在{scene_hint}场景中表现出决策困难",
                "remark": f"观测用户是否在[{node_name}]节点有犹豫，用于后续引导或澄清规则的依赖",
                "source_sop_id": source_sop_id,
                "source_node_id": node_id,
                "source_node_name": node_name,
                "bind_guideline_ids": [f"{prefix}_branch_no_overpromise_002", f"{prefix}_branch_clarify_evidence_004"],
            },
            {
                "observation_id": f"{prefix}_obs_user_ready_proceed_001",
                "condition": f"用户在[{node_name}]节点表示理解、确认信息、准备继续，在{scene_hint}场景中表现出推进意愿",
                "remark": f"观测用户是否准备好继续[{node_name}]流程，用于后续推进规则的依赖",
                "source_sop_id": source_sop_id,
                "source_node_id": node_id,
                "source_node_name": node_name,
                "bind_guideline_ids": [f"{prefix}_branch_privacy_min_005"],
            },
            {
                "observation_id": f"{prefix}_obs_branch_completed_001",
                "condition": f"用户在[{node_name}]节点问题已解决、表示满意、准备回归主流程，在{scene_hint}场景中分支处理完成",
                "remark": f"观测[{node_name}]分支是否已完成，用于后续回归主流程规则的依赖",
                "source_sop_id": source_sop_id,
                "source_node_id": node_id,
                "source_node_name": node_name,
                "bind_guideline_ids": [f"{prefix}_branch_return_main_003"],
            },
        ],
    }


def _journey_states_compact_json(journey: Dict[str, Any], max_len: int = 2400) -> str:
    states = journey.get("sop_states") or []
    slim: List[dict] = []
    for s in states[:12]:
        if not isinstance(s, dict):
            continue
        trans = s.get("transitions") or []
        t0 = trans[0] if trans and isinstance(trans[0], dict) else {}
        slim.append(
            {
                "state_name": s.get("state_name"),
                "instruction": (str(s.get("instruction") or ""))[:260],
                "description": (str(s.get("description") or ""))[:200],
                "transition_condition": (str(t0.get("condition") or s.get("condition") or ""))[:260],
            }
        )
    raw = json.dumps(slim, ensure_ascii=False)
    return raw[:max_len]


def _observation_catalog_lines(observations_payload: dict, max_chars: int = 1800) -> str:
    obs = _ensure_list(observations_payload.get("sop_observations"))
    lines: List[str] = []
    for o in obs:
        if not isinstance(o, dict):
            continue
        oid = str(o.get("observation_id", "")).strip()
        if not oid:
            continue
        lines.append(f"- {oid}: {str(o.get('condition', ''))[:240]}")
    text = "\n".join(lines)
    return text[:max_chars]


def _merge_llm_onto_template_guidelines(
    template_gl: List[dict],
    llm_raw: List[Any],
    *,
    allowed_obs_ids: set,
    allowed_cr_ids: set,
) -> Optional[List[dict]]:
    """LLM 仅覆盖模板同 guideline_id 的语义字段，保留 id 以便 canned/observation 绑定不断裂。"""
    llm_by_id: Dict[str, dict] = {}
    for item in llm_raw:
        if isinstance(item, dict) and item.get("guideline_id"):
            llm_by_id[str(item["guideline_id"]).strip()] = item
    if not template_gl:
        return None
    need_hits = max(2, (len(template_gl) + 1) // 2)
    hits = 0
    out: List[dict] = []
    for t in template_gl:
        if not isinstance(t, dict):
            continue
        tid = str(t.get("guideline_id") or "").strip()
        merged = dict(t)
        m = llm_by_id.get(tid)
        if m:
            cond = str(m.get("condition") or "").strip()
            act = str(m.get("action") or "").strip()
            if cond and act:
                merged["condition"] = cond
                merged["action"] = act
                hits += 1
            merged["priority"] = 1
            deps_cand = [str(x) for x in _ensure_list(m.get("dependencies"))]
            deps_f = [x for x in deps_cand if x in allowed_obs_ids]
            if deps_f:
                merged["dependencies"] = deps_f
            crs_cand = [str(x) for x in _ensure_list(m.get("bind_canned_response_ids"))]
            crs_f = [x for x in crs_cand if x in allowed_cr_ids]
            if crs_f:
                merged["bind_canned_response_ids"] = crs_f
            obs_cand = [str(x) for x in _ensure_list(m.get("bind_observation_ids"))]
            obs_f = [x for x in obs_cand if x in allowed_obs_ids]
            if obs_f:
                merged["bind_observation_ids"] = obs_f
            elif merged.get("dependencies"):
                merged["bind_observation_ids"] = list(_ensure_list(merged.get("dependencies")))
        out.append(merged)
    if hits < need_hits:
        return None
    return out


async def _generate_local_guidelines_via_llm(
    *,
    node_id: str,
    node_name: str,
    business_desc: str,
    business_scenario: str,
    journey: Dict[str, Any],
    deep_research_results: str,
    parlant_relation_snippet: str,
    template_guidelines: Dict[str, Any],
    observations_preview: Dict[str, Any],
    primary_language: str,
    supported_languages: List[str],
    orchestrator,
    blueprint_entry: Optional[Dict[str, Any]] = None,
    main_activation_condition: str = "",
) -> Optional[List[dict]]:
    """基于分支 journey + DR + Step3 关系约束生成 sop_only guidelines；失败返回 None 走模板。"""
    agent = None
    try:
        await orchestrator.initialize_agent(
            agent_type="CoordinatorAgent",
            agent_name="BranchLocalGuidelinesWriter",
        )
        agent = orchestrator.agents.get("BranchLocalGuidelinesWriter")
    except Exception as e:
        logger.warning("BranchLocalGuidelinesWriter 初始化失败: %s", e)
        return None
    if not agent:
        return None

    template_list = [g for g in _ensure_list(template_guidelines.get("sop_scoped_guidelines")) if isinstance(g, dict)]
    canned_rows = [c for c in _ensure_list(template_guidelines.get("sop_canned_responses")) if isinstance(c, dict)]
    allowed_obs_ids = {
        str(o.get("observation_id"))
        for o in _ensure_list(observations_preview.get("sop_observations"))
        if isinstance(o, dict) and o.get("observation_id")
    }
    allowed_cr_ids = {
        str(c.get("canned_response_id") or c.get("response_id") or "")
        for c in canned_rows
    }
    allowed_cr_ids.discard("")

    lang_instr = build_final_sop_language_instruction(primary_language, supported_languages)
    journey_excerpt = _journey_states_compact_json(journey)
    obs_cat = _observation_catalog_lines(observations_preview)
    template_full = json.dumps(template_list, ensure_ascii=False)[:4800]
    allowed_gids = [str(g.get("guideline_id")) for g in template_list if g.get("guideline_id")]
    branch_activation_context = format_branch_activation_context(
        blueprint_entry=blueprint_entry,
        journey=journey,
        main_activation_condition=main_activation_condition,
    )
    child_journey_trigger = format_child_journey_trigger(
        blueprint_entry=blueprint_entry,
        journey=journey,
        main_activation_condition=main_activation_condition,
    )
    use_case_hints = extract_use_case_script_hints(business_scenario)

    prompt = f"""
你是 Parlant 风格的对话策略编辑。任务：重写「二级分支 Journey」附带的局部 scoped guidelines（sop_only）。

## Parlant 对齐要点（必须遵守）
- Journey（见上文摘要）：状态 instruction = 理想路径上的 Chat State 指引；已由 Step5 单独生成。
- Guideline（本次任务）：condition + action = 情境化行为规则（合规、跑题、隐私、证据等）；匹配时常优先于「机械逐步执行」状态 instruction（Instruction precedence）。
- action 应简短可执行，**禁止**用长篇复述 sop_states 全文；与 instruction 重叠时，突出例外与安全边界即可。
- Observation：仅用于 dependencies / bind_observation_ids 门控，id 必须来自下方列表。
- Canned：bind_canned_response_ids 只能使用下方 canned id 列表。
- Canned response 的 content 由模板文件提供；本任务只重写 guideline，不允许把 action 写成或暗示成 canned response 话术。
- 若 action 需要使用固定话术，action 应写“使用已绑定 canned response 向客户说明/安抚/确认…”，不要把客户话术或内部动作混入 content 字段。
- **guideline_id 必须与模板完全一致**，禁止新增、改名或合并。

## 节点与业务
- node_id: {node_id}
- node_name: {node_name}
- business_desc: {business_desc[:900]}
{scenario_block_markdown(business_scenario)}

## 分支激活语义锚点（condition 必须对齐，禁止偏离到其他节点场景）
{branch_activation_context}

## 主流程 child_journey 触发描述
{child_journey_trigger}

## useCase 话术方向（可参考，勿逐字抄英文）
{use_case_hints}

## 已生成的分支 Journey（摘要）
{journey_excerpt}

## Deep Research（摘录）
{(deep_research_results or "无")[:1400]}

## Step3 关系约束（全局 guideline ↔ observation ↔ canned）
{parlant_relation_snippet[:2600]}

## 允许的 observation_id
{obs_cat}

## 允许的 canned_response_id
{json.dumps(sorted(allowed_cr_ids), ensure_ascii=False)}

## 模板 guidelines（必须逐条保留 guideline_id，重写 condition/action 使之贴合业务与分支 journey）
{template_full}

## condition 质量（硬性）
- condition 必须是客服/系统可观测的中文自然语言，格式如「当/若/在…时，客户/用户…（可观察行为或原话）」。
- **禁止** customer_*、reason_*、&&、||、==、snake_case 变量名、transition_to_state 等机器表达式。
- 反例：customer_refusal_unclear && !refusal_reason_identified
- 正例：当客户在介绍促销后表示不愿继续，且尚未说明具体原因时
- 每条 condition 必须与本 branch 的【激活语义锚点】一致，不得套用其他节点场景。

## 质量要求
- 至少覆盖 {max(2, (len(template_list) + 1) // 2)} 条模板 guideline，写出非空且可判定的 condition/action。
- 优先保持原 dependencies / bind_canned_response_ids；若调整，须仍为允许列表的子集。
- composition_mode 保持 FLUID；scope 保持 sop_only。

## Language
{lang_instr}

只输出 JSON：{{\"sop_scoped_guidelines\": [ ... ] }}，数组长度与模板一致或相当，且 guideline_id ∈ {json.dumps(allowed_gids, ensure_ascii=False)}。
"""
    try:
        response = await agent.call_llm(
            prompt=prompt,
            context={
                "node_id": node_id,
                "node_name": node_name,
                "business_desc": business_desc,
            },
        )
        data = repair_json((response or "").strip(), return_objects=True)
        if not isinstance(data, dict):
            return None
        raw_gl = _ensure_list(data.get("sop_scoped_guidelines"))
        return _merge_llm_onto_template_guidelines(
            template_list,
            raw_gl,
            allowed_obs_ids=allowed_obs_ids,
            allowed_cr_ids=allowed_cr_ids,
        )
    except Exception as e:
        logger.warning("Step5 局部 guidelines LLM 生成失败，使用模板: %s", e)
        return None


def _build_summary(*, node_id: str, node_name: str) -> str:
    return "\n".join(
        [
            f"# Step 5 Summary - {node_id}",
            "",
            f"- node_id: {node_id}",
            f"- node_name: {node_name}",
            f"- generated_at: {datetime.now().isoformat()}",
            "",
            "## 摘要",
            f"本节点分支 SOP 用于在主干节点「{node_name}」出现偏离/阻塞/特殊需求时接管处理，并在完成后回归主干。",
            "",
        ]
    )


async def _run_node_task(
    *,
    output_dir: Path,
    main_journey_name: str,
    node: dict,
    business_desc: str,
    private_knowledge_snippet: str,
    user_profile_snippet: str,
    primary_language: str,
    supported_languages: List[str],
    existing_glossary_names: List[str],
    global_texts: List[str],
    guideline_quality_policy: Dict[str, Any],
    soft_quota_policy: Dict[str, Any],
    orchestrator,
    business_scenario: str = "",
    main_sop_markdown: str = "",
    clarification_answers_text: str = "",
    step5_deep_research_results: str = "",
    pipeline_context: Optional[Dict[str, Any]] = None,
    step5_use_llm_local_guidelines: bool = True,
    generate_sop_observations: bool = False,
) -> NodeTaskOutput:
    node_id = str(node.get("node_id") or "node_unknown")
    node_name = str(node.get("node_name") or node_id)
    pipe = pipeline_context if isinstance(pipeline_context, dict) else {}
    glossary_policy = resolve_glossary_policy_cfg(pipe)
    branch_glossary_on = branch_glossary_enabled(glossary_policy)
    node_key_info = str(node.get("node_key_info") or node.get("instruction") or "")
    node_exit_condition = str(node.get("exit_condition") or "")
    node_contract = node.get("node_contract") if isinstance(node.get("node_contract"), dict) else {}
    child_generation_anchor = node.get("child_generation_anchor") if isinstance(node.get("child_generation_anchor"), dict) else {}
    must_generate_branch = bool(child_generation_anchor.get("must_generate_branch"))
    node_dir = output_dir / f"node_{node_id}"
    node_dir.mkdir(parents=True, exist_ok=True)

    pipe = pipeline_context if isinstance(pipeline_context, dict) else {}
    bp_cfg = pipe.get("child_journey_blueprint_cfg") if isinstance(pipe.get("child_journey_blueprint_cfg"), dict) else {}
    bp_by_id = pipe.get("child_journey_blueprints_by_id") if isinstance(pipe.get("child_journey_blueprints_by_id"), dict) else {}
    ce_by_id = pipe.get("context_element_blueprints_by_id") if isinstance(pipe.get("context_element_blueprints_by_id"), dict) else {}
    blueprint_entry = bp_by_id.get(node_id) if isinstance(bp_by_id, dict) else None
    context_element_entry = ce_by_id.get(node_id) if isinstance(ce_by_id, dict) else None
    bp_enabled = bool(bp_cfg.get("enabled", True))
    respect_legacy = bool(bp_cfg.get("respect_legacy_must_generate_nodes", False))
    if not bp_enabled:
        blueprint_entry = None
    blueprint_plan_snippet = ""
    if isinstance(blueprint_entry, dict):
        blueprint_plan_snippet = json.dumps(
            {
                "node_id": blueprint_entry.get("node_id"),
                "journey_role": blueprint_entry.get("journey_role"),
                "needs_branch": blueprint_entry.get("needs_branch"),
                "branch_rationale": blueprint_entry.get("branch_rationale"),
                "branch_activation_conditions": blueprint_entry.get("branch_activation_conditions"),
                "parent_child_relation": blueprint_entry.get("parent_child_relation"),
                "split_decision_reason": blueprint_entry.get("split_decision_reason"),
                "needs_edge": blueprint_entry.get("needs_edge"),
                "edge_rationale": blueprint_entry.get("edge_rationale"),
                "edge_activation_conditions": blueprint_entry.get("edge_activation_conditions"),
            },
            ensure_ascii=False,
        )
    context_element_plan_snippet = ""
    if isinstance(context_element_entry, dict):
        context_element_plan_snippet = json.dumps(context_element_entry, ensure_ascii=False)
    output_base = Path(pipe.get("output_base_dir") or output_dir.parent.resolve())
    step3_dir = output_base / "step3_global_rules_and_glossary"
    parlant_relation_snippet = _build_parlant_relation_snippet_for_node(
        node_id=node_id,
        context=pipe,
        step3_dir=step3_dir,
    )

    child_sop_cfg = resolve_child_sop_generation_cfg(pipe)
    node_specific_clarification = _extract_node_specific_clarification_context(
        clarification_answers_text,
        node_id=node_id,
        node_name=node_name,
    )
    node_dr_snippet = step5_deep_research_results
    dr_cfg = child_sop_cfg.get("deep_research") if isinstance(child_sop_cfg.get("deep_research"), dict) else {}
    if child_sop_cfg.get("enabled", True) and dr_cfg.get("enabled", True):
        dr_cache = pipe.setdefault("child_sop_dr_by_node_id", {})
        if isinstance(dr_cache, dict) and node_id in dr_cache:
            node_dr_snippet = str(dr_cache[node_id] or "")
        else:
            node_dr_snippet, dr_meta = await fetch_child_sop_deep_research_for_node(
                orchestrator=orchestrator,
                context=pipe,
                business_desc=business_desc,
                business_scenario=business_scenario,
                node_id=node_id,
                node_name=node_name,
                node_key_info=node_key_info,
                node_exit_condition=node_exit_condition,
                node_specific_clarification=node_specific_clarification,
                cfg=dr_cfg,
                audit_output_dir=str(output_dir / "child_sop_dr"),
            )
            if isinstance(dr_cache, dict):
                dr_cache[node_id] = node_dr_snippet
            pipe.setdefault("child_sop_dr_meta_by_node_id", {})[node_id] = dr_meta

    bb = pipe.get("main_sop_backbone")
    backbone_nodes = _ensure_list(_policy_dict(bb).get("main_sop_nodes"))
    backbone_nodes = [n for n in backbone_nodes if isinstance(n, dict)]
    hard_requirements = _build_node_must_cover_requirements(
        node_id,
        business_desc,
        blueprint_entry=blueprint_entry if isinstance(blueprint_entry, dict) else None,
        context_element_entry=context_element_entry if isinstance(context_element_entry, dict) else None,
        node_specific_clarification=node_specific_clarification,
        main_sop_nodes=backbone_nodes,
    )
    hard_requirements_json = json.dumps(hard_requirements, ensure_ascii=False)
    act_cfg = _child_activation_cfg_from_context(pipeline_context)
    main_activation_condition = ""
    main_activation_examples: List[str] = []
    if isinstance(blueprint_entry, dict):
        main_activation_condition, main_activation_examples = (
            primary_child_activation_from_blueprint_node(
                blueprint_entry, journey_type="branch"
            )
        )
    pipeline_cfg = child_sop_cfg.get("pipeline") if isinstance(child_sop_cfg.get("pipeline"), dict) else {}
    min_states, max_states = resolve_branch_state_caps_from_blueprint(
        blueprint_entry if isinstance(blueprint_entry, dict) else None,
        pipeline_cfg,
    )

    # 1) branch journey：蓝图优先（needs_branch=false 且无 legacy 例外时不再调用 LLM / 不强制 fallback）
    if (
        bp_enabled
        and isinstance(blueprint_entry, dict)
        and blueprint_entry.get("needs_branch") is False
        and not (must_generate_branch and respect_legacy)
    ):
        reason = str(blueprint_entry.get("branch_rationale") or "").strip() or "child_journey_blueprint: needs_branch=false"
        journey = _skipped_branch_journey_blueprint(
            main_journey_name=main_journey_name,
            node_id=node_id,
            node_name=node_name,
            reason=reason,
        )
    else:
        journey = None
        if child_sop_cfg.get("pipeline_enabled"):
            try:
                pipe["step5_deep_research_results"] = node_dr_snippet
                journey = await generate_child_branch_sop(
                    main_journey_name=main_journey_name,
                    node_id=node_id,
                    node_name=node_name,
                    node_key_info=node_key_info,
                    node_exit_condition=node_exit_condition,
                    business_desc=business_desc,
                    business_scenario=business_scenario,
                    deep_research_snippet=node_dr_snippet,
                    node_clarification=node_specific_clarification,
                    parlant_relation_snippet=parlant_relation_snippet,
                    blueprint_plan_snippet=blueprint_plan_snippet,
                    blueprint_entry=blueprint_entry if isinstance(blueprint_entry, dict) else None,
                    hard_requirements_json=hard_requirements_json,
                    must_generate_branch=must_generate_branch,
                    primary_language=primary_language,
                    supported_languages=supported_languages,
                    orchestrator=orchestrator,
                    pipeline_context=pipe,
                    activation_cfg=act_cfg,
                    main_activation_condition=main_activation_condition,
                    main_activation_examples=main_activation_examples,
                    min_states=min_states,
                    max_states=max_states,
                )
            except ChildSopPipelineError as e:
                logger.warning(
                    "Child SOP pipeline failed node={}: {}; fallback to legacy BranchSOPGenerator",
                    node_id,
                    e,
                )
        if journey is None:
            journey = await _generate_branch_journey_via_agent(
                main_journey_name=main_journey_name,
                node_id=node_id,
                node_name=node_name,
                node_key_info=node_key_info,
                node_exit_condition=node_exit_condition,
                business_desc=business_desc,
                business_scenario=business_scenario,
                main_sop_markdown=main_sop_markdown,
                clarification_answers_text=clarification_answers_text,
                deep_research_results=node_dr_snippet,
                parlant_relation_snippet=parlant_relation_snippet,
                node_contract=node_contract,
                child_generation_anchor=child_generation_anchor,
                must_generate_branch=must_generate_branch,
                blueprint_entry=blueprint_entry if isinstance(blueprint_entry, dict) else None,
                context_element_entry=context_element_entry if isinstance(context_element_entry, dict) else None,
                blueprint_plan_snippet=blueprint_plan_snippet,
                context_element_plan_snippet=context_element_plan_snippet,
                private_knowledge_snippet=private_knowledge_snippet,
                user_profile_snippet=user_profile_snippet,
                primary_language=primary_language,
                supported_languages=supported_languages,
                orchestrator=orchestrator,
                pipeline_context=pipeline_context,
            )

    if isinstance(journey, dict) and not generate_sop_observations:
        strip_sop_observations_from_journey(journey)

    if (
        isinstance(journey, dict)
        and not journey.get("skipped_by_model")
        and coerce_meta_dict(journey.get("child_sop_generation_meta")).get("pipeline")
        == "child_sop_generation"
    ):
        semantic_ok, semantic_issues = _branch_semantic_quality_check(
            node_id=node_id,
            journey=journey,
            business_desc=business_desc,
            blueprint_entry=blueprint_entry if isinstance(blueprint_entry, dict) else None,
            context_element_entry=context_element_entry if isinstance(context_element_entry, dict) else None,
        )
        if not semantic_ok:
            issues = journey.setdefault("integration_issues", [])
            if isinstance(issues, list):
                for msg in semantic_issues:
                    issues.append({"code": "branch_semantic_anchor_miss", "message": msg})
            if child_sop_cfg.get("semantic_fail_closed", False):
                logger.warning(
                    "Pipeline 分支语义门禁未通过(node=%s)，fallback: %s",
                    node_id,
                    "; ".join(semantic_issues),
                )
                journey = await _generate_branch_journey_via_fallback(
                    main_journey_name=main_journey_name,
                    node_id=node_id,
                    node_name=node_name,
                    node_key_info=node_key_info,
                    node_exit_condition=node_exit_condition,
                    business_desc=business_desc,
                    business_scenario=business_scenario,
                    main_sop_markdown=main_sop_markdown,
                    clarification_answers_text=clarification_answers_text,
                    deep_research_results=node_dr_snippet,
                    parlant_relation_snippet=parlant_relation_snippet,
                    private_knowledge_snippet=private_knowledge_snippet,
                    user_profile_snippet=user_profile_snippet,
                    primary_language=primary_language,
                    supported_languages=supported_languages,
                    blueprint_entry=blueprint_entry if isinstance(blueprint_entry, dict) else None,
                    context_element_entry=context_element_entry if isinstance(context_element_entry, dict) else None,
                    agent=orchestrator.agents.get("CoordinatorAgent") if orchestrator and orchestrator.agents else None,
                    pipeline_context=pipeline_context,
                )

    # 按质量要求：Step5 需覆盖每个主节点，模型若判定“跳过”则强制回落到模板分支。
    skipped_by_model = journey.get("skipped_by_model", False)
    skip_reason = journey.get("skip_reason", "")
    blueprint_skipped = bool(journey.get("blueprint_skipped"))
    if skipped_by_model and not blueprint_skipped:
        logger.warning(f"【质量兜底】节点[{node_name}]被模型判定跳过，改用fallback生成分支。原因: {skip_reason}")
        journey = await _generate_branch_journey_via_fallback(
            main_journey_name=main_journey_name,
            node_id=node_id,
            node_name=node_name,
            node_key_info=node_key_info,
            node_exit_condition=node_exit_condition,
            business_desc=business_desc,
            business_scenario=business_scenario,
            main_sop_markdown=main_sop_markdown,
            clarification_answers_text=clarification_answers_text,
            deep_research_results=node_dr_snippet,
            parlant_relation_snippet=parlant_relation_snippet,
            private_knowledge_snippet=private_knowledge_snippet,
            user_profile_snippet=user_profile_snippet,
            primary_language=primary_language,
            supported_languages=supported_languages,
            blueprint_entry=blueprint_entry if isinstance(blueprint_entry, dict) else None,
            context_element_entry=context_element_entry if isinstance(context_element_entry, dict) else None,
            agent=orchestrator.agents.get("CoordinatorAgent") if orchestrator and orchestrator.agents else None,
            pipeline_context=pipeline_context,
        )
        journey["forced_from_model_skip"] = True
        journey["skip_reason"] = skip_reason
        skipped_by_model = False

    if isinstance(blueprint_entry, dict) and not bool(journey.get("skipped_by_model")):
        if main_activation_condition:
            act_cfg = _child_activation_cfg_from_context(pipeline_context)
            await finalize_child_journey_with_activation(
                journey=journey,
                sop_data={
                    "journey_conditions": [main_activation_condition],
                    "journey_activation_trigger_examples": main_activation_examples,
                },
                journey_type="branch",
                orchestrator=orchestrator,
                context=_activation_context_for_step5(
                    pipeline_context, deep_research_results=node_dr_snippet
                ),
                activation_cfg=act_cfg,
                node_id=node_id,
                node_name=node_name,
                node_key_info=node_key_info,
                business_desc=business_desc,
                business_scenario=business_scenario,
                parent_state_id=node_id,
                parent_state_summary=node_name or node_key_info,
                primary_language=primary_language,
                min_conditions=1,
                prescribed_activation_condition=main_activation_condition,
                prescribed_trigger_examples=main_activation_examples,
            )
            journey["parent_child_relation"] = str(blueprint_entry.get("parent_child_relation") or "")
            journey["split_decision_reason"] = str(blueprint_entry.get("split_decision_reason") or "")
    
    # 检查是否使用了fallback模式
    fallback_source = journey.get("fallback_source")
    if fallback_source:
        logger.warning(f"【重要】分支SOP[{node_name}]使用了fallback模式: {fallback_source}")

    if not branch_glossary_on:
        _strip_branch_glossary_from_journey(journey)
    
    journey_file = node_dir / f"step5_journeys_{node_id}.json"
    journey_file.write_text(json.dumps(journey, ensure_ascii=False, indent=2), encoding="utf-8")

    embedded_package = _extract_embedded_branch_package(
        journey=journey,
        node_id=node_id,
        node_name=node_name,
        language=primary_language,
        include_glossary=branch_glossary_on,
    )
    context_element_package = _context_element_entry_to_branch_package(
        context_element_entry=context_element_entry if isinstance(context_element_entry, dict) else {},
        sop_id=str(journey.get("sop_id") or ""),
        node_id=node_id,
        node_name=node_name,
        include_glossary=branch_glossary_on,
    )
    embedded_package = _merge_branch_packages(
        embedded_package,
        context_element_package,
        include_observations=generate_sop_observations,
    )
    if not generate_sop_observations:
        strip_sop_observations_from_package(embedded_package)
    has_embedded_rule_package = bool(
        embedded_package
        and (
            embedded_package.get("sop_scoped_guidelines")
            or embedded_package.get("sop_canned_responses")
            or (
                generate_sop_observations
                and embedded_package.get("sop_observations")
            )
        )
    )

    # 2) local guidelines + dedupe vs global
    if has_embedded_rule_package:
        guidelines = {
            "sop_id": embedded_package["sop_id"],
            "sop_title": embedded_package["sop_title"],
            "remark": embedded_package["remark"],
            "sop_canned_responses": embedded_package.get("sop_canned_responses", []),
            "sop_scoped_guidelines": embedded_package.get("sop_scoped_guidelines", []),
        }
        obs_preview = (
            {"sop_observations": embedded_package.get("sop_observations", [])}
            if generate_sop_observations
            else {"sop_observations": []}
        )
        logger.info("Step5节点[%s]使用 BranchSOPGenerator 同步生成的局部元素", node_name)
    else:
        guidelines = _build_local_guidelines(
            main_journey_name=main_journey_name,
            node_id=node_id,
            node_name=node_name,
            language=primary_language,
        )
        obs_preview = (
            _build_sop_observations(
                main_journey_name=main_journey_name,
                node_id=node_id,
                node_name=node_name,
                business_desc=business_desc,
            )
            if generate_sop_observations
            else {"sop_observations": []}
        )
    local_list = _ensure_list(guidelines.get("sop_scoped_guidelines"))
    template_local_list = list(local_list)
    if (not has_embedded_rule_package) and step5_use_llm_local_guidelines and orchestrator:
        llm_merged = await _generate_local_guidelines_via_llm(
            node_id=node_id,
            node_name=node_name,
            business_desc=business_desc,
            business_scenario=business_scenario,
            journey=journey,
            deep_research_results=step5_deep_research_results,
            parlant_relation_snippet=parlant_relation_snippet,
            template_guidelines=guidelines,
            observations_preview=obs_preview,
            primary_language=primary_language,
            supported_languages=supported_languages,
            orchestrator=orchestrator,
            blueprint_entry=blueprint_entry if isinstance(blueprint_entry, dict) else None,
            main_activation_condition=main_activation_condition,
        )
        if llm_merged:
            local_list = llm_merged
    stabilized_local = _stabilize_local_guideline_conditions(
        local_list,
        node_id=node_id,
        node_name=node_name,
        journey=journey,
    )
    deduped_local = _heuristic_dedupe_local_guidelines(stabilized_local, global_texts)
    filtered_local, removed_vague = filter_vague_guidelines(
        deduped_local,
        policy=guideline_quality_policy,
    )
    if removed_vague:
        logger.warning(
            "Step5节点[%s]过滤模糊condition局部guideline: removed=%d",
            node_name,
            len(removed_vague),
        )
    local_quota_cfg = get_quota_config(soft_quota_policy, "branch_node_guidelines")
    filtered_local, local_quota_audit = apply_soft_cap_with_backstop(
        filtered_local,
        local_quota_cfg,
    )
    if not filtered_local and (deduped_local or local_list):
        fallback_guideline = _pick_minimum_backstop_guideline(
            candidates=deduped_local if deduped_local else local_list,
            template_guidelines=template_local_list,
            guideline_quality_policy=guideline_quality_policy,
        )
        if fallback_guideline:
            fallback_guideline["keep_mode"] = "backstop"
            fallback_guideline["keep_reason"] = "minimum_guideline_guard"
            filtered_local = [fallback_guideline]
    guidelines["sop_scoped_guidelines"] = filtered_local
    guidelines_file = node_dir / f"step5_guidelines_{node_id}.json"
    guidelines_file.write_text(json.dumps(guidelines, ensure_ascii=False, indent=2), encoding="utf-8")

    # 3) glossary - 子节点默认不生成；开启 branch_nodes.generate_glossary 后才挖掘
    if not branch_glossary_on:
        glossary = _build_empty_glossary(
            main_journey_name=main_journey_name,
            node_id=node_id,
            node_name=node_name,
            skip_reason="branch_glossary_disabled",
        )
    elif embedded_package and embedded_package.get("sop_glossary_terms"):
        glossary = {
            "agent_id": f"{main_journey_name}_agent_001",
            "remark": "BranchSOPGenerator 同步生成：与本 branch journey 状态流同源的术语",
            "terms": embedded_package.get("sop_glossary_terms", []),
        }
    else:
        glossary = await _generate_glossary_via_agent(
            main_journey_name=main_journey_name,
            node_id=node_id,
            node_name=node_name,
            business_desc=business_desc,
            business_scenario=business_scenario,
            primary_language=primary_language,
            supported_languages=supported_languages,
            existing_glossary_names=existing_glossary_names,
            orchestrator=orchestrator,
        )
    glossary_file = node_dir / f"step5_glossary_{node_id}.json"
    glossary_file.write_text(json.dumps(glossary, ensure_ascii=False, indent=2), encoding="utf-8")

    # 4) tools - 优先使用 branch package 同源语义元素；允许 tools 为空但 variables 非空
    if embedded_package and (
        embedded_package.get("sop_tools")
        or embedded_package.get("sop_variables")
    ):
        tools = {
            "tools": embedded_package.get("sop_tools", []),
            "variables": embedded_package.get("sop_variables", []),
            "remark": "BranchSOPGenerator 同步生成：与本 branch journey 状态流同源的工具/变量规划",
        }
    else:
        tools = _build_node_tools(main_journey_name=main_journey_name, node_id=node_id, node_name=node_name)
    tools_file = node_dir / f"step5_tools_{node_id}.json"
    tools_file.write_text(json.dumps(tools, ensure_ascii=False, indent=2), encoding="utf-8")

    # 5) observations - SOP专属 observation（可由 parlant_output.generate_sop_observations 关闭）
    observations_file = node_dir / f"sop_observations_{node_id}.json"
    if generate_sop_observations:
        if embedded_package and embedded_package.get("sop_observations"):
            observations = {
                "sop_id": embedded_package["sop_id"],
                "sop_title": embedded_package["sop_title"],
                "remark": "BranchSOPGenerator 同步生成：与本 branch journey 状态流同源的 observations",
                "sop_observations": embedded_package.get("sop_observations", []),
            }
        else:
            observations = _build_sop_observations(
                main_journey_name=main_journey_name,
                node_id=node_id,
                node_name=node_name,
                business_desc=business_desc,
            )
        obs_list = _ensure_list(observations.get("sop_observations", []))
        obs_quota_cfg = get_quota_config(soft_quota_policy, "branch_node_observations")
        obs_list, _obs_quota_audit = apply_soft_cap_with_backstop(obs_list, obs_quota_cfg)
        if not obs_list:
            source_obs = _ensure_list(
                _build_sop_observations(
                    main_journey_name=main_journey_name,
                    node_id=node_id,
                    node_name=node_name,
                    business_desc=business_desc,
                ).get("sop_observations", [])
            )
            if source_obs:
                fallback_obs = dict(source_obs[0])
                fallback_obs["keep_mode"] = "backstop"
                fallback_obs["keep_reason"] = "minimum_observation_guard"
                obs_list = [fallback_obs]
        observations["sop_observations"] = obs_list
        observations_file.write_text(
            json.dumps(observations, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    # 6) summary
    summary = _build_summary(node_id=node_id, node_name=node_name)
    summary_file = node_dir / f"step5_summary_{node_id}.md"
    summary_file.write_text(summary, encoding="utf-8")

    return NodeTaskOutput(
        node_id=node_id,
        node_name=node_name,
        journey_file=journey_file,
        guidelines_file=guidelines_file,
        glossary_file=glossary_file,
        tools_file=tools_file,
        summary_file=summary_file,
        observations_file=observations_file,
        skipped_by_model=bool(journey.get("skipped_by_model")),
        skip_reason=str(journey.get("skip_reason") or ""),
        removed_vague_guidelines_count=len(removed_vague),
        quota_trimmed=(
            local_quota_audit.get("selected_count", len(filtered_local)) < len(deduped_local)
            if isinstance(local_quota_audit, dict)
            else False
        ),
    )


async def step5_branch_sop_parallel_handler(context: Dict[str, Any], orchestrator) -> Dict[str, Any]:
    logger.info("Step 5(v2): mining branch SOPs per main backbone node (optional parallel)")

    output_dir = Path(context.get("output_dir", "./output/step5_branch_sop_parallel"))
    output_dir.mkdir(parents=True, exist_ok=True)

    # pipeline step 开关检查（system_config.yaml pipeline_steps.step5_branch_sop）
    _raw_ctx_cfg = context.get("config") or {}
    _raw_orch_cfg = getattr(orchestrator, "config", {}) or {}
    _skip_sys = (
        (_raw_ctx_cfg.get("system_config") if isinstance(_raw_ctx_cfg, dict) else {})
        or (_raw_ctx_cfg if isinstance(_raw_ctx_cfg, dict) else {})
        or (_raw_orch_cfg.get("system_config") if isinstance(_raw_orch_cfg, dict) else {})
        or (_raw_orch_cfg if isinstance(_raw_orch_cfg, dict) else {})
        or {}
    )
    from ..utils.pipeline_steps import is_step_enabled as _is_step_enabled
    from ..utils.pipeline_steps import write_step5_skipped_outputs as _write_step5_skipped
    if not _is_step_enabled(_skip_sys, 5):
        logger.info("Step5 skipped (pipeline_steps.step5_branch_sop.enabled=false)")
        return _write_step5_skipped(output_dir=output_dir)

    # 清理历史残留，避免旧节点（如 node_005）的分支文件在新一轮组装时被误读。
    for stale in output_dir.rglob("*.json"):
        try:
            stale.unlink()
        except Exception:
            pass
    for stale_md in output_dir.rglob("*.md"):
        try:
            stale_md.unlink()
        except Exception:
            pass

    # 回填 Step2 产物（支持从中间步骤启动）
    if not context.get("main_sop_backbone") or not context.get("global_objective"):
        step2 = _load_step2_result(context)
        context.setdefault("main_sop_backbone", step2.get("main_sop_backbone", {}))
        context.setdefault("global_objective", step2.get("global_objective", ""))
        bo = step2.get("business_objectives")
        context.setdefault(
            "core_goal",
            str(bo.get("core_goal", "") if isinstance(bo, dict) else ""),
        )

    output_base_dir = output_dir.parent.resolve()
    step3_dir = output_base_dir / "step3_global_rules_and_glossary"
    gl_ctx, _ = _load_agent_guidelines_payload(context, step3_dir)
    global_texts = _norm_texts_from_guideline_dicts(gl_ctx) if gl_ctx else []
    if not global_texts:
        _, global_texts = _load_global_guidelines(step3_dir)
    existing_glossary_names = _load_existing_glossary_names(step3_dir)
    raw_ctx_cfg = context.get("config") or {}
    raw_orch_cfg = getattr(orchestrator, "config", {}) or {}
    sys_cfg = (
        (raw_ctx_cfg.get("system_config") if isinstance(raw_ctx_cfg, dict) else {})
        or (raw_ctx_cfg if isinstance(raw_ctx_cfg, dict) else {})
        or (raw_orch_cfg.get("system_config") if isinstance(raw_orch_cfg, dict) else {})
        or (raw_orch_cfg if isinstance(raw_orch_cfg, dict) else {})
        or {}
    )
    guideline_quality_policy = _policy_dict(sys_cfg.get("guideline_quality"))
    soft_quota_policy = _policy_dict(sys_cfg.get("soft_quota_policy"))
    step5_use_llm_local_guidelines = bool(sys_cfg.get("step5_use_llm_local_guidelines", True))
    generate_sop_observations = generate_sop_observations_enabled(sys_cfg)
    if not generate_sop_observations:
        logger.info("Step5: parlant_output.generate_sop_observations=false，跳过子流程 sop_observations 生成")
    bp_cfg_full = _policy_dict(sys_cfg.get("child_journey_blueprint"))
    bp_doc = load_child_journey_blueprint(step3_dir)
    blueprints_by_id: Dict[str, Any] = {}
    if isinstance(bp_doc, dict):
        for item in _ensure_list(bp_doc.get("nodes")):
            if isinstance(item, dict) and str(item.get("node_id") or "").strip():
                blueprints_by_id[str(item["node_id"]).strip()] = item
    ce_doc = load_context_element_blueprint(step3_dir)
    context_elements_by_id: Dict[str, Any] = {}
    if isinstance(ce_doc, dict):
        for item in _ensure_list(ce_doc.get("journey_level")):
            if isinstance(item, dict) and str(item.get("node_id") or "").strip():
                context_elements_by_id[str(item["node_id"]).strip()] = item

    backbone = context.get("main_sop_backbone", {}) or {}
    nodes = _ensure_list(backbone.get("main_sop_nodes"))
    if not nodes:
        raise ValueError("Step5 requires main_sop_backbone.main_sop_nodes from Step2")
    terminal_node_id = ""
    for candidate in reversed(nodes):
        if isinstance(candidate, dict) and str(candidate.get("node_id") or "").strip():
            terminal_node_id = str(candidate.get("node_id") or "").strip()
            break
    terminal_node_id = terminal_node_id or "node_005"
    # 结束节点不生成二级 branch journey，避免在主流程中出现尾节点子分支。
    nodes = [
        n for n in nodes
        if isinstance(n, dict) and str(n.get("node_id") or "").strip() != terminal_node_id
    ]
    # 优先吸收 Step3 精化主 SOP（内存 context 优先，续跑再读盘）。
    refined_data = _resolve_refined_main_sop(context, step3_dir)
    if refined_data:
        try:
            nodes = _merge_refined_nodes_into_backbone_nodes(nodes, refined_data)
        except Exception as e:
            logger.warning(
                "Step5 合并 refined_main_sop 失败，将使用原始主干: %s: %s",
                type(e).__name__,
                e,
            )

    business_desc = str(context.get("business_desc", ""))
    business_scenario = str(context.get("business_scenario", "") or "")
    step1_main_sop_md = output_base_dir / "step1_objective_alignment_main_sop" / "main_sop.md"
    main_sop_markdown = ""
    if step1_main_sop_md.exists():
        try:
            main_sop_markdown = step1_main_sop_md.read_text(encoding="utf-8")
        except Exception:
            main_sop_markdown = ""
    clarification_answers_text = ""
    step2_answers_json = output_base_dir / "step2_requirement_clarification" / "step2_clarification_answers.json"
    if step2_answers_json.exists():
        try:
            clarification_answers_text = step2_answers_json.read_text(encoding="utf-8")
        except Exception:
            clarification_answers_text = ""

    step5_deep_research_results = ""
    deep_research_tool = (
        orchestrator.get_tool("deep_research")
        if hasattr(orchestrator, "list_tools") and "deep_research" in (orchestrator.list_tools() or [])
        else None
    )
    if deep_research_tool is not None:
        try:
            dr_query = (
                "请基于主SOP与澄清问答，给出用于二级分支挖掘的研究要点："
                "每个主节点可拆分子任务、常见异议、局部术语与可调用工具建议。"
                f" 业务描述={business_desc}; 场景={business_scenario or 'N/A'}; "
                f"主SOP摘要={(main_sop_markdown or 'N/A')[:500]}; "
                f"澄清答案摘要={(clarification_answers_text or 'N/A')[:500]}"
            )
            step5_deep_research_results = str(
                await deep_research_tool.search(
                    dr_query,
                    audit_output_dir=str(output_dir),
                    caller_agent="Step5_BranchSOPParallel",
                    query_tag="step5_branch_injected_knowledge",
                )
            )
        except Exception as e:
            logger.warning(f"Step5 deep research failed: {e}")

    primary_language = context.get("primary_language", "zh-CN")
    supported_languages = context.get("supported_languages", [primary_language])
    private_knowledge_snippet = _build_private_knowledge_snippet(context)
    user_profile_snippet = _build_user_profile_snippet(context)
    main_journey_name = _safe_id(str(context.get("agent_id", "")) or "main_journey")
    if main_journey_name == "id":
        main_journey_name = "main_journey"

    max_parallel = int(
        sys_cfg.get("max_parallel_step5_nodes")
        or ((context.get("config") or {}).get("max_parallel_step5_nodes"))
        or 1
    )
    max_parallel = max(1, max_parallel)
    sem = asyncio.Semaphore(max_parallel)

    pipeline_ctx: Dict[str, Any] = dict(context)
    pipeline_ctx["output_base_dir"] = str(output_base_dir)
    pipeline_ctx["child_journey_blueprint_cfg"] = bp_cfg_full
    pipeline_ctx["child_journey_blueprints_by_id"] = blueprints_by_id
    pipeline_ctx["context_element_blueprints_by_id"] = context_elements_by_id

    child_dr_cfg = resolve_child_sop_generation_cfg(pipeline_ctx).get("deep_research") or {}
    logger.info(
        "Step5 branch mining: parallel=%s, child_dr_mode=%s, "
        "pipeline_max_states=%s, step5_use_llm_local_guidelines=%s",
        max_parallel,
        child_dr_cfg.get("mode", "per_node"),
        (resolve_child_sop_generation_cfg(pipeline_ctx).get("pipeline") or {}).get("max_states"),
        step5_use_llm_local_guidelines,
    )

    async def _guarded(node: dict) -> NodeTaskOutput:
        async with sem:
            return await _run_node_task(
                output_dir=output_dir,
                main_journey_name=main_journey_name,
                node=node,
                business_desc=business_desc,
                business_scenario=business_scenario,
                main_sop_markdown=main_sop_markdown,
                clarification_answers_text=clarification_answers_text,
                step5_deep_research_results=step5_deep_research_results,
                private_knowledge_snippet=private_knowledge_snippet,
                user_profile_snippet=user_profile_snippet,
                primary_language=primary_language,
                supported_languages=supported_languages,
                existing_glossary_names=existing_glossary_names,
                global_texts=global_texts,
                guideline_quality_policy=guideline_quality_policy,
                soft_quota_policy=soft_quota_policy,
                orchestrator=orchestrator,
                pipeline_context=pipeline_ctx,
                step5_use_llm_local_guidelines=step5_use_llm_local_guidelines,
                generate_sop_observations=generate_sop_observations,
            )

    gathered = await asyncio.gather(*[_guarded(n) for n in nodes], return_exceptions=True)
    outputs: List[NodeTaskOutput] = []
    errors: List[str] = []
    skipped_by_model: List[Dict[str, str]] = []
    for g in gathered:
        if isinstance(g, Exception):
            errors.append(f"{type(g).__name__}: {g}")
        else:
            outputs.append(g)
            if hasattr(g, 'skipped_by_model') and g.skipped_by_model:
                skipped_by_model.append({
                    "node_id": g.node_id,
                    "node_name": g.node_name,
                    "skip_reason": getattr(g, 'skip_reason', '模型判断不需要二级分支'),
                })

    if errors:
        raise RuntimeError(f"Step5 node tasks failed: {errors[:3]}")
    
    if skipped_by_model:
        logger.info(f"【模型决策】共{len(skipped_by_model)}个节点被模型判断为不需要二级分支: {[s['node_name'] for s in skipped_by_model]}")

    # 全局分支数量软阈值裁剪：保留高价值 branch，超额节点标记为 skipped。
    # 仅对“可用分支”做裁剪（排除被模型明确跳过的节点），避免保留名额被跳过节点占用。
    branch_quota_cfg = get_quota_config(soft_quota_policy, "branch_total")
    active_outputs = [o for o in outputs if not bool(getattr(o, "skipped_by_model", False))]
    branch_items = [{"node_id": o.node_id, "node_name": o.node_name} for o in active_outputs]
    kept_branch_items, branch_quota_audit = apply_soft_cap_with_backstop(branch_items, branch_quota_cfg)
    kept_branch_ids = {str(x.get("node_id", "")).strip() for x in kept_branch_items}
    protected_blueprint_ids = set()
    for o in active_outputs:
        nid = str(o.node_id or "").strip()
        bp_item = blueprints_by_id.get(nid) if isinstance(blueprints_by_id, dict) else None
        if isinstance(bp_item, dict) and bp_item.get("needs_branch") is True:
            protected_blueprint_ids.add(nid)
            continue
        node_item = next(
            (n for n in nodes if isinstance(n, dict) and str(n.get("node_id") or "").strip() == nid),
            None,
        )
        anchor = node_item.get("child_generation_anchor") if isinstance(node_item, dict) and isinstance(node_item.get("child_generation_anchor"), dict) else {}
        if bool(anchor.get("must_generate_branch")):
            protected_blueprint_ids.add(nid)
    # 关键保护：由 Step3 蓝图/节点契约确认必须生成的 branch 不参与 soft quota 丢弃。
    # 但不得超过 branch_total.soft_cap，否则 Step9 会因 branch 目录数超标触发整链返工。
    branch_soft_cap = int(branch_quota_cfg.get("soft_cap") or 0)
    if branch_soft_cap > 0 and len(protected_blueprint_ids) > branch_soft_cap:
        ordered_protected = sorted(protected_blueprint_ids)
        overflow_protected = set(ordered_protected[branch_soft_cap:])
        protected_blueprint_ids = set(ordered_protected[:branch_soft_cap])
        logger.warning(
            "Step5 blueprint branch protection capped to soft_cap=%s, no longer protecting %s",
            branch_soft_cap,
            sorted(overflow_protected),
        )
    if protected_blueprint_ids:
        kept_branch_ids.update(protected_blueprint_ids)
    dropped_branch_ids = [o.node_id for o in active_outputs if o.node_id and o.node_id not in kept_branch_ids]

    # 非零兜底：当所有节点都被模型跳过，至少恢复 1 个 branch（否则下游会出现 branch=0）。
    if not kept_branch_ids and outputs:
        fallback_output = outputs[0]
        kept_branch_ids.add(str(fallback_output.node_id or "").strip())
        try:
            journey_data = json.loads(fallback_output.journey_file.read_text(encoding="utf-8"))
        except Exception:
            journey_data = {}
        if not isinstance(journey_data, dict):
            journey_data = {}
        journey_data["skipped_by_model"] = False
        journey_data["skip_reason"] = ""
        journey_data["keep_mode"] = "backstop"
        journey_data["keep_reason"] = "minimum_branch_guard"
        fallback_output.journey_file.write_text(json.dumps(journey_data, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.warning("Step5 minimum_branch_guard activated: force keep node_id=%s", fallback_output.node_id)
    if dropped_branch_ids:
        logger.warning("Step5分支软阈值裁剪: dropped=%s, audit=%s", dropped_branch_ids, branch_quota_audit)
        for o in outputs:
            if o.node_id not in dropped_branch_ids:
                continue
            try:
                journey_data = json.loads(o.journey_file.read_text(encoding="utf-8"))
            except Exception:
                journey_data = {}
            if not isinstance(journey_data, dict):
                journey_data = {}
            journey_data["skipped_by_model"] = True
            journey_data["skip_reason"] = "soft_quota_branch_total"
            journey_data["soft_quota_dropped"] = True
            o.journey_file.write_text(json.dumps(journey_data, ensure_ascii=False, indent=2), encoding="utf-8")

            try:
                g_data = json.loads(o.guidelines_file.read_text(encoding="utf-8"))
            except Exception:
                g_data = {}
            if isinstance(g_data, dict):
                g_data["skipped"] = True
                g_data["skip_reason"] = "soft_quota_branch_total"
                o.guidelines_file.write_text(json.dumps(g_data, ensure_ascii=False, indent=2), encoding="utf-8")

            try:
                obs_data = json.loads(o.observations_file.read_text(encoding="utf-8"))
            except Exception:
                obs_data = {}
            if isinstance(obs_data, dict):
                obs_data["skipped"] = True
                obs_data["skip_reason"] = "soft_quota_branch_total"
                o.observations_file.write_text(json.dumps(obs_data, ensure_ascii=False, indent=2), encoding="utf-8")

    # Step5 合规门控（最小）：检查每个 node 的关键文件存在（跳过被模型决策跳过的节点）
    await orchestrator.initialize_agent(agent_type="ComplianceCheckAgent", agent_name="ComplianceCheckAgent")
    compliance_files: List[str] = []
    for o in outputs:
        # 跳过被模型决策跳过的节点
        if hasattr(o, 'skipped_by_model') and o.skipped_by_model:
            continue
        compliance_files.extend(
            [
                str(o.journey_file),
                str(o.guidelines_file),
                str(o.glossary_file),
                str(o.tools_file),
            ]
        )
    pipeline_cfg_for_bounds = (
        (resolve_child_sop_generation_cfg(context).get("pipeline") or {})
        if isinstance(resolve_child_sop_generation_cfg(context), dict)
        else {}
    )
    branch_min_states, branch_max_states = resolve_global_branch_state_bounds(
        pipeline_cfg_for_bounds,
        sys_cfg=sys_cfg,
    )
    bounds_by_node: Dict[str, Dict[str, int]] = {}
    for o in outputs:
        if hasattr(o, "skipped_by_model") and o.skipped_by_model:
            continue
        nid = str(getattr(o, "node_id", "") or "").strip()
        if not nid:
            continue
        bp = blueprints_by_id.get(nid) if isinstance(blueprints_by_id, dict) else None
        nmin, nmax = resolve_branch_state_caps_from_blueprint(
            bp if isinstance(bp, dict) else None,
            pipeline_cfg_for_bounds,
        )
        gate_slack = int(
            ((sys_cfg.get("compliance_gate") or {}).get("branch_state_count_slack") or 0)
            if isinstance(sys_cfg.get("compliance_gate"), dict)
            else 0
        )
        bounds_by_node[nid] = {
            "min": nmin,
            "max": min(nmax + max(0, gate_slack), branch_max_states),
        }
    compliance_ctx = {
        "stage": "step5_branch_sop_parallel",
        "output_dir": str(output_dir),
        "step_num": context.get("step_num"),
        "files": compliance_files,
        "branch_state_min": branch_min_states,
        "branch_state_max": branch_max_states,
        "branch_state_bounds_by_node": bounds_by_node,
    }
    compliance_res = await orchestrator.execute_agent(
        agent_name="ComplianceCheckAgent",
        task="对 Step5 二级分支产物做门控校验（结构/关键字段/非空），不通过则终止",
        context=compliance_ctx,
    )
    from ..utils.compliance_gate import enforce_compliance_gate

    enforce_compliance_gate(
        compliance_res if isinstance(compliance_res, dict) else None,
        stage="step5_branch_sop_parallel",
        sys_cfg=sys_cfg,
        context=context,
    )

    output_files = []
    for o in outputs:
        output_files.extend(
            [
                str(o.journey_file),
                str(o.guidelines_file),
                str(o.glossary_file),
                str(o.tools_file),
                str(o.observations_file),
                str(o.summary_file),
            ]
        )
    if isinstance(compliance_res, dict):
        output_files.extend(_ensure_list(compliance_res.get("output_files")))

    return {
        "step5_nodes": [{"node_id": o.node_id, "node_name": o.node_name, "skipped_by_model": getattr(o, 'skipped_by_model', False)} for o in outputs],
        "output_files": output_files,
        # 供 Step7 子旅程分配等后续步骤引用（过长时截断以免 context 膨胀）
        "step5_deep_research_results": (step5_deep_research_results or "")[:12000],
        "metadata": {
            "node_count": len(outputs),
            "parallel_limit": max_parallel,
            "skipped_by_model_count": len(skipped_by_model),
            "removed_vague_guidelines_count": sum(getattr(o, "removed_vague_guidelines_count", 0) for o in outputs),
            "skipped_by_model": skipped_by_model,
            "soft_quota_branch_total_audit": branch_quota_audit,
            "soft_quota_dropped_branch_ids": dropped_branch_ids,
            "private_knowledge_enabled": bool(context.get("private_knowledge_enabled", False)),
            "private_knowledge_used": bool(private_knowledge_snippet),
            "private_knowledge_items_count": int(context.get("private_knowledge_items_count", 0) or 0),
        },
    }

