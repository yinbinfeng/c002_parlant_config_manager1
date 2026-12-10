#!/usr/bin/env python3
"""
step7_config_assembly.py
文件格式: Python 源码

Step 7（v2）: Parlant 配置组装
- 整合step3-step6的文件，按parlant目录结构重组
- 生成主journey的sop.json和sop_guidelines.json
- 建立父子journey链接关系
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import shutil
import traceback
import json
import re
from datetime import datetime
from json_repair import repair_json

from ..utils.file_utils import write_markdown, write_json
from ..utils.logger import logger
from ..utils.main_sop_business_rewriter import (
    lock_flat_transition_targets,
    rewrite_main_sop_business_readable,
)
from ..utils.main_sop_transition_coherence import (
    patch_main_sop_declared_branch_edges,
    reconcile_invented_numeric_params,
    scrub_unsourced_numeric_params,
)
from ..utils.child_sop_instruction_shape import polish_main_sop_states, resolve_main_instruction_policy
from ..utils.main_sop_state_description import (
    build_main_state_descriptions,
    resolve_main_state_description_policy,
)
from ..utils.context_signal_catalog import refine_context_signal_package_via_llm
from ..utils.tool_context_binding import infer_tool_context_bindings_via_llm
from .step3_global_guidelines import _ensure_global_rule_closed_loop
from ..utils.main_sop_child_journey_allocator import finalize_child_journey_maps_for_assembly
from ..utils.child_journey_blueprint import load_child_journey_blueprint
from ..utils.context_element_blueprint import load_context_element_blueprint
from ..utils.question_confirm_context import is_question_confirm_quality_path
from ..utils.variable_values_enrichment import (
    enrich_variable_values_via_llm,
    enrich_variable_values_with_rules,
)
from ..utils.guideline_quality import filter_vague_guidelines
from ..utils.journey_guideline_generation import (
    build_journey_guidelines_from_seeds,
    generate_journey_scoped_guidelines,
)
from ..utils.fidelity_corpus import clarification_answers_text
from ..utils.instruction_completion import (
    complete_defective_instructions_via_llm,
    fill_missing_instruction_points_from_source,
    fill_missing_instruction_points_via_llm,
)
from ..utils.guideline_semantic_dedupe import (
    dedupe_guidelines_intra,
    strip_node_refs_from_global_guidelines,
)
from ..utils.guideline_fact_grounding import sanitize_guideline_literal_facts
from ..utils.main_sop_quality_gate import (
    ensure_pre_terminal_safety_transition,
    escalation_condition_for_language,
    sanitize_main_sop_state_fields,
    validate_main_sop_quality,
)
from ..utils.main_journey_mutator_audit import (
    build_mutator_execution_record,
    journey_content_hash,
    mark_mutator_record_rolled_back,
    mutator_authorization_issues,
    registered_main_journey_mutators,
    validate_mutator_execution_records,
)
from ..utils.parlant_journey_shape import _finalize_main_journey_parlant_shape
from ..utils.main_journey_description import apply_main_journey_description, generate_main_journey_description
from ..utils.main_journey_activation_builder import (
    _is_complete_customer_example,
    build_main_journey_activation,
)
from ..utils.glossary_domain_guard import coerce_glossary_for_business, glossary_terms_match_business
from ..utils.parlant_element_policy import (
    generate_agent_observability_enabled,
    generate_agent_observations_enabled,
    generate_sop_observations_enabled,
    generate_tools_glossary_variables_enabled,
    generate_user_profiles_in_package_enabled,
    generate_variables_enabled,
    strip_observation_links_from_guidelines,
)
from ..utils.main_child_trigger_authority import (
    apply_main_child_triggers_from_blueprint,
    ensure_main_child_journey_triggers_language,
)
from ..utils.business_text_utils import (
    NODE_DISPLAY_NAME_MAX_LEN,
    dedupe_business_text,
    derive_close_transition_condition,
    is_generic_exit_condition,
    node_allows_p0_close,
    normalize_planned_transitions,
    normalize_non_numeric_leading_display_name,
    resolve_close_target_state_id,
    resolve_main_sop_safety_state_id,
    resolve_main_sop_terminal_state_id,
    shorten_node_display_name,
    terminal_main_state_id,
)
from ..utils.sop_variable_extract import extract_variables_from_sop_context
from ..utils.main_sop_semantic_enricher import enrich_main_sop_business_semantics
from ..utils.main_sop_semantic_audit import audit_main_sop_semantics
from ..utils.main_sop_transition_coherence import (
    detect_main_transition_coherence_issues,
    repair_main_transition_coherence,
)
from ..utils.clarification_semantics import build_clarification_node_hints
from ..utils.glossary_policy import (
    emit_step5_per_node_glossary_files,
    merge_step5_glossary_into_master,
)
from ..utils.pipeline_steps import (
    is_child_journey_pipeline_enabled,
    is_step_enabled,
    write_step4_skipped_outputs,
)
from ..utils.runtime_canned_response_shape import normalize_agent_canned_responses_payload
from ..utils.runtime_payload_shape import normalize_agent_guidelines_payload, normalize_sop_guidelines_payload
from ..utils.canned_reference_integrity import (
    reconcile_and_prune_unbound_canned_references,
)
from ..utils.runtime_glossary_shape import normalize_glossary_master_payload
from ..utils.runtime_variable_filter import (
    bind_and_filter_agent_variables,
    build_variable_file_map_from_agent_root,
    filter_and_normalize_agent_variables_from_root,
    normalize_agent_variables_output,
)
from ..utils.retriever_normalization import (
    build_default_retrievers,
    normalize_retriever_list,
)
from ..utils.sop_requirement_manifest import (
    format_contract_issue,
    validate_journey_contract,
)
from ..utils.language_utils import (
    condition_text_is_blank,
    contains_cjk_text,
    english_condition_is_observable,
    english_instruction_is_actionable,
    english_safe_business_anchor,
    english_text_has_fullwidth_punctuation,
    is_english_language,
    natural_language_blob_wrong_language,
    normalize_payload_language,
    restore_emptied_transition_conditions,
    sanitize_glossary_payload_for_primary,
    sanitize_main_sop_payload_for_primary,
    sanitize_natural_language_for_primary,
    uses_pipeline_llm_language_rewrite,
)
from ..pipeline.rework_planner import select_assembly_rework_restart_step

# 组装整合问题：以下视为辅助产物，不触发 Step5 返工
_AUXILIARY_INTEGRATION_MARKERS: Tuple[str, ...] = (
    "tool_impl placeholder",
    "用户画像",
    "global canned",
    "global observations",
    "提取步骤",
    "agent_observations",
    "全局话术",
    "全局observation",
)

_MAIN_GRAPH_REWORK_MARKERS: Tuple[str, ...] = (
    "chat_state:",
    "main_sop_graph:",
    "main_sop_source:",
    "main_sop_validation:",
    "main_journey_shadow:",
    "connectivity:",
    "inline_flow 来源拓扑未通过",
    "主SOP主干不存在",
    "主SOP主干加载失败",
)


def _integration_issues_for_rework(
    issues: List[str],
    *,
    main_only: bool,
) -> List[str]:
    if not main_only:
        return list(issues)
    return [
        item
        for item in issues
        if any(marker in item for marker in _MAIN_GRAPH_REWORK_MARKERS)
        if not any(marker in item for marker in _AUXILIARY_INTEGRATION_MARKERS)
    ]


def _refresh_main_preflight_integration_issues(
    issues: List[str],
    current_preflight_issues: List[str],
) -> List[str]:
    """Replace stale graph diagnostics with the authoritative final preflight."""

    retained = [
        item
        for item in issues
        if not str(item).startswith(("connectivity:", "main_sop_validation:"))
    ]
    retained.extend(
        f"main_sop_validation:{item}"
        for item in current_preflight_issues
        if str(item).strip()
    )
    return retained


def _select_step8_rework_restart_step(
    issues: List[str],
    *,
    configured_step: int,
) -> int:
    """Compatibility wrapper for the centralized rework planner."""

    return select_assembly_rework_restart_step(
        issues,
        configured_step=configured_step,
    )


def _source_contract_blockers_for_repair_transaction(
    sop: Dict[str, Any],
    manifest: Dict[str, Any],
) -> List[str]:
    """Return stable source-contract blockers used by Step8 repair transactions."""

    if not isinstance(sop, dict) or not isinstance(manifest, dict) or not manifest:
        return []
    result = validate_journey_contract(sop, manifest)
    return sorted(
        {
            format_contract_issue(item)
            for item in (result.get("blockers") or [])
            if isinstance(item, dict)
        }
    )


def _repair_transaction_regressions(
    before_health: Dict[str, Any],
    after_health: Dict[str, Any],
    before_contract_blockers: List[str],
    after_contract_blockers: List[str],
) -> List[str]:
    regressions = [
        metric
        for metric, before_count in (before_health.get("counts") or {}).items()
        if int((after_health.get("counts") or {}).get(metric, 0))
        > int(before_count or 0)
    ]
    if set(after_contract_blockers) - set(before_contract_blockers):
        regressions.append("source_contract")
    return regressions


def _build_global_guidelines_output_payload(
    payload: Dict[str, Any],
    *,
    agent_name: str,
    primary_language: str,
) -> Dict[str, Any]:
    """生成全局 guideline 落盘结构，确保首次写入和 canned 清洗后的重写口径一致。"""

    guidelines_to_write = dict(payload or {})
    if primary_language == "en-US":
        remark = sanitize_natural_language_for_primary(
            str(guidelines_to_write.get("remark") or ""),
            primary_language,
        )
        if not remark or len(remark) < 16 or remark.count("/") >= 2:
            remark = f"Global agent guidelines for {agent_name.replace('_', ' ')}."
        guidelines_to_write["remark"] = remark
    return normalize_agent_guidelines_payload(guidelines_to_write)


def _derive_agent_id(text: str) -> str:
    """无显式 agent 名时，从业务文本生成路径安全 slug（不依赖行业关键词表）。"""
    import hashlib

    raw = _coerce_business_text(text)
    slug = _normalize_agent_package_slug(raw)
    if slug:
        return slug[:32]
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8] if raw else "unknown"
    return f"parlant_agent_{digest}"[:32]


def _coerce_business_text(value: Any) -> str:
    """将 context/API 中的业务描述规范为字符串（兼容误传入 dict）。"""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("business_desc", "text", "description", "value"):
            inner = value.get(key)
            if isinstance(inner, str) and inner.strip():
                return inner.strip()
        return ""
    if value is None:
        return ""
    return str(value).strip()


def _norm_text(text: str) -> str:
    s = _coerce_business_text(text).lower()
    s = re.sub(r"\s+", " ", s)
    return s


def _resolve_main_journey_name(context: Dict[str, Any]) -> str:
    """主 journey 目录名：优先 API 传入的 agent 包名，避免行业关键词硬编码。"""
    agent_name, explicit = _resolve_agent_directory_name(context)
    if explicit and agent_name:
        base = agent_name[:-5] if agent_name.endswith("_main") else agent_name
        journey = f"{base}_main" if base else "main_journey"
        return re.sub(r"[^a-z0-9_]+", "_", journey.lower()).strip("_")[:48] or "main_journey"
    sop_title = str(context.get("main_sop_title") or "").strip()
    if sop_title:
        slug = _normalize_agent_package_slug(sop_title)
        return f"{slug}_main"[:48] if slug else "main_journey"
    return "main_journey"


def _strip_child_journeys_from_main_sop(main_journey_sop: Dict[str, Any]) -> Dict[str, Any]:
    """主流程-only 组装：清空各 state 的 child_journeys。"""
    if not isinstance(main_journey_sop, dict):
        return main_journey_sop
    for st in _ensure_list(main_journey_sop.get("sop_states")):
        if isinstance(st, dict):
            st["child_journeys"] = []
    return main_journey_sop


def _normalize_agent_package_slug(raw: str) -> str:
    """将用户输入规范为 agents/ 下目录可用的 slug（小写、下划线、最长 32）。

    纯中文或符号会先尝试拼音转写，仍无法得到合法片段时使用 sha1 前缀兜底，
    以便 API 传入中文 agentName 时仍可生成路径安全的目录名。
    """
    import hashlib

    s = (raw or "").strip()
    if not s:
        raise ValueError("agent 包目录名不能为空")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", s)
    slug = re.sub(r"_+", "_", slug).strip("_").lower()
    if not slug:
        try:
            from pypinyin import lazy_pinyin

            py = lazy_pinyin(s)
            ascii_basis = "_".join(py) if py else ""
        except Exception:
            ascii_basis = ""
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", ascii_basis)
        slug = re.sub(r"_+", "_", slug).strip("_").lower()
    if not slug:
        digest = hashlib.sha1(s.encode("utf-8")).hexdigest()[:12]
        slug = f"agent_{digest}"
    slug = slug[:32].rstrip("_")
    if not slug:
        raise ValueError("agent 包目录名规范化后为空，请调整")
    return slug


def _to_ascii_slug(raw: str, fallback: str = "item", max_len: int = 64) -> str:
    """输出仅包含英文/数字/下划线的路径安全片段。"""
    s = (raw or "").strip().lower()
    s = re.sub(r"[^a-z0-9]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    if not s:
        s = fallback
    return s[:max_len].rstrip("_") or fallback


def _infer_node_id_from_journey_name(name: str) -> str:
    s = str(name or "").strip().lower()
    if not s:
        return ""
    m = re.search(r"node_\d{3}", s)
    return m.group(0) if m else ""


def _strengthen_journey_relations(
    *,
    journey_name: str,
    sop_id: str,
    guidelines: List[dict],
    canned_responses: List[dict],
    observations: List[dict],
) -> Tuple[List[dict], List[dict], List[dict]]:
    """补齐并强化 journey 内 SOP/guideline/observation/response 的双向关联。"""
    gl_ids = {str(x.get("guideline_id", "")).strip() for x in guidelines if isinstance(x, dict)}
    obs_ids = {str(x.get("observation_id", "")).strip() for x in observations if isinstance(x, dict)}
    cr_ids = {str(x.get("canned_response_id", "")).strip() for x in canned_responses if isinstance(x, dict)}
    obs_to_gl: Dict[str, List[str]] = {}
    cr_to_gl: Dict[str, List[str]] = {}
    for obs in observations:
        if not isinstance(obs, dict):
            continue
        oid = str(obs.get("observation_id", "")).strip()
        bind_gl = [str(x).strip() for x in (obs.get("bind_guideline_ids") or []) if str(x).strip() in gl_ids]
        if oid and bind_gl:
            obs_to_gl[oid] = bind_gl
        obs["source_sop_id"] = sop_id
        obs["source_journey"] = str(obs.get("source_journey") or journey_name)

    for cr in canned_responses:
        if not isinstance(cr, dict):
            continue
        cid = str(cr.get("canned_response_id", "")).strip()
        bind_gl = [str(x).strip() for x in (cr.get("bind_guideline_ids") or []) if str(x).strip() in gl_ids]
        if cid and bind_gl:
            cr_to_gl[cid] = bind_gl

    for g in guidelines:
        if not isinstance(g, dict):
            continue
        gid = str(g.get("guideline_id", "")).strip()
        dep = [str(x).strip() for x in (g.get("dependencies") or []) if str(x).strip() in obs_ids]
        bind_obs = [str(x).strip() for x in (g.get("bind_observation_ids") or []) if str(x).strip() in obs_ids]
        merged_obs = []
        seen_obs = set()
        for oid in dep + bind_obs:
            if oid not in seen_obs:
                seen_obs.add(oid)
                merged_obs.append(oid)
        if not merged_obs and obs_ids:
            # 当软阈值裁剪导致原链路断裂时，回填一个本journey内可用 observation，保证链路可追踪。
            merged_obs = [next(iter(obs_ids))]
        g["dependencies"] = merged_obs
        g["bind_observation_ids"] = merged_obs
        g["source_sop_id"] = sop_id
        g["source_journey"] = str(g.get("source_journey") or journey_name)

        # 反向兜底：若 observation 声明绑定了 guideline，但 guideline 尚未声明依赖，则回填。
        for oid, bind_gl in obs_to_gl.items():
            if gid in bind_gl and oid not in g["dependencies"]:
                g["dependencies"].append(oid)
                g["bind_observation_ids"].append(oid)
        bind_cr = [str(x).strip() for x in (g.get("bind_canned_response_ids") or []) if str(x).strip() in cr_ids]
        for cid, bind_gl in cr_to_gl.items():
            if gid in bind_gl and cid not in bind_cr:
                bind_cr.append(cid)
        # 不强制创建 canned_response：LLM 关系映射未指定时留空，由 Step7 按需组装
        g["bind_canned_response_ids"] = bind_cr

    strengthened_canned: List[dict] = []
    for cr in canned_responses:
        if not isinstance(cr, dict):
            continue
        bind_gl = [str(x).strip() for x in (cr.get("bind_guideline_ids") or []) if str(x).strip() in gl_ids]
        if not bind_gl:
            continue
        cr["bind_guideline_ids"] = bind_gl
        cr["source_sop_id"] = sop_id
        cr["source_journey"] = str(cr.get("source_journey") or journey_name)
        strengthened_canned.append(cr)

    return guidelines, strengthened_canned, observations


def _build_journey_relation_summary(
    *,
    journey_name: str,
    sop_id: str,
    guidelines: List[dict],
    observations: List[dict],
    canned_responses: List[dict],
) -> Dict[str, Any]:
    """构建 journey 级关系摘要，便于审阅和回归比对。"""
    gl_ids = {str(x.get("guideline_id", "")).strip() for x in guidelines if isinstance(x, dict)}
    obs_ids = {str(x.get("observation_id", "")).strip() for x in observations if isinstance(x, dict)}
    cr_ids = {str(x.get("canned_response_id", "")).strip() for x in canned_responses if isinstance(x, dict)}

    gl_links: List[Dict[str, Any]] = []
    for g in guidelines:
        if not isinstance(g, dict):
            continue
        gid = str(g.get("guideline_id", "")).strip()
        deps = [str(x).strip() for x in (g.get("dependencies") or []) if str(x).strip()]
        bind_obs = [str(x).strip() for x in (g.get("bind_observation_ids") or []) if str(x).strip()]
        bind_cr = [str(x).strip() for x in (g.get("bind_canned_response_ids") or []) if str(x).strip()]
        gl_links.append(
            {
                "guideline_id": gid,
                "source_sop_id": str(g.get("source_sop_id", "")).strip(),
                "to_observations": [x for x in deps + bind_obs if x in obs_ids],
                "to_canned_responses": [x for x in bind_cr if x in cr_ids],
            }
        )

    obs_links: List[Dict[str, Any]] = []
    for o in observations:
        if not isinstance(o, dict):
            continue
        oid = str(o.get("observation_id", "")).strip()
        bind_gl = [str(x).strip() for x in (o.get("bind_guideline_ids") or []) if str(x).strip() in gl_ids]
        obs_links.append(
            {
                "observation_id": oid,
                "source_sop_id": str(o.get("source_sop_id", "")).strip(),
                "to_guidelines": bind_gl,
            }
        )

    cr_links: List[Dict[str, Any]] = []
    for c in canned_responses:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("canned_response_id", "")).strip()
        bind_gl = [str(x).strip() for x in (c.get("bind_guideline_ids") or []) if str(x).strip() in gl_ids]
        cr_links.append(
            {
                "canned_response_id": cid,
                "source_sop_id": str(c.get("source_sop_id", "")).strip(),
                "to_guidelines": bind_gl,
            }
        )

    return {
        "journey_name": journey_name,
        "sop_id": sop_id,
        "generated_at": datetime.now().isoformat(),
        "counts": {
            "guidelines": len(guidelines),
            "observations": len(observations),
            "canned_responses": len(canned_responses),
            "guideline_with_observation_links": sum(
                1 for x in gl_links if (x.get("to_observations") or [])
            ),
            "guideline_with_response_links": sum(
                1 for x in gl_links if (x.get("to_canned_responses") or [])
            ),
        },
        "guideline_links": gl_links,
        "observation_links": obs_links,
        "canned_response_links": cr_links,
    }


def _sop_language_rewrite_integrity_issues(
    rewritten: Dict[str, Any],
    original: Dict[str, Any],
    *,
    primary_language: str,
) -> List[str]:
    """Verify that translation preserved the executable Journey graph."""
    issues: List[str] = []
    old_states = [x for x in (original.get("sop_states") or []) if isinstance(x, dict)]
    new_states = [x for x in (rewritten.get("sop_states") or []) if isinstance(x, dict)]
    old_by_id = {str(x.get("state_id") or "").strip(): x for x in old_states}
    new_by_id = {str(x.get("state_id") or "").strip(): x for x in new_states}
    if list(old_by_id) != list(new_by_id) or "" in old_by_id or "" in new_by_id:
        issues.append("state_ids_changed")
        return issues
    english = is_english_language(primary_language)
    for sid, old_state in old_by_id.items():
        new_state = new_by_id[sid]
        state_name = str(new_state.get("state_name") or "").strip()
        instruction = str(new_state.get("instruction") or "").strip()
        exit_condition = str(new_state.get("exit_condition") or "").strip()
        if not state_name or condition_text_is_blank(state_name):
            issues.append(f"blank_state_name:{sid}")
        elif state_name[0].isdigit():
            issues.append(f"numeric_leading_state_name:{sid}")
        elif english and (
            contains_cjk_text(state_name)
            or not re.search(r"[A-Za-z]", state_name)
            or english_text_has_fullwidth_punctuation(state_name)
        ):
            issues.append(f"invalid_english_state_name:{sid}")
        if not instruction or condition_text_is_blank(instruction):
            issues.append(f"blank_instruction:{sid}")
        elif english and not english_instruction_is_actionable(instruction):
            issues.append(f"invalid_english_instruction:{sid}")
        if not exit_condition or condition_text_is_blank(exit_condition):
            issues.append(f"blank_exit_condition:{sid}")
        elif english and not english_condition_is_observable(exit_condition):
            issues.append(f"invalid_english_exit_condition:{sid}")
        for field in ("description", "node_key_info"):
            value = new_state.get(field)
            text = (
                json.dumps(value, ensure_ascii=False)
                if isinstance(value, (dict, list))
                else str(value or "").strip()
            )
            if english and text and (
                contains_cjk_text(text)
                or not re.search(r"[A-Za-z]", text)
                or english_text_has_fullwidth_punctuation(text)
            ):
                issues.append(f"invalid_english_{field}:{sid}")
        old_targets = [
            str(x.get("target_state_id") or "").strip()
            for x in (old_state.get("transitions") or [])
            if isinstance(x, dict)
        ]
        new_transitions = [
            x for x in (new_state.get("transitions") or []) if isinstance(x, dict)
        ]
        new_targets = [str(x.get("target_state_id") or "").strip() for x in new_transitions]
        if old_targets != new_targets:
            issues.append(f"transition_targets_changed:{sid}")
            continue
        for transition in new_transitions:
            condition = str(transition.get("condition") or "").strip()
            if condition_text_is_blank(condition):
                issues.append(f"blank_transition_condition:{sid}")
            elif english and not english_condition_is_observable(condition):
                issues.append(f"invalid_english_transition_condition:{sid}")
    return issues


def _trigger_example_rewrite_integrity_issues(
    rewritten: Dict[str, Any],
    original: Dict[str, Any],
    *,
    primary_language: str,
) -> List[str]:
    """Ensure final translation keeps every trigger example complete and usable."""
    issues: List[str] = []
    old_conditions = original.get("trigger_conditions") or []
    if not isinstance(old_conditions, list) or not old_conditions:
        return issues
    new_conditions = rewritten.get("trigger_conditions") or []
    if not isinstance(new_conditions, list) or len(new_conditions) != len(old_conditions):
        return ["trigger_conditions_changed"]
    for index, (old_condition, new_condition) in enumerate(
        zip(old_conditions, new_conditions)
    ):
        if not isinstance(old_condition, dict) or not isinstance(new_condition, dict):
            issues.append(f"trigger_condition_shape_changed:{index}")
            continue
        if not str(new_condition.get("trigger") or "").strip():
            issues.append(f"blank_trigger:{index}")
        old_examples = old_condition.get("trigger_examples") or []
        new_examples = new_condition.get("trigger_examples") or []
        if not isinstance(old_examples, list) or not isinstance(new_examples, list):
            issues.append(f"trigger_examples_shape_changed:{index}")
            continue
        if len(old_examples) != len(new_examples):
            issues.append(f"trigger_examples_count_changed:{index}")
            continue
        for example_index, example in enumerate(new_examples):
            text = str(example or "").strip()
            if not text:
                issues.append(f"blank_trigger_example:{index}:{example_index}")
            elif is_english_language(primary_language) and not _is_complete_customer_example(
                text, primary_language=primary_language
            ):
                issues.append(
                    f"incomplete_english_trigger_example:{index}:{example_index}"
                )
    return issues


def _llm_language_rewrite_is_acceptable(
    parsed: Any,
    *,
    primary_language: str,
    original: Any = None,
    require_target_language: bool = True,
) -> bool:
    if not isinstance(parsed, (dict, list)):
        return False
    lang = str(primary_language or "").strip().lower()
    if require_target_language and lang.startswith("en") and contains_cjk_text(parsed):
        return False
    if isinstance(original, dict) and isinstance(parsed, dict):
        if _trigger_example_rewrite_integrity_issues(
            parsed, original, primary_language=primary_language
        ):
            return False
        if "sop_states" in original:
            integrity = _sop_language_rewrite_integrity_issues(
                parsed, original, primary_language=primary_language
            )
            if require_target_language:
                return not integrity
            return not any(
                issue == "state_ids_changed"
                or issue.startswith("transition_targets_changed:")
                for issue in integrity
            )
        for key, original_value in original.items():
            if not isinstance(original_value, dict) or "sop_states" not in original_value:
                continue
            rewritten_value = parsed.get(key)
            if not isinstance(rewritten_value, dict) or _sop_language_rewrite_integrity_issues(
                rewritten_value,
                original_value,
                primary_language=primary_language,
            ):
                return False
    if (
        uses_pipeline_llm_language_rewrite(primary_language)
        and isinstance(original, (dict, list))
        and parsed == original
    ):
        return False
    return True


async def _rewrite_payload_language_with_llm(
    payload: Any,
    *,
    primary_language: str,
    agent: Any = None,
    require_target_language: bool = True,
) -> Any:
    """Use LLM to translate generated config values while preserving JSON structure; deterministic fallback."""
    if not uses_pipeline_llm_language_rewrite(primary_language):
        return payload
    if agent is not None:
        prompt = (
            "Translate this generated Parlant final_sop JSON payload into the target language.\n"
            f"Target language: {primary_language}\n"
            "Strict rules:\n"
            "- Preserve JSON structure exactly.\n"
            "- Preserve all JSON keys, IDs, file paths, source_sop_id, source_node_id, variable id/name/title, and true/false/numeric tokens.\n"
            "- Preserve every runtime variable reference in double braces exactly, for example {{customer_intent_stage}}.\n"
            "- Translate only natural-language values such as sop_title, sop_description, state_name, titles, descriptions, conditions, actions, instructions, remarks, glossary names/descriptions, canned response content, and variable description/values.\n"
            "- Translate every sop_states[].state_name into the target language; never leave a source-language state name unchanged unless it is a proper noun or runtime identifier.\n"
            "- For variables: keep id/name/title unchanged; translate description and each values[] label into the target language.\n"
            "- Write each instruction as an explicit executable action using a verb such as Ask, Inform, Check, Confirm, Transfer, or Send.\n"
            "- Write each condition and exit_condition as an observable customer action or system result, not as a keyword list.\n"
            "- Preserve the number of trigger_conditions and trigger_examples exactly; keep every trigger example as a complete, natural customer utterance.\n"
            "- Never leave condition, instruction, or exit_condition empty. If unsure, keep the original text.\n"
            "- Return JSON only. No markdown.\n\n"
            f"JSON:\n{json.dumps(payload, ensure_ascii=False, indent=2)}"
        )
        try:
            response = await agent.call_llm(prompt, context={"task": "final_sop_language_rewrite", "primary_language": primary_language})
            parsed = repair_json(str(response or "").strip(), return_objects=True)
            candidate = _restore_language_rewrite_conditions(parsed, payload)
            candidate = _restore_language_rewrite_identifiers(candidate, payload)
            if isinstance(candidate, type(payload)) and _llm_language_rewrite_is_acceptable(
                candidate,
                primary_language=primary_language,
                original=payload,
                require_target_language=require_target_language,
            ):
                return candidate
        except Exception as e:
            logger.warning("LLM language rewrite failed, using deterministic fallback: {}: {}", type(e).__name__, e)
    return normalize_payload_language(payload, primary_language=primary_language)


def _restore_language_rewrite_conditions(parsed: Any, original: Any) -> Any:
    """Recover blanked transition conditions after an LLM language rewrite."""
    if isinstance(original, dict) and isinstance(parsed, dict) and "sop_states" in original:
        return restore_emptied_transition_conditions(parsed, original)
    if not isinstance(original, dict) or not isinstance(parsed, dict):
        return parsed
    out = dict(parsed)
    for key, orig_val in original.items():
        new_val = out.get(key)
        if not isinstance(orig_val, dict) or not isinstance(new_val, dict):
            continue
        if str(key).endswith("sop.json") or "sop_states" in orig_val:
            out[key] = restore_emptied_transition_conditions(new_val, orig_val)
    return out


def _finalize_translated_sop_json(
    normalized: Any,
    original: Any,
    primary_language: str,
) -> Any:
    if not isinstance(normalized, dict):
        return normalized
    if isinstance(original, dict):
        normalized = restore_emptied_transition_conditions(normalized, original)
    if is_english_language(primary_language):
        normalized = sanitize_main_sop_payload_for_primary(normalized, primary_language)
    normalized, _ = sanitize_main_sop_state_fields(
        normalized,
        primary_language=primary_language,
    )
    return _dedupe_transition_conditions_in_sop(normalized)


def _chunk_sop_states_for_language_rewrite(
    states: List[Dict[str, Any]], *, max_chars: int = 9000
) -> List[List[Dict[str, Any]]]:
    chunks: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    current_size = 0
    for state in states:
        size = len(json.dumps(state, ensure_ascii=False))
        if current and current_size + size > max_chars:
            chunks.append(current)
            current = []
            current_size = 0
        current.append(state)
        current_size += size
    if current:
        chunks.append(current)
    return chunks


def _state_name_requires_target_rewrite(
    original_name: str,
    rewritten_name: str,
    *,
    primary_language: str,
) -> bool:
    """Detect a missing state-name translation without language-specific dictionaries."""
    original = " ".join(str(original_name or "").split()).strip()
    rewritten = " ".join(str(rewritten_name or "").split()).strip()
    if not rewritten:
        return True
    if rewritten[0].isdigit():
        return True
    if not uses_pipeline_llm_language_rewrite(primary_language):
        return False
    if is_english_language(primary_language):
        return contains_cjk_text(rewritten) or not re.search(r"[A-Za-z]", rewritten)
    return bool(
        contains_cjk_text(original)
        and original.casefold() == rewritten.casefold()
    )


async def _rewrite_missing_sop_state_names(
    original_states: List[Dict[str, Any]],
    rewritten_states: List[Dict[str, Any]],
    *,
    primary_language: str,
    agent: Any,
    max_attempts: int = 2,
) -> List[Dict[str, Any]]:
    """Translate any state names missed by the main Step9 state-chunk rewrite."""
    if agent is None or not uses_pipeline_llm_language_rewrite(primary_language):
        return rewritten_states
    original_by_id = {
        str(state.get("state_id") or "").strip(): state
        for state in original_states
        if isinstance(state, dict) and str(state.get("state_id") or "").strip()
    }
    out = [dict(state) for state in rewritten_states if isinstance(state, dict)]

    for attempt in range(max(1, max_attempts)):
        pending: List[Dict[str, str]] = []
        for state in out:
            state_id = str(state.get("state_id") or "").strip()
            original = original_by_id.get(state_id) or {}
            original_name = str(original.get("state_name") or "").strip()
            rewritten_name = str(state.get("state_name") or "").strip()
            if _state_name_requires_target_rewrite(
                original_name,
                rewritten_name,
                primary_language=primary_language,
            ):
                pending.append(
                    {"state_id": state_id, "state_name": original_name}
                )
        if not pending:
            return out
        prompt = (
            "Translate every state_name below into the requested target language.\n"
            f"Target language: {primary_language}\n"
            "Preserve each state_id exactly. Translate state_name only. "
            "Use a concise, natural workflow-stage name, never begin state_name with a digit, "
            "and do not return the source-language name unchanged.\n"
            "Return JSON only in this exact shape: "
            '{"state_names":[{"state_id":"node_001","state_name":"translated name"}]}\n\n'
            f"JSON:\n{json.dumps({'state_names': pending}, ensure_ascii=False, indent=2)}"
        )
        try:
            response = await agent.call_llm(
                prompt,
                context={
                    "task": "final_sop_state_name_language_rewrite",
                    "primary_language": primary_language,
                    "attempt": attempt + 1,
                },
            )
            parsed = repair_json(str(response or "").strip(), return_objects=True)
            rows = parsed.get("state_names") if isinstance(parsed, dict) else None
            translated_by_id = {
                str(row.get("state_id") or "").strip(): str(
                    row.get("state_name") or ""
                ).strip()
                for row in (rows or [])
                if isinstance(row, dict)
            }
            pending_ids = {item["state_id"] for item in pending}
            repaired_count = 0
            for state in out:
                state_id = str(state.get("state_id") or "").strip()
                if state_id not in pending_ids:
                    continue
                candidate = translated_by_id.get(state_id, "")
                candidate = normalize_non_numeric_leading_display_name(candidate)
                original_name = str(
                    (original_by_id.get(state_id) or {}).get("state_name") or ""
                ).strip()
                if not _state_name_requires_target_rewrite(
                    original_name,
                    candidate,
                    primary_language=primary_language,
                ):
                    state["state_name"] = candidate
                    repaired_count += 1
            if repaired_count:
                logger.info(
                    "Step9 state_name translation repaired target={} count={} attempt={}",
                    primary_language,
                    repaired_count,
                    attempt + 1,
                )
        except Exception as exc:
            logger.warning(
                "Step9 state_name translation attempt {} failed: {}: {}",
                attempt + 1,
                type(exc).__name__,
                exc,
            )

    for state in out:
        state["state_name"] = normalize_non_numeric_leading_display_name(
            str(state.get("state_name") or "")
        )

    remaining = [
        str(state.get("state_id") or "").strip()
        for state in out
        if _state_name_requires_target_rewrite(
            str(
                (original_by_id.get(str(state.get("state_id") or "").strip()) or {}).get(
                    "state_name"
                )
                or ""
            ),
            str(state.get("state_name") or ""),
            primary_language=primary_language,
        )
    ]
    if remaining:
        logger.warning(
            "Step9 state_name translation remained incomplete target={} states={}",
            primary_language,
            remaining,
        )
    return out


def _journey_activation_language_fields_need_rewrite(
    payload: Dict[str, Any], *, primary_language: str
) -> bool:
    values: List[str] = []
    for field in ("sop_title", "sop_description"):
        values.append(str(payload.get(field) or "").strip())
    for condition in payload.get("trigger_conditions") or []:
        if not isinstance(condition, dict):
            continue
        values.append(str(condition.get("trigger") or "").strip())
        values.extend(
            str(example or "").strip()
            for example in (condition.get("trigger_examples") or [])
        )
    parlant_journey = payload.get("parlant_journey")
    if isinstance(parlant_journey, dict):
        values.extend(
            [
                str(parlant_journey.get("title") or "").strip(),
                str(parlant_journey.get("description") or "").strip(),
            ]
        )
        values.extend(
            str(condition or "").strip()
            for condition in (parlant_journey.get("conditions") or [])
        )
    return any(
        value and natural_language_blob_wrong_language(value, primary_language)
        for value in values
    )


def _journey_activation_translation_request(payload: Dict[str, Any]) -> Dict[str, Any]:
    request: Dict[str, Any] = {}
    for field in ("sop_title", "sop_description"):
        if field in payload:
            request[field] = payload.get(field)
    if isinstance(payload.get("trigger_conditions"), list):
        request["trigger_conditions"] = [
            {
                "trigger": condition.get("trigger"),
                "trigger_examples": condition.get("trigger_examples"),
            }
            for condition in payload.get("trigger_conditions") or []
            if isinstance(condition, dict)
        ]
    parlant_journey = payload.get("parlant_journey")
    if isinstance(parlant_journey, dict):
        request["parlant_journey"] = {
            field: parlant_journey.get(field)
            for field in ("title", "description", "conditions")
            if field in parlant_journey
        }
    return request


def _journey_activation_translation_is_complete(
    candidate: Any,
    original: Dict[str, Any],
    *,
    primary_language: str,
) -> bool:
    if not isinstance(candidate, dict):
        return False
    for field in ("sop_title", "sop_description"):
        if field not in original:
            continue
        value = str(candidate.get(field) or "").strip()
        if not value or natural_language_blob_wrong_language(value, primary_language):
            return False

    old_conditions = original.get("trigger_conditions")
    if isinstance(old_conditions, list):
        new_conditions = candidate.get("trigger_conditions")
        if not isinstance(new_conditions, list) or len(new_conditions) != len(old_conditions):
            return False
        for old_condition, new_condition in zip(old_conditions, new_conditions):
            if not isinstance(old_condition, dict) or not isinstance(new_condition, dict):
                return False
            trigger = str(new_condition.get("trigger") or "").strip()
            if not trigger or natural_language_blob_wrong_language(
                trigger, primary_language
            ):
                return False
            old_examples = old_condition.get("trigger_examples")
            new_examples = new_condition.get("trigger_examples")
            if not isinstance(old_examples, list):
                old_examples = []
            if not isinstance(new_examples, list) or len(new_examples) != len(old_examples):
                return False
            for example in new_examples:
                text = str(example or "").strip()
                if not text or natural_language_blob_wrong_language(
                    text, primary_language
                ):
                    return False
                if is_english_language(primary_language) and not _is_complete_customer_example(
                    text, primary_language=primary_language
                ):
                    return False

    old_parlant = original.get("parlant_journey")
    if isinstance(old_parlant, dict):
        new_parlant = candidate.get("parlant_journey")
        if not isinstance(new_parlant, dict):
            return False
        for field in ("title", "description"):
            if field not in old_parlant:
                continue
            value = str(new_parlant.get(field) or "").strip()
            if not value or natural_language_blob_wrong_language(
                value, primary_language
            ):
                return False
        old_routes = old_parlant.get("conditions")
        if isinstance(old_routes, list):
            new_routes = new_parlant.get("conditions")
            if not isinstance(new_routes, list) or len(new_routes) != len(old_routes):
                return False
            if any(
                not str(route or "").strip()
                or natural_language_blob_wrong_language(route, primary_language)
                for route in new_routes
            ):
                return False
    return True


async def _rewrite_incomplete_journey_activation_language_fields(
    original: Dict[str, Any],
    rewritten: Dict[str, Any],
    *,
    primary_language: str,
    agent: Any,
    max_attempts: int = 2,
) -> Dict[str, Any]:
    """Translate Journey activation text independently from internal SOP metadata."""
    out = dict(rewritten or {})
    if agent is None or not uses_pipeline_llm_language_rewrite(primary_language):
        return out
    request = _journey_activation_translation_request(original)
    if not request:
        return out
    if (
        not _journey_activation_language_fields_need_rewrite(
            out, primary_language=primary_language
        )
        and _journey_activation_translation_is_complete(
            out,
            request,
            primary_language=primary_language,
        )
    ):
        return out

    for attempt in range(max_attempts):
        prompt = (
            "Translate all Journey activation fields below into the target language.\n"
            f"Target language: {primary_language}\n"
            "Translate sop_title, sop_description, every trigger, every trigger_examples item, "
            "and parlant_journey title, description, and conditions completely.\n"
            "Keep every trigger condition and trigger example; preserve their order and counts. "
            "Each trigger example must remain a complete, natural customer utterance.\n"
            "Preserve product names, numbers, and double-brace runtime variable references exactly. "
            "Do not summarize or return source-language text.\n"
            "Return JSON only with exactly the same structure.\n\n"
            f"JSON:\n{json.dumps(request, ensure_ascii=False, indent=2)}"
        )
        try:
            response = await agent.call_llm(
                prompt,
                context={
                    "task": "final_journey_activation_language_rewrite",
                    "primary_language": primary_language,
                    "attempt": attempt + 1,
                },
            )
            candidate = repair_json(str(response or "").strip(), return_objects=True)
            candidate = _restore_language_rewrite_identifiers(candidate, request)
            if not _journey_activation_translation_is_complete(
                candidate,
                request,
                primary_language=primary_language,
            ):
                continue
            for field in ("sop_title", "sop_description", "trigger_conditions"):
                if field in candidate:
                    out[field] = candidate[field]
            if isinstance(candidate.get("parlant_journey"), dict):
                existing = dict(out.get("parlant_journey") or {})
                existing.update(candidate["parlant_journey"])
                out["parlant_journey"] = existing
            logger.info(
                "Step9 Journey activation translation repaired target={} attempt={}",
                primary_language,
                attempt + 1,
            )
            return out
        except Exception as exc:
            logger.warning(
                "Step9 Journey activation translation attempt {} failed: {}: {}",
                attempt + 1,
                type(exc).__name__,
                exc,
            )
    logger.warning(
        "Step9 Journey activation translation remained incomplete target={}",
        primary_language,
    )
    return out


async def _rewrite_sop_language_in_chunks(
    payload: Dict[str, Any], *, primary_language: str, agent: Any
) -> Dict[str, Any]:
    """Translate a large Journey without truncating JSON inside a state."""
    original = dict(payload or {})
    original_states = [
        state
        for state in (original.get("sop_states") or [])
        if isinstance(state, dict)
    ]
    top_level = {key: value for key, value in original.items() if key != "sop_states"}
    rewritten_top = await _rewrite_payload_language_with_llm(
        top_level,
        primary_language=primary_language,
        agent=agent,
    )
    out = dict(rewritten_top) if isinstance(rewritten_top, dict) else top_level
    out = await _rewrite_incomplete_journey_activation_language_fields(
        top_level,
        out,
        primary_language=primary_language,
        agent=agent,
    )
    rewritten_states: List[Dict[str, Any]] = []
    for state_chunk in _chunk_sop_states_for_language_rewrite(original_states):
        wrapper = {"sop_states": state_chunk}
        rewritten_chunk = await _rewrite_payload_language_with_llm(
            wrapper,
            primary_language=primary_language,
            agent=agent,
            require_target_language=False,
        )
        candidate_states = (
            rewritten_chunk.get("sop_states")
            if isinstance(rewritten_chunk, dict)
            else None
        )
        original_ids = [str(state.get("state_id") or "") for state in state_chunk]
        candidate_ids = [
            str(state.get("state_id") or "")
            for state in (candidate_states or [])
            if isinstance(state, dict)
        ]
        if candidate_ids == original_ids:
            rewritten_states.extend(
                state for state in candidate_states if isinstance(state, dict)
            )
        else:
            rewritten_states.extend(state_chunk)
    out["sop_states"] = await _rewrite_missing_sop_state_names(
        original_states,
        rewritten_states,
        primary_language=primary_language,
        agent=agent,
    )
    return out


def _restore_language_rewrite_identifiers(parsed: Any, original: Any) -> Any:
    """Restore immutable runtime identifiers after a natural-language rewrite."""
    if isinstance(parsed, str) and isinstance(original, str):
        original_refs = re.findall(r"\{\{\s*[a-z][a-z0-9_]*\s*\}\}", original)
        if not original_refs:
            return parsed
        rewritten_refs = re.findall(r"\{\{\s*[^{}]+?\s*\}\}", parsed)
        if rewritten_refs == original_refs:
            return parsed
        restored = parsed
        if len(rewritten_refs) == len(original_refs):
            for rewritten_ref, original_ref in zip(rewritten_refs, original_refs):
                restored = restored.replace(rewritten_ref, original_ref, 1)
            return restored
        restored = re.sub(r"\s*\{\{\s*[^{}]+?\s*\}\}", "", restored).rstrip()
        return (restored + " " + " ".join(original_refs)).strip()
    if isinstance(parsed, list) and isinstance(original, list):
        if len(parsed) != len(original):
            return parsed
        return [
            _restore_language_rewrite_identifiers(new_item, old_item)
            for new_item, old_item in zip(parsed, original)
        ]
    if not isinstance(parsed, dict) or not isinstance(original, dict):
        return parsed
    out = dict(parsed)
    variable_record = (
        "description" in original
        and "values" in original
        and any(key in original for key in ("id", "name", "title"))
    )
    immutable_keys = {
        key
        for key in original
        if key == "id"
        or key.endswith("_id")
        or key in {"source_sop_id", "source_node_id", "file_path"}
        or (variable_record and key in {"name", "title"})
    }
    for key, old_value in original.items():
        if key in immutable_keys:
            out[key] = old_value
        elif key in out:
            out[key] = _restore_language_rewrite_identifiers(out[key], old_value)
    return out


def _chunk_language_payloads(items: List[Tuple[Path, Any]], *, max_chars: int = 18000) -> List[List[Tuple[Path, Any]]]:
    chunks: List[List[Tuple[Path, Any]]] = []
    current: List[Tuple[Path, Any]] = []
    current_size = 0
    for path, payload in items:
        size = len(json.dumps(payload, ensure_ascii=False))
        if path.name == "sop.json" and size > max_chars // 2:
            if current:
                chunks.append(current)
                current = []
                current_size = 0
            chunks.append([(path, payload)])
            continue
        if current and current_size + size > max_chars:
            chunks.append(current)
            current = []
            current_size = 0
        current.append((path, payload))
        current_size += size
    if current:
        chunks.append(current)
    return chunks


_LLM_LANGUAGE_REWRITE_SUFFIXES = (
    "agent_metadata.json",
    "agent_semantic.json",
    "agent_user_profiles.json",
    "glossary_master.json",
    "agent_guidelines.json",
    "agent_observations.json",
    "agent_canned_responses.json",
    "sop.json",
    "sop_guidelines.json",
    "sop_observations.json",
    "sop_canned_responses.json",
    "tool_meta.json",
)

_GUIDELINE_LANGUAGE_FIELDS = ("condition", "action", "description")
_GUIDELINE_LIST_KEYS = ("agent_guidelines", "sop_scoped_guidelines")


def _guideline_language_fields_need_rewrite(
    item: Dict[str, Any], *, primary_language: str
) -> bool:
    for field in _GUIDELINE_LANGUAGE_FIELDS:
        value = str(item.get(field) or "").strip()
        if not value or natural_language_blob_wrong_language(value, primary_language):
            return True
    return False


async def _rewrite_incomplete_guideline_language_fields(
    original: Any,
    rewritten: Any,
    *,
    primary_language: str,
    agent: Any,
    max_attempts: int = 2,
) -> Any:
    """Translate runtime guideline text without judging unrelated metadata fields."""
    if not isinstance(original, dict) or not isinstance(rewritten, dict) or agent is None:
        return rewritten
    if not uses_pipeline_llm_language_rewrite(primary_language):
        return rewritten

    out = json.loads(json.dumps(rewritten, ensure_ascii=False))
    original_lists = {
        key: [row for row in (original.get(key) or []) if isinstance(row, dict)]
        for key in _GUIDELINE_LIST_KEYS
    }
    if not any(original_lists.values()):
        return out

    for attempt in range(max_attempts):
        pending: Dict[str, List[Dict[str, Any]]] = {}
        for list_key, source_rows in original_lists.items():
            target_rows = out.get(list_key)
            if not isinstance(target_rows, list):
                target_rows = json.loads(json.dumps(source_rows, ensure_ascii=False))
                out[list_key] = target_rows
            rows: List[Dict[str, Any]] = []
            for index, source_row in enumerate(source_rows):
                if index >= len(target_rows) or not isinstance(target_rows[index], dict):
                    continue
                target_row = target_rows[index]
                if not _guideline_language_fields_need_rewrite(
                    target_row, primary_language=primary_language
                ):
                    continue
                rows.append(
                    {
                        "index": index,
                        "guideline_id": str(source_row.get("guideline_id") or ""),
                        **{
                            field: str(source_row.get(field) or "")
                            for field in _GUIDELINE_LANGUAGE_FIELDS
                        },
                    }
                )
            if rows:
                pending[list_key] = rows
        if not pending:
            return out

        prompt = (
            "Translate the guideline runtime text below into the target language.\n"
            f"Target language: {primary_language}\n"
            "Translate condition, action, and description completely and naturally. "
            "Do not summarize, omit business meaning, or return source-language text.\n"
            "Preserve every list key, index, guideline_id, number, product name, and "
            "double-brace runtime variable reference exactly.\n"
            "Return JSON only with exactly the same structure and row count.\n\n"
            f"JSON:\n{json.dumps(pending, ensure_ascii=False, indent=2)}"
        )
        try:
            response = await agent.call_llm(
                prompt,
                context={
                    "task": "final_guideline_language_rewrite",
                    "primary_language": primary_language,
                    "attempt": attempt + 1,
                },
            )
            parsed = repair_json(str(response or "").strip(), return_objects=True)
            if not isinstance(parsed, dict):
                continue
            repaired = 0
            for list_key, requested_rows in pending.items():
                response_rows = parsed.get(list_key)
                if not isinstance(response_rows, list):
                    continue
                requested_by_index = {
                    int(row["index"]): row for row in requested_rows
                }
                target_rows = out.get(list_key) or []
                for candidate in response_rows:
                    if not isinstance(candidate, dict):
                        continue
                    try:
                        index = int(candidate.get("index"))
                    except (TypeError, ValueError):
                        continue
                    requested = requested_by_index.get(index)
                    if requested is None or index >= len(target_rows):
                        continue
                    if str(candidate.get("guideline_id") or "") != str(
                        requested.get("guideline_id") or ""
                    ):
                        continue
                    translated_fields: Dict[str, str] = {}
                    valid = True
                    for field in _GUIDELINE_LANGUAGE_FIELDS:
                        value = str(candidate.get(field) or "").strip()
                        value = _restore_language_rewrite_identifiers(
                            value, requested.get(field) or ""
                        )
                        if not value or natural_language_blob_wrong_language(
                            value, primary_language
                        ):
                            valid = False
                            break
                        translated_fields[field] = value
                    if not valid:
                        continue
                    target_rows[index].update(translated_fields)
                    repaired += 1
            if repaired:
                logger.info(
                    "Step9 guideline field translation repaired target={} count={} attempt={}",
                    primary_language,
                    repaired,
                    attempt + 1,
                )
        except Exception as exc:
            logger.warning(
                "Step9 guideline field translation attempt {} failed: {}: {}",
                attempt + 1,
                type(exc).__name__,
                exc,
            )

    remaining = [
        f"{list_key}[{index}]"
        for list_key in _GUIDELINE_LIST_KEYS
        for index, row in enumerate(out.get(list_key) or [])
        if isinstance(row, dict)
        and _guideline_language_fields_need_rewrite(
            row, primary_language=primary_language
        )
    ]
    if remaining:
        logger.warning(
            "Step9 guideline field translation remained incomplete target={} rows={}",
            primary_language,
            remaining,
        )
    return out


def _should_use_llm_language_rewrite(rel_path: str, payload: Any) -> bool:
    """Select customer-facing JSON for the Step9 translation stage."""
    if rel_path.endswith("sop.json"):
        return True
    if any(rel_path.endswith(suffix) for suffix in _LLM_LANGUAGE_REWRITE_SUFFIXES):
        return len(json.dumps(payload, ensure_ascii=False)) <= 12000
    return False


async def _normalize_agent_json_files_language(
    agent_root: Path,
    primary_language: str,
    orchestrator: Any = None,
    *,
    allow_llm_rewrite: bool = True,
) -> None:
    """Translate copied JSON configuration files to the requested final_sop language.

    This helper is invoked by API3 only inside Step9; Step8 does not call it.
    """
    agent = None
    if orchestrator is not None:
        agents = getattr(orchestrator, "agents", {}) or {}
        agent = agents.get("CoordinatorAgent") or agents.get("MainSOPBusinessRewriter") or agents.get("GlobalRulesAgent")
    llm_payloads: List[Tuple[Path, Any]] = []
    fallback_payloads: List[Tuple[Path, Any]] = []
    for path in agent_root.rglob("*.json"):
        if not path.is_file():
            continue
        try:
            data = repair_json(path.read_text(encoding="utf-8"), return_objects=True)
            rel = path.relative_to(agent_root).as_posix()
            if (
                uses_pipeline_llm_language_rewrite(primary_language)
                and _should_use_llm_language_rewrite(rel, data)
            ):
                llm_payloads.append((path, data))
            elif contains_cjk_text(data):
                fallback_payloads.append((path, data))
        except Exception as e:
            logger.warning("Language normalization read skipped for {}: {}: {}", path, type(e).__name__, e)
    for path, payload in fallback_payloads:
        normalized = normalize_payload_language(payload, primary_language=primary_language)
        rel = path.relative_to(agent_root).as_posix()
        if (
            allow_llm_rewrite
            and agent is not None
            and rel.endswith(("agent_guidelines.json", "sop_guidelines.json"))
        ):
            normalized = await _rewrite_incomplete_guideline_language_fields(
                payload,
                normalized,
                primary_language=primary_language,
                agent=agent,
            )
        if rel.endswith("sop.json") and isinstance(normalized, dict):
            normalized = _finalize_translated_sop_json(normalized, payload, primary_language)
        path.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")
    if not llm_payloads:
        return
    if (not allow_llm_rewrite) or not uses_pipeline_llm_language_rewrite(primary_language):
        for path, payload in llm_payloads:
            normalized = normalize_payload_language(payload, primary_language=primary_language)
            rel = path.relative_to(agent_root).as_posix()
            if rel.endswith("sop.json") and isinstance(normalized, dict):
                normalized = _finalize_translated_sop_json(normalized, payload, primary_language)
            path.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")
        return
    sop_payloads = [
        (path, payload)
        for path, payload in llm_payloads
        if path.relative_to(agent_root).as_posix().endswith("sop.json")
        and isinstance(payload, dict)
    ]
    llm_payloads = [
        (path, payload)
        for path, payload in llm_payloads
        if not path.relative_to(agent_root).as_posix().endswith("sop.json")
    ]
    for path, original in sop_payloads:
        normalized = await _rewrite_sop_language_in_chunks(
            original,
            primary_language=primary_language,
            agent=agent,
        )
        normalized = _finalize_translated_sop_json(
            normalized,
            original,
            primary_language,
        )
        path.write_text(
            json.dumps(normalized, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    if not llm_payloads:
        return
    for chunk in _chunk_language_payloads(llm_payloads, max_chars=9000):
        rel_payload = {str(path.relative_to(agent_root).as_posix()): payload for path, payload in chunk}
        rewritten = await _rewrite_payload_language_with_llm(rel_payload, primary_language=primary_language, agent=agent)
        if not isinstance(rewritten, dict):
            rewritten = normalize_payload_language(rel_payload, primary_language=primary_language)
        for path, original in chunk:
            rel = str(path.relative_to(agent_root).as_posix())
            normalized = rewritten.get(rel)
            if not isinstance(normalized, (dict, list)):
                normalized = normalize_payload_language(original, primary_language=primary_language)
            if uses_pipeline_llm_language_rewrite(primary_language) and (
                contains_cjk_text(normalized) or normalized == original
            ):
                single = await _rewrite_payload_language_with_llm(
                    original, primary_language=primary_language, agent=agent
                )
                if isinstance(single, (dict, list)):
                    normalized = single
                normalized = normalize_payload_language(normalized, primary_language=primary_language)
            if (
                isinstance(normalized, dict)
                and rel.endswith(("agent_guidelines.json", "sop_guidelines.json"))
            ):
                normalized = await _rewrite_incomplete_guideline_language_fields(
                    original,
                    normalized,
                    primary_language=primary_language,
                    agent=agent,
                )
            if rel.endswith("sop.json") and isinstance(normalized, dict):
                normalized = _finalize_translated_sop_json(normalized, original, primary_language)
            path.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")


def _resolve_agent_directory_name(context: Dict[str, Any]) -> tuple[str, bool]:
    """
    确定 parlant_agent_config/agents/<name>/ 中的 name。

    Returns:
        (agent_name, from_explicit): from_explicit 表示来自 CLI/context 显式指定。
    """
    raw = context.get("agent_package_name")
    if raw is not None and str(raw).strip():
        name = _normalize_agent_package_slug(str(raw))
        return name, True
    business_key = " ".join(
        [
            str(context.get("industry") or "").strip(),
            str(context.get("use_case") or "").strip(),
            str(context.get("business_desc") or "").strip(),
        ]
    ).strip()
    return _derive_agent_id(business_key), False


def _infer_target_market(
    business_desc: str,
    primary_language: str,
    business_scenario: str = "",
    *,
    agent_name: str = "",
) -> str:
    desc = str(business_desc or "").strip()
    scenario = str(business_scenario or "").strip()
    anchor = (scenario or desc[:80]).strip()
    if primary_language == "en-US":
        safe_anchor = english_safe_business_anchor(
            agent_name.replace("_", " "),
            fallback="insurance outbound telemarketing and product introduction",
        )
        return f"Target users aligned with the described business scenario: {safe_anchor}."
    return f"与当前业务描述匹配的目标客群：{anchor or '当前业务'}"


def _infer_primary_use_case(
    business_desc: str,
    primary_language: str,
    business_scenario: str = "",
    *,
    agent_name: str = "",
) -> str:
    desc = str(business_desc or "").strip()
    scenario = str(business_scenario or "").strip()
    anchor = (scenario or desc[:80]).strip()
    if primary_language == "en-US":
        safe_anchor = english_safe_business_anchor(
            agent_name.replace("_", " "),
            fallback="insurance outbound telemarketing and product introduction",
        )
        return f"Deliver compliant, structured customer interaction for: {safe_anchor}."
    return f"围绕{anchor or '当前业务'}提供结构化、合规化客服流程支持"


def _infer_agent_description(
    business_desc: str,
    primary_language: str,
    *,
    agent_name: str = "",
) -> str:
    if primary_language == "en-US":
        label = english_safe_business_anchor(
            agent_name.replace("_", " "),
            fallback="insurance outbound telemarketing",
        )
        return f"Outbound telemarketing assistant for {label}."
    return str(business_desc or "")[:300]


def _build_runtime_variables(primary_language: str, business_desc: str = "", business_scenario: str = "") -> List[dict]:
    if primary_language == "en-US":
        return [
            {"title": "customer_intent_stage", "description": "Current service stage inferred from user signals."},
            {"title": "issue_type", "description": "Primary customer request or issue category."},
            {"title": "stop_or_handoff_requested", "description": "Whether the customer requested stopping, handoff, or human assistance."},
            {"title": "compliance_risk_level", "description": "Risk level for current interaction."},
            {"title": "next_action", "description": "Agreed next step in the current business process."},
        ]
    return [
        {"title": "customer_intent_stage", "description": "客户当前服务阶段"},
        {"title": "issue_type", "description": "客户主要诉求或问题类型"},
        {"title": "stop_or_handoff_requested", "description": "客户是否明确要求停止、转人工或其他交接处理"},
        {"title": "compliance_risk_level", "description": "当前对话合规风险等级"},
        {"title": "next_action", "description": "当前业务流程中约定的下一步动作"},
    ]


def _normalize_agent_level_variables(items: List[dict]) -> List[dict]:
    out: List[dict] = []
    for item in _ensure_list(items):
        if not isinstance(item, dict):
            continue
        local = dict(item)
        local["title"] = str(local.get("title") or local.get("name") or "").strip()
        if not local["title"]:
            continue
        local["description"] = str(local.get("description") or "").strip()
        out.append(local)
    return out


def _normalize_agent_level_tools(items: List[dict]) -> List[dict]:
    out: List[dict] = []
    for item in _ensure_list(items):
        if not isinstance(item, dict):
            continue
        local = dict(item)
        local["tool_name"] = str(local.get("tool_name") or local.get("name") or "").strip()
        if not local["tool_name"]:
            continue
        local["description"] = str(local.get("description") or local.get("reason") or "").strip()
        local["tool_id"] = str(local.get("tool_id") or f"{local['tool_name']}_tool").strip()
        params = local.get("parameters") if isinstance(local.get("parameters"), dict) else {}
        if params:
            local["inputs_schema"] = dict(params)
        else:
            local.setdefault("inputs_schema", {"type": "object", "properties": {}})
        local.setdefault(
            "outputs_schema",
            {
                "type": "object",
                "properties": {
                    "success": {"type": "boolean"},
                    "message": {"type": "string"},
                    "result_payload": {"type": "object"},
                },
            },
        )
        local["consequential"] = bool(local.get("consequential", False))
        local["availability_observation"] = str(local.get("availability_observation") or "").strip()
        local["used_by"] = [str(x).strip() for x in _ensure_list(local.get("used_by")) if str(x).strip()]
        out.append(local)
    return out


def _extract_journey_level_context_elements(context_element_doc: Dict[str, Any]) -> List[dict]:
    tools: List[dict] = []
    for item in _ensure_list(context_element_doc.get("journey_level")):
        if not isinstance(item, dict):
            continue
        node_id = str(item.get("node_id") or "").strip()
        for tool in _ensure_list(item.get("needed_tools")):
            if not isinstance(tool, dict):
                continue
            local = dict(tool)
            if node_id:
                local["source_node_id"] = node_id
                local["used_by"] = _append_unique_str(local.get("used_by"), f"sop:auto_main/{node_id}")
            local["description"] = str(local.get("description") or local.get("reason") or "").strip()
            tools.append(local)
    return tools


def _normalize_agent_level_retrievers(items: List[dict], *, primary_language: str) -> List[dict]:
    return normalize_retriever_list(
        [dict(x) for x in _ensure_list(items) if isinstance(x, dict)],
        primary_language,
    )


def _extract_journey_level_retrievers(context_element_doc: Dict[str, Any]) -> List[dict]:
    retrievers: List[dict] = []
    for item in _ensure_list(context_element_doc.get("journey_level")):
        if not isinstance(item, dict):
            continue
        node_id = str(item.get("node_id") or "").strip()
        for retr in _ensure_list(item.get("needed_retrievers")):
            if not isinstance(retr, dict):
                continue
            local = dict(retr)
            if node_id:
                local["source_node_id"] = node_id
            local["scope"] = str(local.get("scope") or "node")
            retrievers.append(local)
    return retrievers


def _extract_journey_level_variables(context_element_doc: Dict[str, Any]) -> List[dict]:
    variables: List[dict] = []
    for item in _ensure_list(context_element_doc.get("journey_level")):
        if not isinstance(item, dict):
            continue
        node_id = str(item.get("node_id") or "").strip()
        for var in _ensure_list(item.get("needed_variables")):
            if not isinstance(var, dict):
                continue
            local = dict(var)
            title = str(local.get("title") or local.get("name") or "").strip()
            if not title:
                continue
            local["title"] = title
            local["description"] = str(local.get("description") or "").strip()
            if node_id:
                local["source_node_id"] = node_id
            variables.append(local)
    return variables


def _semantic_item_key(item: dict, id_keys: Tuple[str, ...], title_key: str) -> str:
    for key in id_keys:
        value = str(item.get(key) or "").strip()
        if value:
            return value
    value = str(item.get(title_key) or "").strip()
    if value:
        return value
    return json.dumps(item, ensure_ascii=False, sort_keys=True)


def _merge_semantic_items(
    base_items: List[dict],
    extra_items: List[dict],
    *,
    id_keys: Tuple[str, ...],
    title_key: str,
) -> List[dict]:
    merged: List[dict] = []
    seen: set[str] = set()
    for raw in list(base_items or []) + list(extra_items or []):
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        if title_key not in item:
            for key in id_keys:
                if item.get(key):
                    item[title_key] = item.get(key)
                    break
        key = _semantic_item_key(item, id_keys, title_key)
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)
    return merged


def _blueprint_by_node(blueprint_doc: Dict[str, Any] | None) -> Dict[str, Dict[str, Any]]:
    if not isinstance(blueprint_doc, dict):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for item in _ensure_list(blueprint_doc.get("nodes")):
        if isinstance(item, dict) and str(item.get("node_id") or "").strip():
            out[str(item["node_id"]).strip()] = item
    return out


def _apply_blueprint_main_sop_controls(
    *,
    main_sop: Dict[str, Any],
    blueprint_doc: Dict[str, Any] | None,
    branch_journey_map: Dict[str, List[str]],
    edge_journey_map: Dict[str, List[str]],
) -> Dict[str, Any]:
    """执行 Step3 蓝图中的主 SOP 控制项：required transitions 与 child 挂载许可。"""
    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    by_node = _blueprint_by_node(blueprint_doc)
    states = [s for s in _ensure_list(out.get("sop_states")) if isinstance(s, dict)]
    for st in states:
        sid = str(st.get("state_id") or "").strip()
        bp = by_node.get(sid, {})
        if not bp:
            continue
        transitions = [t for t in _ensure_list(st.get("transitions")) if isinstance(t, dict)]
        targets = {str(t.get("target_state_id") or "") for t in transitions}
        for req in _ensure_list(bp.get("required_transitions")):
            if not isinstance(req, dict):
                continue
            target = str(req.get("target_state_id") or "").strip()
            condition = str(req.get("condition") or "").strip()
            if target and condition and target not in targets:
                transitions.append({"target_state_id": target, "condition": condition})
                targets.add(target)
        st["transitions"] = transitions

        if bp.get("allow_child_journey_on_node") is False:
            st["child_journeys"] = []
        elif bp.get("allow_child_journey_on_node") is True:
            existing = {
                (str(j.get("journey_type") or ""), str(j.get("journey_name") or ""))
                for j in _ensure_list(st.get("child_journeys"))
                if isinstance(j, dict)
            }
            child_journeys = [j for j in _ensure_list(st.get("child_journeys")) if isinstance(j, dict)]
            for name in _ensure_list(branch_journey_map.get(sid)):
                key = ("branch", str(name))
                if key not in existing:
                    child_journeys.append({"journey_type": "branch", "journey_name": str(name), "trigger": f"在[{st.get('state_name') or sid}]节点触发分支场景"})
                    existing.add(key)
            for name in _ensure_list(edge_journey_map.get(sid)):
                key = ("edge", str(name))
                if key not in existing:
                    child_journeys.append({"journey_type": "edge", "journey_name": str(name), "trigger": f"在[{st.get('state_name') or sid}]节点触发边缘场景"})
                    existing.add(key)
            st["child_journeys"] = child_journeys
    return out


def _make_tool_impl_placeholder(tool_name: str) -> str:
    return f"""#!/usr/bin/env python3
# -*- coding: utf-8 -*-
\"\"\"
Auto-generated placeholder tool implementation.
\"\"\"

from __future__ import annotations

from typing import Any, Dict


async def run_tool(input_payload: Dict[str, Any]) -> Dict[str, Any]:
    return {{
        "implemented": False,
        "tool_name": "{tool_name}",
        "reason": "placeholder implementation generated by step7 config assembly",
        "input": input_payload,
    }}
"""


def _extract_tool_name(tool_meta: dict, fallback: str) -> str:
    tools = tool_meta.get("tools", [])
    if isinstance(tools, list) and tools and isinstance(tools[0], dict):
        return str(tools[0].get("tool_name") or fallback)
    return fallback


_TOOL_BINDING_RULES: Tuple[Dict[str, Any], ...] = ()

_DEFAULT_TOOL_INPUT_SCHEMAS: Dict[str, Dict[str, Any]] = {}

def _append_unique_str(values: Any, *items: str) -> List[str]:
    merged: List[str] = []
    seen: set[str] = set()
    for raw in [*_ensure_list(values), *items]:
        value = str(raw or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        merged.append(value)
    return merged


def _text_has_any(text: str, keywords: Tuple[str, ...]) -> bool:
    if not text or not keywords:
        return False
    low = text.lower()
    return any(str(keyword).lower() in low for keyword in keywords if str(keyword).strip())


def _state_binding_text(state: dict) -> str:
    parts = [
        state.get("state_id"),
        state.get("state_name"),
        state.get("instruction"),
        state.get("exit_condition"),
    ]
    return "\n".join(str(x or "") for x in parts)


def _guideline_binding_text(guideline: dict) -> str:
    parts = [
        guideline.get("guideline_id"),
        guideline.get("condition"),
        guideline.get("action"),
        guideline.get("relation_reason"),
    ]
    return "\n".join(str(x or "") for x in parts)


def _tool_identifier_set(tool: dict, fallback: str) -> set[str]:
    values = {fallback}
    for key in ("id", "name", "tool_name", "tool_id"):
        value = str(tool.get(key) or "").strip()
        if value:
            values.add(value)
    return values


def _tool_primary_name(tool: dict, fallback: str) -> str:
    return str(tool.get("tool_name") or tool.get("name") or fallback).strip() or fallback


def _tool_primary_id(tool: dict, fallback: str) -> str:
    name = _tool_primary_name(tool, fallback)
    return str(tool.get("tool_id") or tool.get("id") or f"{name}_tool").strip()


def _schema_has_properties(schema: Any) -> bool:
    return isinstance(schema, dict) and bool(schema.get("properties"))


def _apply_default_tool_schema(tool: dict, fallback: str) -> bool:
    tool_name = _tool_primary_name(tool, fallback)
    schema = _DEFAULT_TOOL_INPUT_SCHEMAS.get(tool_name) or _DEFAULT_TOOL_INPUT_SCHEMAS.get(fallback)
    if not schema or _schema_has_properties(tool.get("inputs_schema")):
        return False
    tool["inputs_schema"] = json.loads(json.dumps(schema, ensure_ascii=False))
    return True


def _sanitize_observation_record(observation: dict) -> bool:
    if not isinstance(observation, dict):
        return False
    changed = False
    remark = str(observation.get("remark") or "").strip()
    if "对应动作：" in remark:
        remark = remark.split("对应动作：", 1)[0].rstrip("，。；; ")
        changed = True
    if "从guideline" in remark and "的dependencies提取" in remark:
        remark = "上下文触发信号，用于过滤并激活相关 guideline"
        changed = True
    if changed:
        observation["remark"] = remark
    extraction_note = str(observation.get("extraction_note") or "").strip()
    if "guideline" in extraction_note or "dependencies" in extraction_note:
        observation["extraction_note"] = "normalized_context_signal"
        changed = True
    return changed


def _append_tool_availability_observations(
    agent_root: Path,
    observations_payload: Dict[str, Any],
    guidelines_payload: Dict[str, Any],
) -> Dict[str, Any]:
    """为 tool availability_observation 补齐可检测的 observation 实体（Parlant 工具门控）。"""
    op = dict(observations_payload or {})
    gp = dict(guidelines_payload or {})
    observations = [dict(x) for x in _ensure_list(op.get("agent_observations")) if isinstance(x, dict)]
    obs_ids = {str(x.get("observation_id") or "").strip() for x in observations if str(x.get("observation_id") or "").strip()}
    guideline_ids = {
        str(g.get("guideline_id") or "").strip()
        for g in _ensure_list(gp.get("agent_guidelines"))
        if isinstance(g, dict) and str(g.get("guideline_id") or "").strip()
    }
    tools_root = agent_root / "03_tools"
    if not tools_root.exists():
        op["agent_observations"] = observations
        return op
    for tool_meta_file in tools_root.rglob("tool_meta.json"):
        tool_data, err = _load_json_file(tool_meta_file)
        if err or not isinstance(tool_data, dict):
            continue
        for tool in _ensure_list(tool_data.get("tools")):
            if not isinstance(tool, dict):
                continue
            avail = str(tool.get("availability_observation") or "").strip()
            if not avail:
                continue
            tool_key = str(tool.get("tool_id") or tool.get("tool_name") or tool_meta_file.parent.name).strip()
            slug = re.sub(r"[^a-z0-9]+", "_", tool_key.lower()).strip("_") or "tool"
            obs_id = f"obs_tool_{slug}_avail"
            if obs_id in obs_ids:
                continue
            bind_gl = [
                str(x).strip()
                for x in _ensure_list(tool.get("guideline_ids"))
                if str(x).strip() in guideline_ids
            ]
            observations.append(
                {
                    "observation_id": obs_id,
                    "condition": avail,
                    "remark": "工具可用性观测：满足条件时 agent 才考虑调用该 tool",
                    "bind_guideline_ids": bind_gl,
                    "extraction_note": "tool_availability_observation",
                }
            )
            obs_ids.add(obs_id)
    op["agent_observations"] = observations
    return op


async def _refine_agent_context_signals_via_llm(
    agent_root: Path,
    *,
    orchestrator: Any,
    context: Dict[str, Any],
) -> List[str]:
    """Step7：用 LLM+prompt+DR 精炼 observation/guideline 门控分层（无行业硬编码）。"""
    issues: List[str] = []
    if not is_question_confirm_quality_path(context):
        return issues
    guidelines_payload, guidelines_path = _load_guideline_payload(agent_root)
    observations_path = agent_root / "01_agent_rules" / "agent_observations.json"
    if not isinstance(guidelines_payload, dict) or not guidelines_path or not observations_path.exists():
        return issues
    obs_data, _ = _load_json_file(observations_path)
    if not isinstance(obs_data, dict):
        return issues
    gl = [dict(x) for x in _ensure_list(guidelines_payload.get("agent_guidelines")) if isinstance(x, dict)]
    obs = [dict(x) for x in _ensure_list(obs_data.get("agent_observations")) if isinstance(x, dict)]
    if not gl and not obs:
        return issues
    catalog: Dict[str, Any] = {
        "scene_analysis": str(obs_data.get("scene_analysis") or "").strip(),
        "agent_observations": obs,
    }
    dr_text = str(context.get("step3_dr_text") or context.get("step2_dr_text") or "")
    llm_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get("CoordinatorAgent")
    gl, obs, notes = await refine_context_signal_package_via_llm(
        llm_agent=llm_agent,
        context=context,
        guidelines=gl,
        observations=obs,
        context_signal_catalog=catalog,
        deep_research_text=dr_text,
    )
    if notes:
        issues.extend(notes[:5])
    guidelines_payload["agent_guidelines"] = gl
    obs_data["agent_observations"] = obs
    guidelines_path.write_text(json.dumps(guidelines_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    observations_path.write_text(json.dumps(obs_data, ensure_ascii=False, indent=2), encoding="utf-8")
    return issues


def _reconcile_agent_observations_closed_loop(agent_root: Path) -> bool:
    """observations 为空或过少时，从 guidelines 闭环补齐并挂载 tool 观测。"""
    observations_path = agent_root / "01_agent_rules" / "agent_observations.json"
    guidelines_payload, guidelines_path = _load_guideline_payload(agent_root)
    if not isinstance(guidelines_payload, dict) or not guidelines_path:
        return False
    canned_path = agent_root / "01_agent_rules" / "agent_canned_responses.json"
    canned_payload: Dict[str, Any] = {"agent_canned_responses": []}
    if canned_path.exists():
        canned_data, _ = _load_json_file(canned_path)
        if isinstance(canned_data, dict):
            canned_payload = canned_data
    observations_payload: Dict[str, Any] = {
        "agent_id": str(guidelines_payload.get("agent_id") or "agent_001"),
        "remark": "Agent-level context observations for guideline/tool filtering",
        "agent_observations": [],
    }
    if observations_path.exists():
        obs_data, _ = _load_json_file(observations_path)
        if isinstance(obs_data, dict):
            observations_payload = obs_data
    existing_count = len(_ensure_list(observations_payload.get("agent_observations")))
    if existing_count >= 2:
        return False
    gp, op, cp = _ensure_global_rule_closed_loop(
        guidelines_payload=guidelines_payload,
        observations_payload=observations_payload,
        canned_payload=canned_payload,
        business_desc="",
        observations_enabled=True,
        quality_path=True,
    )
    op = _append_tool_availability_observations(agent_root, op, gp)
    observations_path.parent.mkdir(parents=True, exist_ok=True)
    op.setdefault("extraction_source", "normalized_context_signals")
    observations_path.write_text(json.dumps(op, ensure_ascii=False, indent=2), encoding="utf-8")
    guidelines_path.write_text(json.dumps(gp, ensure_ascii=False, indent=2), encoding="utf-8")
    if canned_path.exists() and _ensure_list(cp.get("agent_canned_responses")):
        canned_path.write_text(json.dumps(cp, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(_ensure_list(op.get("agent_observations"))) > existing_count


def _normalize_agent_observations_for_context_filtering(
    agent_root: Path,
    *,
    context: Dict[str, Any] | None = None,
) -> List[str]:
    """仅做字段清洗；门控分层由 Step3/Step7 LLM 精炼负责。"""
    skip_reconcile = False
    if context and is_question_confirm_quality_path(context):
        obs_path = agent_root / "01_agent_rules" / "agent_observations.json"
        if obs_path.exists():
            obs_data, _ = _load_json_file(obs_path)
            if isinstance(obs_data, dict):
                src = str(obs_data.get("extraction_source") or "")
                llm_notes = {
                    str(o.get("extraction_note") or "")
                    for o in _ensure_list(obs_data.get("agent_observations"))
                    if isinstance(o, dict)
                }
                if src in {"context_signal_catalog", "normalized_context_signals"} or "llm_context_signal_catalog" in llm_notes:
                    skip_reconcile = True
    if not skip_reconcile:
        _reconcile_agent_observations_closed_loop(agent_root)
    path = agent_root / "01_agent_rules" / "agent_observations.json"
    if not path.exists():
        return []
    data, err = _load_json_file(path)
    if err or not isinstance(data, dict):
        return [f"observation normalization load failed: {path}: {err}"]
    observations = [x for x in _ensure_list(data.get("agent_observations")) if isinstance(x, dict)]
    changed = False
    if "guidelines" in str(data.get("remark") or "").lower() or "提取" in str(data.get("remark") or ""):
        data["remark"] = "Agent-level context observations for guideline/tool filtering"
        changed = True
    if data.get("extraction_source") == "step3_global_guidelines":
        data["extraction_source"] = "normalized_context_signals"
        changed = True
    for observation in observations:
        changed = _sanitize_observation_record(observation) or changed
    if changed:
        data["agent_observations"] = observations
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return []


def _select_tool_binding_rules(tool: dict, fallback: str) -> List[Dict[str, Any]]:
    identifiers = "\n".join(sorted(_tool_identifier_set(tool, fallback))).lower()
    description = str(tool.get("description") or tool.get("availability_observation") or "").lower()
    haystack = identifiers + "\n" + description
    return [
        rule
        for rule in _TOOL_BINDING_RULES
        if any(str(name).lower() in haystack for name in rule["tools"])
    ]


def _load_guideline_payload(agent_root: Path) -> Tuple[Optional[dict], Optional[Path]]:
    path = agent_root / "01_agent_rules" / "agent_guidelines.json"
    if not path.exists():
        return None, None
    data, err = _load_json_file(path)
    if err or not isinstance(data, dict):
        return None, None
    return data, path


def _load_main_sop_payload(agent_root: Path) -> Tuple[Optional[dict], Optional[Path], str]:
    journeys_root = agent_root / "02_journeys"
    if not journeys_root.exists():
        return None, None, ""
    for path in journeys_root.rglob("sop.json"):
        data, err = _load_json_file(path)
        if err or not isinstance(data, dict):
            continue
        if str(data.get("sop_type") or "").lower() == "main" or "main" in str(path.parent.name).lower():
            return data, path, path.parent.name
    for path in journeys_root.rglob("sop.json"):
        data, err = _load_json_file(path)
        if err or not isinstance(data, dict):
            continue
        return data, path, path.parent.name
    return None, None, ""


async def _apply_context_element_bindings(
    agent_root: Path,
    *,
    orchestrator: Any = None,
    context: Dict[str, Any] | None = None,
) -> List[str]:
    """将已生成的 tools 结构化挂载到 guideline 与 SOP state（LLM 推断绑定，无行业硬编码表）。"""
    issues: List[str] = []
    sop_payload, sop_path, journey_name = _load_main_sop_payload(agent_root)
    guideline_payload, guideline_path = _load_guideline_payload(agent_root)
    if not isinstance(sop_payload, dict) and not isinstance(guideline_payload, dict):
        return ["context element binding skipped: no sop/guideline payload"]

    states = [s for s in _ensure_list((sop_payload or {}).get("sop_states")) if isinstance(s, dict)]
    guidelines = [g for g in _ensure_list((guideline_payload or {}).get("agent_guidelines")) if isinstance(g, dict)]
    for state in states:
        state.pop("tool_ids", None)
        state.pop("retriever_ids", None)
    for guideline in guidelines:
        guideline.pop("tool_ids", None)
        guideline.pop("retriever_ids", None)
    # 保留上面的 retriever_ids 清理作为防御：源头已不再写入，但旧 LLM 产物可能残留
    state_texts = {str(s.get("state_id") or "").strip(): _state_binding_text(s) for s in states}
    guideline_texts = {str(g.get("guideline_id") or "").strip(): _guideline_binding_text(g) for g in guidelines}
    state_by_id = {str(s.get("state_id") or "").strip(): s for s in states if str(s.get("state_id") or "").strip()}
    guideline_by_id = {str(g.get("guideline_id") or "").strip(): g for g in guidelines if str(g.get("guideline_id") or "").strip()}

    tool_bind_count = 0
    all_tools: List[dict] = []
    tool_meta_files: List[Path] = []
    tools_root = agent_root / "03_tools"
    if tools_root.exists():
        for tool_meta_file in tools_root.rglob("tool_meta.json"):
            tool_data, err = _load_json_file(tool_meta_file)
            if err or not isinstance(tool_data, dict):
                issues.append(f"tool binding load failed: {tool_meta_file}: {err}")
                continue
            tools = [t for t in _ensure_list(tool_data.get("tools")) if isinstance(t, dict)]
            if not tools:
                continue
            tool_meta_files.append(tool_meta_file)
            for tool in tools:
                row = dict(tool)
                row["_meta_fallback"] = tool_meta_file.parent.name
                all_tools.append(row)

    llm_bindings: Dict[str, Dict[str, List[str]]] = {}
    if all_tools and orchestrator is not None and context is not None:
        llm_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get("CoordinatorAgent")
        llm_bindings, bind_notes = await infer_tool_context_bindings_via_llm(
            llm_agent=llm_agent,
            context=context,
            tools=[{k: v for k, v in t.items() if not k.startswith("_")} for t in all_tools],
            sop_states=states,
            guidelines=guidelines,
            journey_name=journey_name or "main",
        )
        issues.extend(bind_notes[:3])

    if tools_root.exists():
        for tool_meta_file in tool_meta_files:
            tool_data, err = _load_json_file(tool_meta_file)
            if err or not isinstance(tool_data, dict):
                continue
            tools = [t for t in _ensure_list(tool_data.get("tools")) if isinstance(t, dict)]
            if not tools:
                continue
            changed = False
            for tool in tools:
                tool.pop("used_by", None)
                fallback = tool_meta_file.parent.name
                if _apply_default_tool_schema(tool, fallback):
                    changed = True
                tool_id = _tool_primary_id(tool, fallback)
                tool_name = _tool_primary_name(tool, fallback)
                preset_gl = [
                    str(x).strip()
                    for x in _ensure_list(tool.get("guideline_ids"))
                    if str(x).strip() in guideline_by_id
                ]
                llm_row = llm_bindings.get(tool_id) or llm_bindings.get(tool_name) or llm_bindings.get(fallback) or {}
                state_hits = _append_unique_str([], *llm_row.get("state_ids", []))
                guideline_hits = _append_unique_str(preset_gl, *llm_row.get("guideline_ids", []))
                if not state_hits and not guideline_hits:
                    continue
                used_by: List[str] = []
                for state_id in state_hits:
                    state = state_by_id.get(state_id)
                    if not state:
                        continue
                    state["tool_ids"] = _append_unique_str(state.get("tool_ids"), tool_id)
                    used_by = _append_unique_str(used_by, f"sop:{journey_name}/{state_id}")
                for guideline_id in guideline_hits:
                    guideline = guideline_by_id.get(guideline_id)
                    if not guideline:
                        continue
                    guideline["tool_ids"] = _append_unique_str(guideline.get("tool_ids"), tool_id)
                    used_by = _append_unique_str(used_by, f"guideline:{guideline_id}")
                if used_by:
                    tool["used_by"] = _append_unique_str(tool.get("used_by"), *used_by)
                    changed = True
                    tool_bind_count += 1
            if changed:
                tool_data["tools"] = tools
                tool_meta_file.write_text(json.dumps(tool_data, ensure_ascii=False, indent=2), encoding="utf-8")

    if isinstance(sop_payload, dict) and sop_path:
        sop_payload["sop_states"] = states
        sop_path.write_text(json.dumps(sop_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if isinstance(guideline_payload, dict) and guideline_path:
        guideline_payload["agent_guidelines"] = guidelines
        guideline_path.write_text(json.dumps(guideline_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    if tool_bind_count == 0:
        issues.append("no tool bindings inferred")
    return issues


def _validate_global_canned_quality(
    canned_responses: List[dict],
    global_guidelines_data: Optional[dict],
) -> List[str]:
    """校验全局 canned responses 的完整性，并返回可读问题列表。"""
    issues: List[str] = []
    canned_list = [x for x in (canned_responses or []) if isinstance(x, dict)]
    canned_ids = {
        str(x.get("canned_response_id", "")).strip()
        for x in canned_list
        if str(x.get("canned_response_id", "")).strip()
    }
    empty_content_ids = [
        str(x.get("canned_response_id", "")).strip()
        for x in canned_list
        if str(x.get("canned_response_id", "")).strip()
        and not str(x.get("content", "") or "").strip()
    ]
    if empty_content_ids:
        issues.append(
            "全局模板话术存在空content: "
            + ", ".join(sorted(empty_content_ids)[:20])
        )

    guideline_bind_ids: set[str] = set()
    if isinstance(global_guidelines_data, dict):
        for gl in _ensure_list(global_guidelines_data.get("agent_guidelines", [])):
            if not isinstance(gl, dict):
                continue
            for cr_id in _ensure_list(gl.get("bind_canned_response_ids", [])):
                cid = str(cr_id or "").strip()
                if cid:
                    guideline_bind_ids.add(cid)
    missing_bound_ids = sorted(guideline_bind_ids - canned_ids)
    if missing_bound_ids:
        issues.append(
            "全局规则绑定的模板话术ID缺失: " + ", ".join(missing_bound_ids[:20])
        )

    return issues


def _sanitize_customer_canned_text(text: str) -> str:
    """将误入 canned response 的内部动作描述改写为客户可见话术。"""
    s = str(text or "").strip()
    if not s:
        return s
    internal_markers = (
        "调用",
        "工具",
        "记录",
        "设置",
        "字段",
        "变量",
        "proposal_sent",
        "retention_",
        "= true",
        "= false",
    )
    if not any(m in s for m in internal_markers):
        return s
    if any(k in s for k in ("资料", "方案", "发送")):
        return "好的，我可以为您发送相关官方资料，您可以先查看内容，后续有疑问我再为您说明。"
    if any(k in s for k in ("拒绝", "原因", "停止联系")):
        return "理解您的想法，我会尊重您的选择，并为您做好本次沟通记录。"
    return "好的，我会按合规流程为您处理，并在必要时向您说明下一步安排。"


def _sanitize_canned_payload_texts(payload: dict) -> dict:
    if not isinstance(payload, dict):
        return payload
    for key in ("agent_canned_responses", "sop_canned_responses"):
        for cr in _ensure_list(payload.get(key)):
            if isinstance(cr, dict) and "content" in cr:
                cr["content"] = _sanitize_customer_canned_text(str(cr.get("content") or ""))
    return payload


def _domain_allowed_canned_terms(business_corpus: str) -> set[str]:
    """从业务语料动态抽取允许保留的术语，避免行业硬编码白名单。"""
    corpus = str(business_corpus or "")
    allowed: set[str] = set()
    for token in re.findall(r"[\u4e00-\u9fff]{2,8}", corpus):
        allowed.add(token)
    for token in re.findall(r"[a-z]{4,}", corpus.lower()):
        allowed.add(token)
    return allowed


def _rewrite_sanitized_canned_by_id(canned_response_id: str) -> str:
    """跨域清洗后的 canned 按 ID 语义重写，避免全部压成同一句问候语。"""
    from .step_extract_canned_obs import (
        _GENERIC_GREET_SCRIPT,
        _derive_greet_customer_script,
        _infer_script_type_from_ids,
        _script_by_type,
    )

    script_type = _infer_script_type_from_ids({}, canned_response_id)
    if script_type == "greet":
        derived = _derive_greet_customer_script({"guideline_id": canned_response_id})
        if derived and derived != _GENERIC_GREET_SCRIPT:
            return derived
    return _script_by_type(script_type) or _GENERIC_GREET_SCRIPT


def _normalize_journey_canned_responses(
    canned_responses: List[dict],
    guidelines: List[dict],
) -> List[dict]:
    """Normalize branch/edge canned content against paired guidelines."""
    from .step_extract_canned_obs import _normalize_canned_content

    gl_list = [g for g in guidelines if isinstance(g, dict)]
    gl_by_id = {
        str(g.get("guideline_id") or "").strip(): g
        for g in gl_list
        if str(g.get("guideline_id") or "").strip()
    }
    out: List[dict] = []
    for cr in canned_responses or []:
        if not isinstance(cr, dict):
            continue
        cr = dict(cr)
        gl: dict = {}
        for gid in _ensure_list(cr.get("bind_guideline_ids")):
            key = str(gid or "").strip()
            if key in gl_by_id:
                gl = gl_by_id[key]
                break
        if not gl:
            cr_id = str(cr.get("canned_response_id") or "").strip()
            for g in gl_list:
                binds = [str(x).strip() for x in _ensure_list(g.get("bind_canned_response_ids"))]
                if cr_id in binds:
                    gl = g
                    break
        cr["content"] = _normalize_canned_content(
            gl,
            str(cr.get("content") or ""),
            str(cr.get("canned_response_id") or ""),
        )
        out.append(cr)
    return out


def _main_sop_corpus_text(journey: Any, backbone: Any) -> str:
    """抽取主 SOP 全文语料（节点名/指令/出边条件），供领域词放行判定。"""
    chunks: List[str] = []
    states = (
        ((journey or {}).get("sop_states") or (journey or {}).get("states"))
        if isinstance(journey, dict)
        else None
    )
    for st in states or []:
        if not isinstance(st, dict):
            continue
        for k in (
            "state_id",
            "state_name",
            "instruction",
            "description",
            "node_key_info",
            "exit_condition",
        ):
            v = str(st.get(k) or "").strip()
            if v:
                chunks.append(v)
        for t in st.get("transitions") or []:
            if isinstance(t, dict):
                c = str(t.get("condition") or "").strip()
                if c:
                    chunks.append(c)
    if not chunks and isinstance(backbone, dict):
        for n in (backbone.get("main_sop_nodes") or backbone.get("nodes") or []):
            if not isinstance(n, dict):
                continue
            for k in ("node_id", "node_name", "node_key_info", "instruction"):
                v = str(n.get(k) or "").strip()
                if v:
                    chunks.append(v)
    return " ".join(chunks)


def _sanitize_global_canned_responses(
    canned_responses: List[dict],
    *,
    business_desc: str,
    business_scenario: str = "",
    guidelines: Any = None,
    sop_corpus: str = "",
) -> Tuple[List[dict], List[str]]:
    """按业务域清洗全局话术，避免跨行业污染。

    污染词表来自 domain_lexicon（可在 system_config.yaml 覆盖）；语料含 SOP 全文，
    行业 detect→allow 规则命中时对应词汇放行。命中污染时优先按绑定 guideline 重建主题话术。
    """
    from ..utils.domain_lexicon import allowed_terms_for_corpus, contamination_terms

    issues: List[str] = []
    cleaned: List[dict] = []
    desc = dedupe_business_text(business_desc, business_scenario)
    corpus = f"{desc} {str(sop_corpus or '')}".strip()
    corpus_low = corpus.lower()
    domain_allowed = _domain_allowed_canned_terms(corpus) | set(allowed_terms_for_corpus(corpus))
    forbidden_terms = [
        term
        for term in contamination_terms()
        if term.lower() not in corpus_low and term not in domain_allowed
    ]
    gl_by_id = {
        str(g.get("guideline_id") or "").strip(): g
        for g in (guidelines or [])
        if isinstance(g, dict) and str(g.get("guideline_id") or "").strip()
    }

    def _rewrite_via_binding(cr_dict: dict, cr_id: str) -> str:
        """按绑定 guideline 重建主题话术；查不到时按 id 语义走主题模板。"""
        binds = [str(x).strip() for x in _ensure_list(cr_dict.get("bind_guideline_ids")) if str(x).strip()]
        gl = gl_by_id.get(binds[0]) if binds else None
        if gl is not None:
            from .step_extract_canned_obs import _normalize_canned_content

            rewritten = _normalize_canned_content(gl, "", cr_id)
            if rewritten:
                return rewritten
        from .step_extract_canned_obs import _rewrite_instruction_to_script

        pseudo_gl = {
            "guideline_id": (binds[0] if binds else "") + " " + cr_id,
            "condition": "",
            "action": "",
            "description": "",
        }
        rewritten = _rewrite_instruction_to_script(pseudo_gl, "")
        return rewritten or _rewrite_sanitized_canned_by_id(cr_id)

    from ..utils.canned_guideline_binding import _is_generic_opening

    for cr in canned_responses or []:
        if not isinstance(cr, dict):
            continue
        content = str(cr.get("content") or "").strip()
        cr_id = str(cr.get("canned_response_id") or "").strip()
        cr = dict(cr)
        from .step_extract_canned_obs import _looks_like_internal_strategy_text

        if _looks_like_internal_strategy_text(content):
            issues.append(
                f"内部执行说明不能作为客户话术，已删除: {cr_id or '<unknown>'}"
            )
            continue
        fixed_src = cr.get("fixed_script_source")
        if isinstance(fixed_src, dict):
            quote = str(fixed_src.get("quote") or "").strip()
            if quote:
                from ..utils.canned_guideline_binding import (
                    FIXED_SCRIPT_MIN_OVERLAP,
                    _fixed_script_overlap,
                    _light_polish_fixed_quote,
                )

                if _fixed_script_overlap(content, quote) < FIXED_SCRIPT_MIN_OVERLAP:
                    cr["content"] = _light_polish_fixed_quote(quote)
                    issues.append(f"固定话术偏离SOP原文，已恢复: {cr_id or '<unknown>'}")
            cleaned.append(cr)
            continue
        cr["content"] = _sanitize_customer_canned_text(content)
        content = str(cr.get("content") or "").strip()
        if content and forbidden_terms and any(term in content for term in forbidden_terms):
            issues.append(f"全局话术疑似跨行业污染，已重写: {cr_id or '<unknown>'}")
            patched = dict(cr)
            patched["content"] = _rewrite_via_binding(cr, cr_id)
            cleaned.append(patched)
            continue
        if content and _is_generic_opening(content):
            # 泛问候不允许原样通过：无论上游哪一步注入，都按绑定 guideline 重建。
            rewritten = _rewrite_via_binding(cr, cr_id)
            if rewritten and not _is_generic_opening(rewritten):
                issues.append(f"泛开场话术已按绑定 guideline 重写: {cr_id or '<unknown>'}")
                patched = dict(cr)
                patched["content"] = rewritten
                cleaned.append(patched)
                continue
        cleaned.append(cr)
    # 落盘前主题对齐 / 同文去重 / 参数接地
    from ..utils.canned_guideline_binding import sanitize_bound_canned_alignment

    gl_list = [g for g in (guidelines or []) if isinstance(g, dict)]
    if gl_list and cleaned:
        gl_list, cleaned, sanitize_notes = sanitize_bound_canned_alignment(
            gl_list,
            cleaned,
            grounded_text=corpus,
        )
        for note in sanitize_notes:
            issues.append(f"canned_sanitize:{note}")
    if cleaned and corpus:
        from ..utils.sop_requirement_manifest import validate_candidate_grounding

        grounded_cleaned: List[dict] = []
        dropped_ids: set[str] = set()
        for cr in cleaned:
            content = str(cr.get("content") or "").strip()
            cr_id = str(cr.get("canned_response_id") or "").strip()
            final_contamination = [term for term in forbidden_terms if term in content]
            grounding_result = validate_candidate_grounding(
                [(f"canned_response:{cr_id or '<unknown>'}", content)],
                source_text=corpus,
            )
            unsupported_claims = [
                issue
                for issue in (grounding_result.get("blockers") or [])
                if str(issue.get("code") or "") in {"UNSUPPORTED_CLAIM", "UNSUPPORTED_FACT"}
            ]
            if final_contamination or unsupported_claims:
                dropped_ids.add(cr_id)
                reason = "跨行业污染" if final_contamination else "无来源事实"
                issues.append(f"全局话术含{reason}，已移除: {cr_id or '<unknown>'}")
                continue
            grounded_cleaned.append(cr)
        if dropped_ids:
            for guideline in gl_list:
                binds = [
                    str(value).strip()
                    for value in _ensure_list(guideline.get("bind_canned_response_ids"))
                    if str(value).strip()
                ]
                guideline["bind_canned_response_ids"] = [
                    value for value in binds if value not in dropped_ids
                ]
        cleaned = grounded_cleaned
    return cleaned, issues


def _load_json_file(path: Path) -> tuple[dict | None, str | None]:
    """加载JSON文件"""
    try:
        raw = path.read_text(encoding="utf-8")
        return repair_json(raw, return_objects=True), None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def _ensure_list(x):
    """确保返回列表"""
    if isinstance(x, list):
        return x
    if x is None:
        return []
    return [x]


def _normalize_term_text(text: str) -> str:
    """术语文本规范化，用于去重。"""
    s = (text or "").strip().lower()
    s = re.sub(r"\s+", "", s)
    return s


def _merge_term_synonyms(base: dict, incoming: dict) -> None:
    """合并同名术语同义词，保序去重。"""
    base_syn = _ensure_list(base.get("synonyms", []))
    in_syn = _ensure_list(incoming.get("synonyms", []))
    merged: List[str] = []
    seen = set()
    for item in base_syn + in_syn:
        v = str(item).strip()
        if not v:
            continue
        k = _normalize_term_text(v)
        if k in seen:
            continue
        seen.add(k)
        merged.append(v)
    base["synonyms"] = merged


def _is_end_like_backbone_node(node: dict) -> bool:
    name = str(node.get("node_name") or node.get("node_key_info") or "")
    return any(token in name for token in ("收尾", "结束", "告别", "礼貌"))


def _ensure_main_backbone_safe_end_node(main_backbone: dict, *, business_desc: str = "", business_scenario: str = "") -> dict:
    """Ensure a terminal exists without inventing a template 安全收尾 node."""
    out = json.loads(json.dumps(main_backbone or {}, ensure_ascii=False))
    nodes = [n for n in _ensure_list(out.get("main_sop_nodes")) if isinstance(n, dict)]
    has_end = any(
        node.get("is_end_state") is True or _is_end_like_backbone_node(node)
        for node in nodes
    )
    if has_end or len(nodes) >= 5:
        out["main_sop_nodes"] = nodes
        return out
    if nodes:
        last = nodes[-1]
        last["is_end_state"] = True
        if not _ensure_list(last.get("transitions")):
            last["transitions"] = []
        out["safe_end_marked_last"] = True
    out["main_sop_nodes"] = nodes
    return out


def _observable_exit_condition(
    state: Dict[str, Any],
    *,
    state_names: Dict[str, str],
    primary_language: str,
) -> str:
    """Derive an observable exit from the final transition graph."""
    name = str(state.get("state_name") or state.get("state_id") or "").strip()
    if state.get("is_end_state") is True:
        if is_english_language(primary_language):
            return f'The final action or script defined by "{name}" has been executed and this flow is closed.'
        return f"已执行「{name}」规定的最终话术或处理动作，当前流程已结束。"

    observations: List[str] = []
    for transition in _ensure_list(state.get("transitions")):
        if not isinstance(transition, dict):
            continue
        condition = str(transition.get("condition") or "").strip()
        target_id = str(transition.get("target_state_id") or "").strip()
        target_name = state_names.get(target_id, target_id)
        if not condition:
            continue
        if re.search(r"(本分支处理完成|当前节点目标|本节点处理完成)", condition):
            if is_english_language(primary_language):
                condition = f'The customer response or system result needed for "{target_name}" is available'
            else:
                condition = f"已取得进入「{target_name}」所需的客户答复或系统结果"
        observations.append(condition[:100])

    observations = list(dict.fromkeys(observations))[:6]
    if observations:
        joined = "; ".join(observations)
        if is_english_language(primary_language):
            return f"One of these observable routing results is present: {joined}."
        return f"已出现以下任一可观测路由结果：{joined}。"
    if is_english_language(primary_language):
        return f'The customer response or system result required by "{name}" has been recorded.'
    return f"已取得并记录「{name}」所要求的客户答复或系统处理结果。"


def _apply_observable_exit_conditions(
    main_sop: Dict[str, Any],
    *,
    primary_language: str,
) -> Dict[str, Any]:
    out = json.loads(json.dumps(main_sop or {}, ensure_ascii=False))
    states = [state for state in _ensure_list(out.get("sop_states")) if isinstance(state, dict)]
    state_names = {
        str(state.get("state_id") or "").strip(): str(state.get("state_name") or "").strip()
        for state in states
        if str(state.get("state_id") or "").strip()
    }
    for state in states:
        current = str(state.get("exit_condition") or "").strip()
        generated = current.startswith(
            (
                "已出现以下任一可观测路由结果",
                "已取得并记录「",
                "已执行「",
                "One of these observable routing results",
                "The customer response or system result required by",
                "The final action or script defined by",
            )
        )
        if not current or generated or is_generic_exit_condition(current):
            state["exit_condition"] = _observable_exit_condition(
                state,
                state_names=state_names,
                primary_language=primary_language,
            )
    out["sop_states"] = states
    return out


_LOW_SIGNAL_TRANSITION_CONDITION_RE = re.compile(
    r"(?:"
    r"^\s*(?:\u672c(?:\u8282\u70b9|\u5206\u652f)\u5904\u7406\u5b8c\u6210|"
    r"\u5f53\u524d\u8282\u70b9\u76ee\u6807|\u5f53\u524d\u5206\u652f.*\u5b8c\u6210)"
    r"(?:[,\uff0c;；].*)?$|"
    r"^\s*(?:\u5ba2\u6237|\u7528\u6237|\u5546\u5bb6|\u5546\u6237)"
    r"\u786e\u8ba4\u5df2\u5b8c\u6210\u5f53\u524d\u8282\u70b9\u63d0\u793a\u7684\u64cd\u4f5c\s*$|"
    r"^\s*\u7cfb\u7edf\u663e\u793a\u5f53\u524d\u8282\u70b9\u8981\u6c42\u7684\u72b6\u6001\u5df2\u6ee1\u8db3\s*$|"
    r"^\s*\u5df2\u53d6\u5f97\u8fdb\u5165.+\u6240\u9700\u7684"
    r"\u5ba2\u6237\u7b54\u590d\u6216\u7cfb\u7edf\u7ed3\u679c\s*$|"
    r"^\s*(?:current node is complete|branch is complete|action is complete)"
    r"(?:[,;].*)?$|^\s*(?:proceed|continue|go) to\b"
    r")",
    re.IGNORECASE,
)


def _compact_route_text(value: Any) -> str:
    return re.sub(r"\s+|[，,。；;：:（）()‘’“”'\"「」]", "", str(value or "")).lower()


def _is_low_signal_transition_condition(condition: str) -> bool:
    value = str(condition or "").strip()
    if not value:
        return True
    if is_generic_exit_condition(value):
        return True
    if re.match(r"^(?:引导|协助|提示|告知|说明)(?:客户|用户|商家|商户|对方|其)", value):
        return True
    if re.fullmatch(
        r"(?:引导|(?:使用|按照|按).{0,12}(?:固定)?话术.{0,12}(?:引导|说明|告知))",
        value,
    ):
        return True
    return bool(_LOW_SIGNAL_TRANSITION_CONDITION_RE.search(value))


def _condition_basis_from_state_text(text: str) -> str:
    value = " ".join(str(text or "").split()).strip()
    if not value:
        return ""
    value = re.sub(r"^\s*(?:[A-Za-z]\s*)?\d+(?:\.\d+)*\s*", "", value).strip()
    value = re.sub(r"^(?:node|state)[_\-\s]*\d+\s*", "", value, flags=re.IGNORECASE).strip()
    value = re.sub(r"^\s*(?:\u8282\u70b9|\u6b65\u9aa4)\s*\d+(?:\.\d+)*\s*[:\uff1a-]?\s*", "", value)
    value = re.split(
        r"(?:->|=>|\u2192|\u8fdb\u5165|\u8f6c\u5165|\u8fd4\u56de|\u56de\u5230|\u8df3\u8f6c)",
        value,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip()
    if len(value) > 160:
        head = re.split(r"[\u3002\uff1b;\n\r]|(?<=[.!?])\s+", value, maxsplit=1)[0].strip()
        if 4 <= len(head) <= 160:
            value = head
    return value.strip(" \t,.;:\uff0c\u3002\uff1b\uff1a\u3001-")[:160]


def _target_state_condition_basis(target_state: Dict[str, Any]) -> str:
    for key in ("state_name", "node_name", "title", "node_key_info", "instruction"):
        basis = _condition_basis_from_state_text(str(target_state.get(key) or ""))
        if not basis:
            continue
        if _is_low_signal_transition_condition(basis):
            continue
        if re.fullmatch(r"(?:node|state)[_\-\s]*\d+", basis, flags=re.IGNORECASE):
            continue
        return basis
    return ""


def _semantic_terminal_class_for_condition_basis(state: Dict[str, Any]) -> str:
    if state.get("is_end_state") is True:
        return "end"
    try:
        from ..utils.business_text_utils import main_sop_terminal_class

        return str(main_sop_terminal_class(state) or "")
    except Exception:
        return ""


def _reference_transition_condition_basis(
    source_state: Dict[str, Any],
    target_state: Dict[str, Any],
) -> str:
    """Choose a meaningful condition for deterministic source-reference edges."""
    target_class = _semantic_terminal_class_for_condition_basis(target_state)
    if target_class in {"end", "handoff", "appointment", "reject"}:
        source_basis = _target_state_condition_basis(source_state)
        if source_basis:
            return source_basis
    return _target_state_condition_basis(target_state)


def _repair_low_signal_reference_transition_conditions(
    main_sop: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """Replace generic reference-edge conditions with source-backed target labels."""
    out = json.loads(json.dumps(main_sop or {}, ensure_ascii=False))
    states = [state for state in _ensure_list(out.get("sop_states")) if isinstance(state, dict)]
    by_id = {
        str(state.get("state_id") or "").strip(): state
        for state in states
        if str(state.get("state_id") or "").strip()
    }
    authoritative_sources = {
        "",
        "semantic_explicit_reference",
        "hierarchy_child_inbound",
        "hierarchy_child_restore",
        "hierarchy_lock",
        "step3_graph_completion",
    }
    patches: List[str] = []
    for state in states:
        source_id = str(state.get("state_id") or "").strip()
        repaired_transitions: List[Dict[str, Any]] = []
        changed = False
        for transition in _ensure_list(state.get("transitions")):
            if not isinstance(transition, dict):
                continue
            item = dict(transition)
            target_id = str(item.get("target_state_id") or "").strip()
            target_state = by_id.get(target_id) or {}
            if not target_state:
                repaired_transitions.append(item)
                continue
            source = str(item.get("source") or "").strip()
            target_has_source_evidence = any(
                target_state.get(key) not in (None, "", [], {})
                for key in (
                    "section_path",
                    "source_body",
                    "source_unit_id",
                    "node_key_info",
                    "instruction",
                )
            )
            if source not in authoritative_sources and not target_has_source_evidence:
                repaired_transitions.append(item)
                continue
            if not _is_low_signal_transition_condition(str(item.get("condition") or "")):
                repaired_transitions.append(item)
                continue
            replacement = _reference_transition_condition_basis(state, target_state)
            if not replacement:
                repaired_transitions.append(item)
                continue
            item["condition"] = replacement
            if not source:
                item["source"] = "target_state_semantics"
            repaired_transitions.append(item)
            changed = True
            patches.append(f"target_condition:{source_id}->{target_id}")
        if changed:
            state["transitions"] = repaired_transitions
    out["sop_states"] = states
    return out, patches


def _transition_condition_key(condition: str) -> str:
    return re.sub(
        r"[\s,.;:\uff0c\u3002\uff1b\uff1a\u3001\"'\u201c\u201d\u2018\u2019()（）\[\]【】<>《》-]+",
        "",
        str(condition or "").lower(),
    )


def _repair_duplicate_transition_conditions_from_targets(
    main_sop: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """Split indistinguishable sibling edges using target-state semantics."""
    out = json.loads(json.dumps(main_sop or {}, ensure_ascii=False))
    states = [state for state in _ensure_list(out.get("sop_states")) if isinstance(state, dict)]
    by_id = {
        str(state.get("state_id") or "").strip(): state
        for state in states
        if str(state.get("state_id") or "").strip()
    }
    patches: List[str] = []
    for state in states:
        transitions = [
            dict(item)
            for item in _ensure_list(state.get("transitions"))
            if isinstance(item, dict)
        ]
        groups: Dict[str, List[int]] = {}
        for index, transition in enumerate(transitions):
            key = _transition_condition_key(str(transition.get("condition") or ""))
            if key:
                groups.setdefault(key, []).append(index)
        changed = False
        for indexes in groups.values():
            if len(indexes) < 2:
                continue
            replacements: Dict[int, str] = {}
            replacement_keys: set[str] = set()
            for index in indexes:
                target_id = str(transitions[index].get("target_state_id") or "").strip()
                replacement = _target_state_condition_basis(by_id.get(target_id) or {})
                replacement_key = _transition_condition_key(replacement)
                old_key = _transition_condition_key(
                    str(transitions[index].get("condition") or "")
                )
                if (
                    not replacement
                    or not replacement_key
                    or replacement_key == old_key
                    or replacement_key in replacement_keys
                ):
                    replacements = {}
                    break
                replacement_keys.add(replacement_key)
                replacements[index] = replacement
            if len(replacements) != len(indexes):
                continue
            source_id = str(state.get("state_id") or "").strip()
            for index, replacement in replacements.items():
                target_id = str(transitions[index].get("target_state_id") or "").strip()
                transitions[index]["condition"] = replacement
                if not str(transitions[index].get("source") or "").strip():
                    transitions[index]["source"] = "target_state_semantics"
                patches.append(f"dedupe_condition:{source_id}->{target_id}")
                changed = True
        if changed:
            state["transitions"] = transitions
    out["sop_states"] = states
    return out, patches


_ANSWER_ROUTING_FOLLOWUP_RE = re.compile(
    r"(?:根据|按照|按).{0,16}(?:回答|回复|选择|结果).{0,16}"
    r"(?:对应|相应|匹配)?(?:节点|分支|流程)|"
    r"(?:追问|再问|换一种说法).{0,80}(?:还是|或).{0,80}"
    r"(?:根据|按照|按).{0,16}(?:回答|回复|选择|结果)",
    re.IGNORECASE,
)


def _state_business_text(state: Dict[str, Any]) -> str:
    return " ".join(
        str(state.get(key) or "")
        for key in (
            "source_body",
            "node_key_info",
            "instruction",
            "exit_condition",
            "description",
            "state_name",
            "node_name",
        )
    )


def _single_deterministic_target(
    state: Dict[str, Any],
    by_id: Dict[str, Dict[str, Any]],
) -> str:
    state_id = str(state.get("state_id") or "").strip()
    transitions = [
        item
        for item in _ensure_list(state.get("transitions"))
        if isinstance(item, dict)
        and str(item.get("target_state_id") or "").strip() in by_id
    ]
    if len(transitions) != 1:
        return ""
    target_id = str(transitions[0].get("target_state_id") or "").strip()
    if not target_id or target_id == state_id:
        return ""
    return target_id


def _repair_answer_routing_followup_transitions(
    main_sop: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """Expand follow-up answer routers from sibling decision outcomes.

    Some source SOPs write a retry node as "ask once more, then route by the
    answer".  If the compiler only had document-order evidence, it may emit one
    generic completion edge.  The parent decision already owns the observable
    outcomes, so reuse those sibling branches instead of inventing labels.
    """
    out = json.loads(json.dumps(main_sop or {}, ensure_ascii=False))
    states = [state for state in _ensure_list(out.get("sop_states")) if isinstance(state, dict)]
    by_id = {
        str(state.get("state_id") or "").strip(): state
        for state in states
        if str(state.get("state_id") or "").strip()
    }
    patches: List[str] = []
    for state in states:
        source_id = str(state.get("state_id") or "").strip()
        parent_id = str(state.get("parent_node_id") or "").strip()
        parent = by_id.get(parent_id) or {}
        if not source_id or not parent:
            continue
        if not _ANSWER_ROUTING_FOLLOWUP_RE.search(_state_business_text(state)):
            continue
        existing = [
            item
            for item in _ensure_list(state.get("transitions"))
            if isinstance(item, dict)
        ]
        if existing and any(
            not _is_low_signal_transition_condition(str(item.get("condition") or ""))
            for item in existing
        ):
            continue
        inherited: List[Dict[str, Any]] = []
        seen: set[Tuple[str, str]] = set()
        for parent_transition in _ensure_list(parent.get("transitions")):
            if not isinstance(parent_transition, dict):
                continue
            sibling_id = str(parent_transition.get("target_state_id") or "").strip()
            sibling = by_id.get(sibling_id) or {}
            if not sibling or sibling_id == source_id:
                continue
            if str(sibling.get("parent_node_id") or "").strip() != parent_id:
                continue
            condition = str(parent_transition.get("condition") or "").strip()
            if _is_low_signal_transition_condition(condition):
                condition = _target_state_condition_basis(sibling)
            if not condition:
                condition = _target_state_condition_basis(sibling)
            if not condition or _is_low_signal_transition_condition(condition):
                continue
            target_id = _single_deterministic_target(sibling, by_id) or sibling_id
            if not target_id or target_id == source_id:
                continue
            key = (
                target_id,
                _transition_condition_key(condition),
            )
            if key in seen:
                continue
            seen.add(key)
            inherited.append(
                {
                    "target_state_id": target_id,
                    "condition": condition,
                    "source": "answer_routing_sibling_semantics",
                }
            )
        if len(inherited) < 2:
            continue
        state["transitions"] = inherited
        patches.append(f"answer_routing:{source_id}:{len(inherited)}")
    out["sop_states"] = states
    return out, patches


def _main_journey_title_and_description(
    main_journey_name: str,
    *,
    primary_language: str = "zh-CN",
    has_child_links: bool = False,
) -> Tuple[str, str]:
    """Build journey-level sop_title / sop_description in the requested primary language."""
    name = str(main_journey_name or "").strip() or "main"
    lang = str(primary_language or "zh-CN").strip().lower()
    if lang.startswith("en"):
        title = f"{name} Main Journey"
        description = (
            "Main SOP backbone linking branch and edge child journeys for this business scenario."
            if has_child_links
            else "Main SOP backbone for this business scenario."
        )
    elif lang.startswith("ja"):
        title = f"{name} メインフロー"
        description = (
            "この業務シナリオの分岐・エッジ子ジャーニーを含むメインSOPフローです。"
            if has_child_links
            else "この業務シナリオのメインSOPフローです。"
        )
    elif lang.startswith("ko"):
        title = f"{name} 메인 여정"
        description = (
            "이 업무 시나리오의 분기 및 엣지 하위 여정을 포함하는 메인 SOP 흐름입니다."
            if has_child_links
            else "이 업무 시나리오의 메인 SOP 흐름입니다."
        )
    else:
        # zh-CN and other Chinese variants
        title = f"{name} 主流程"
        description = (
            "主SOP主干流程，包含分支和边缘场景链接"
            if has_child_links
            else "主SOP主干流程"
        )
    return title, description


def _build_main_journey_sop(
    main_backbone: dict,
    main_journey_name: str,
    branch_journey_map: Dict[str, List[str]],
    edge_journey_map: Dict[str, List[str]],
    business_desc: str = "",
    business_scenario: str = "",
    primary_language: str = "zh-CN",
    structure_mode: str = "auto",
) -> dict:
    """
    构建主journey的sop.json
    
    Args:
        main_backbone: Step2生成的主SOP主干
        main_journey_name: 主journey名称
        branch_journey_map: node_id -> list of branch journey names
        edge_journey_map: node_id -> list of edge journey names
    
    Returns:
        主journey的sop.json内容
    """
    main_backbone = _ensure_main_backbone_safe_end_node(
        main_backbone,
        business_desc=business_desc,
        business_scenario=business_scenario,
    )
    sop_id = main_backbone.get("sop_id", f"{main_journey_name}_sop")
    nodes = main_backbone.get("main_sop_nodes", [])
    # 有格式层级：Step7 物化前再确保确定性拓扑（防 Step3 后边被冲掉）
    _is_explicit_end = lambda _node: bool(_node.get("is_end_state") is True)
    try:
        from ..utils.main_sop_hierarchy_graph import (
            apply_deterministic_hierarchy_transitions,
            is_hierarchical_main_sop,
            node_is_explicit_end,
        )

        _is_explicit_end = node_is_explicit_end

        if is_hierarchical_main_sop(
            [n for n in nodes if isinstance(n, dict)],
            structure_mode=structure_mode,
        ):
            _hier = apply_deterministic_hierarchy_transitions(
                {"main_sop_nodes": [dict(n) for n in nodes if isinstance(n, dict)]},
                structure_mode=structure_mode,
            )
            nodes = _hier.get("main_sop_nodes") or nodes
            main_backbone = dict(main_backbone)
            main_backbone["main_sop_nodes"] = nodes
    except Exception:
        pass
    valid_ids = {
        str(n.get("node_id") or f"node_{i:03d}").strip()
        for i, n in enumerate(nodes, start=1)
        if isinstance(n, dict)
    }
    def _source_scripts(source_node: Dict[str, Any]) -> List[str]:
        from ..utils.sop_hierarchy_semantics import extract_fixed_scripts, is_fixed_script_candidate

        scripts: List[str] = []
        for raw in source_node.get("fixed_scripts") or []:
            value = str(raw or "").strip()
            if is_fixed_script_candidate(value) and value not in scripts:
                scripts.append(value)
        if not scripts:
            evidence = str(
                source_node.get("source_body") or source_node.get("node_key_info") or ""
            )
            for value in extract_fixed_scripts(evidence):
                if value not in scripts:
                    scripts.append(value)
        return scripts

    def _compose_chat_state(source_node: Dict[str, Any], action: str) -> str:
        """Keep spoken actions here; transitions own feedback routing."""
        scripts = _source_scripts(source_node)
        action = action.split("反馈分支：", 1)[0].strip().rstrip("；; ")
        parts: List[str] = []
        if action.strip():
            parts.append(f"执行动作：{action.strip()}")
        missing_scripts = [script for script in scripts if script not in action]
        if missing_scripts:
            parts.append("固定话术：" + "；".join(missing_scripts[:12]))
        return "\n".join(parts).strip() or action.strip()

    sop_states = []
    for idx, node in enumerate(nodes):
        if not isinstance(node, dict):
            continue
        node_id = node.get("node_id", f"node_{idx:03d}")
        raw_name = str(node.get("node_name") or node.get("node_key_info") or node_id).strip()
        # state_name 仅为短标签；长句语义已在 Step3/解析阶段落入 instruction/key_info
        node_name = shorten_node_display_name(
            raw_name,
            max_len=NODE_DISPLAY_NAME_MAX_LEN,
            section_path=str(node.get("section_path") or ""),
            keep_section_path_prefix=False,
        ) or raw_name[:NODE_DISPLAY_NAME_MAX_LEN]
        source_completion = (
            str(node.get("hierarchy_kind") or "").strip().lower()
            == "source_completion"
        )
        instruction = _coerce_business_text(
            (
                node.get("node_key_info") or node.get("instruction") or ""
                if source_completion
                else node.get("instruction") or node.get("node_key_info") or ""
            )
        )
        if (
            (not instruction or len(instruction) < 20)
            and raw_name
            and len(raw_name) > len(node_name)
            and raw_name != node_name
        ):
            instruction = _coerce_business_text(raw_name)
        exit_condition = _coerce_business_text(node.get("exit_condition") or "")
        if is_generic_exit_condition(exit_condition):
            exit_condition = "完成当前节点目标并满足进入下一节点的条件"
        
        branch_names = branch_journey_map.get(node_id, [])
        edge_names = edge_journey_map.get(node_id, [])
        
        child_journeys = []
        for bn in branch_names:
            inferred = _infer_node_id_from_journey_name(bn)
            if inferred and inferred != node_id:
                continue
            child_journeys.append({
                "journey_type": "branch",
                "journey_name": bn,
                "trigger": f"在[{node_name}]节点触发分支场景",
            })
        for en in edge_names:
            inferred = _infer_node_id_from_journey_name(en)
            if inferred and inferred != node_id:
                continue
            child_journeys.append({
                "journey_type": "edge",
                "journey_name": en,
                "trigger": f"在[{node_name}]节点触发边缘场景",
            })
        
        # 方案A+P0：优先透传 Step3 规划出边；仅真叶子无边时收口终态，禁止中间态静默礼貌收尾
        transitions = normalize_planned_transitions(
            node.get("transitions"),
            valid_ids=valid_ids,
            self_id=str(node_id or "").strip(),
        )
        if not transitions and idx < len(nodes) - 1 and node_allows_p0_close(node):
            close_id = resolve_close_target_state_id(
                [
                    {
                        "node_id": str(n.get("node_id") or "").strip(),
                        "node_name": str(n.get("node_name") or ""),
                    }
                    for n in nodes
                    if isinstance(n, dict)
                ]
            )
            if close_id and close_id != str(node_id or "").strip() and close_id in valid_ids:
                transitions.append(
                    {
                        "target_state_id": close_id,
                        "condition": derive_close_transition_condition(
                            {
                                "node_name": node_name,
                                "exit_condition": exit_condition,
                                "instruction": instruction,
                                "node_key_info": node.get("node_key_info") or "",
                            }
                        ),
                        "source": "p0_close",
                    }
                )
        
        state = {
            "state_id": node_id,
            "state_name": node_name,
            "state_type": (
                "fork"
                if len(
                    {
                        (
                            str(edge.get("condition") or "").strip(),
                            str(edge.get("target_state_id") or "").strip(),
                        )
                        for edge in transitions
                        if isinstance(edge, dict)
                        and str(edge.get("condition") or "").strip()
                    }
                )
                > 1
                else "chat"
            ),
            "instruction": instruction,
            "chat_state": _compose_chat_state(node, instruction),
            "exit_condition": exit_condition,
            "node_key_info": _coerce_business_text(node.get("node_key_info") or ""),
            "transitions": transitions,
            "child_journeys": child_journeys,
            "metadata": {
                "source_contract": {
                    "entry_conditions": list(node.get("entry_signals") or []),
                    "action": instruction,
                    "fixed_scripts": _source_scripts(node),
                    "materialization_reason": (
                        "fixed_script"
                        if _source_scripts(node)
                        else "feedback_router"
                        if len(transitions) > 1
                        else "explicit_action"
                    ),
                    "feedback_conditions": [
                        {
                            "condition": str(edge.get("condition") or ""),
                            "target_state_id": str(edge.get("target_state_id") or ""),
                        }
                        for edge in transitions
                        if isinstance(edge, dict)
                    ],
                }
            },
        }
        # 保留层级元数据，供写盘前 hierarchy lock 使用
        for _hk in (
            "parent_node_id",
            "section_path",
            "level",
            "hierarchy_kind",
            "branch_marker",
        ):
            if node.get(_hk) not in (None, ""):
                state[_hk] = node.get(_hk)
        
        if _is_explicit_end(node) or (idx == len(nodes) - 1 and not transitions):
            state["is_end_state"] = True
            state["transitions"] = []

        # Rebuild the runtime description after terminal normalization so its
        # feedback contract exactly matches the edges that will be published.
        state["chat_state"] = _compose_chat_state(node, instruction)
        source_contract = state.get("metadata", {}).get("source_contract")
        if isinstance(source_contract, dict):
            source_contract["feedback_conditions"] = [
                {
                    "condition": str(edge.get("condition") or ""),
                    "target_state_id": str(edge.get("target_state_id") or ""),
                }
                for edge in (state.get("transitions") or [])
                if isinstance(edge, dict)
            ]
        
        sop_states.append(state)

    # Entry conditions are derived from the actual graph after every state is
    # materialized. This makes the state contract explicit and keeps it in
    # sync with same-target multi-condition branches.
    state_by_id = {
        str(state.get("state_id") or "").strip(): state
        for state in sop_states
        if str(state.get("state_id") or "").strip()
    }
    inbound_conditions: Dict[str, List[str]] = {sid: [] for sid in state_by_id}
    for source_state in sop_states:
        for edge in source_state.get("transitions") or []:
            if not isinstance(edge, dict):
                continue
            target = str(edge.get("target_state_id") or "").strip()
            condition = str(edge.get("condition") or "").strip()
            if target in inbound_conditions and condition and condition not in inbound_conditions[target]:
                inbound_conditions[target].append(condition)
    for index, state in enumerate(sop_states):
        sid = str(state.get("state_id") or "").strip()
        contract = (state.get("metadata") or {}).get("source_contract")
        if not isinstance(contract, dict):
            continue
        derived = inbound_conditions.get(sid) or []
        if index == 0 and not derived:
            derived = ["主 Journey 被触发并进入首个业务节点"]
        contract["entry_conditions"] = derived
    
    has_child_links = bool(branch_journey_map or edge_journey_map)
    sop_title, sop_description = _main_journey_title_and_description(
        main_journey_name,
        primary_language=primary_language,
        has_child_links=has_child_links,
    )
    return {
        "sop_id": sop_id,
        "sop_type": "main",
        "sop_title": sop_title,
        "sop_description": sop_description,
        "sop_states": sop_states,
        "frozen": main_backbone.get("frozen", True),
        "frozen_at": main_backbone.get("frozen_at", datetime.now().isoformat()),
    }


def _upsert_transition(transitions: List[dict], target: str, condition: str) -> List[dict]:
    """G5: append missing edges only; never overwrite existing business conditions."""
    if not target or not condition:
        return transitions
    for item in transitions:
        if not isinstance(item, dict):
            continue
        if str(item.get("target_state_id") or "").strip() == target:
            return transitions
    transitions.append({"target_state_id": target, "condition": condition})
    return transitions


def _ensure_source_contract_terminal_states(
    main_sop: Dict[str, Any],
    manifest: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """Materialize missing close/handoff terminals required by source contracts."""
    from ..utils.business_text_utils import main_sop_terminal_class

    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    states = [
        state for state in _ensure_list(out.get("sop_states")) if isinstance(state, dict)
    ]
    ids = {
        str(state.get("state_id") or "").strip()
        for state in states
        if str(state.get("state_id") or "").strip()
    }
    patches: List[str] = []
    source_mode = str((manifest or {}).get("source_mode") or "flat").strip().lower()
    from ..utils.sop_requirement_manifest import terminal_branch_contract_satisfied

    for requirement in _ensure_list((manifest or {}).get("requirements")):
        if (
            not isinstance(requirement, dict)
            or requirement.get("type") not in {"branch", "sequence"}
            or requirement.get("enforcement") != "block"
        ):
            continue
        terminal_class = str(
            requirement.get("expected_terminal_class") or ""
        ).strip()
        if terminal_class not in {"end", "handoff", "reject"}:
            continue

        if terminal_branch_contract_satisfied(
            states,
            requirement,
            source_mode=source_mode,
        ):
            continue

        if terminal_class == "handoff":
            for state in states:
                state_name = str(state.get("state_name") or "")
                if re.search(
                    r"(创建工单|工单创建|发起转接|转人工与|转接准备)",
                    state_name,
                ):
                    state["is_end_state"] = False

        explicit_terminal = any(
            main_sop_terminal_class(state) == terminal_class
            and (
                state.get("is_end_state") is True
                or not _ensure_list(state.get("transitions"))
            )
            and not (
                terminal_class == "handoff"
                and re.search(
                    r"(创建工单|工单创建|发起转接|转人工与|转接准备)",
                    str(state.get("state_name") or ""),
                )
            )
            for state in states
        )
        if explicit_terminal:
            continue
        if terminal_class == "end" and any(
            main_sop_terminal_class(state) != "handoff"
            and (
                state.get("is_end_state") is True
                or main_sop_terminal_class(state) == "end"
            )
            for state in states
        ):
            continue

        source_id = str(requirement.get("from_node_id") or "node").strip()
        action_id = str(requirement.get("expected_target_node_id") or "").strip()
        base_id = action_id if terminal_class == "handoff" and action_id else source_id
        suffix = {
            "end": "close",
            "handoff": "handoff",
            "reject": "reject",
        }[terminal_class]
        terminal_id = f"{base_id}_{suffix}"
        counter = 2
        while terminal_id in ids:
            terminal_id = f"{base_id}_{suffix}_{counter}"
            counter += 1
        names = {
            "end": "礼貌收尾",
            "handoff": "人工转接中",
            "reject": "拒绝后收尾",
        }
        instructions = {
            "end": "确认客户无其他问题后礼貌结束本次服务。",
            "handoff": "工单创建完成后，将客户转入人工服务。",
            "reject": "确认客户拒绝继续后停止推进并礼貌结束服务。",
        }
        states.append(
            {
                "state_id": terminal_id,
                "state_name": names[terminal_class],
                "state_type": "chat",
                "instruction": instructions[terminal_class],
                "exit_condition": instructions[terminal_class],
                "node_key_info": instructions[terminal_class],
                "transitions": [],
                "child_journeys": [],
                "is_end_state": True,
                "semantic_terminal_class": terminal_class,
                "synthetic_provenance": {
                    "kind": "source_contract_terminal",
                    "requirement_id": str(requirement.get("requirement_id") or ""),
                    "from_node_id": source_id,
                    "terminal_class": terminal_class,
                },
            }
        )
        ids.add(terminal_id)
        patches.append(f"materialize_terminal:{terminal_id}:{terminal_class}")
    out["sop_states"] = states
    return out, patches


def _materialize_explicit_source_handoff_exit(
    main_sop: Dict[str, Any], manifest: Dict[str, Any]
) -> Tuple[Dict[str, Any], List[str]]:
    """Add an explicit transfer outcome before the state set is frozen."""
    from ..utils.business_text_utils import main_sop_terminal_class
    from ..utils.sop_requirement_manifest import (
        SOURCE_CONTRACT_MATCH_THRESHOLD,
        _branch_condition_score,
        _has_ambiguous_terminal_alternatives,
        _is_handoff_or_link_choice,
        _terminal_class,
    )

    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    states = [state for state in _ensure_list(out.get("sop_states")) if isinstance(state, dict)]
    ids = {str(state.get("state_id") or "") for state in states}
    patches: List[str] = []
    for requirement in _ensure_list((manifest or {}).get("requirements")):
        if not isinstance(requirement, dict) or requirement.get("type") != "branch":
            continue
        if requirement.get("enforcement") != "block":
            continue
        quote = str((requirement.get("source_ref") or {}).get("quote") or "").strip()
        condition = str(requirement.get("condition") or "").strip()
        if (
            _terminal_class(quote) != "handoff"
            or _has_ambiguous_terminal_alternatives(quote)
            or _is_handoff_or_link_choice(re.split(r"(?:→|->)", quote, maxsplit=1)[-1])
            or not condition
            or not any(condition[index:index + 4] in quote for index in range(len(condition) - 3))
        ):
            continue
        owners = [
            state for state in states
            if quote in str(state.get("node_key_info") or "")
            and state.get("is_end_state") is not True
        ]
        if len(owners) != 1:
            continue
        source = owners[0]
        source_id = str(source.get("state_id") or "")
        handoffs = [
            state for state in states
            if state.get("is_end_state") is True
            and main_sop_terminal_class(state) == "handoff"
        ]
        if len(handoffs) > 1:
            continue
        if handoffs:
            target_id = str(handoffs[0].get("state_id") or "")
        else:
            target_id = f"{source_id}_handoff"
            if target_id in ids:
                continue
            instruction = "将当前问题及已核实信息交接人工坐席，并确认转接结果。"
            states.append({
                "state_id": target_id,
                "state_name": "人工处理",
                "state_type": "chat",
                "instruction": instruction,
                "chat_state": f"执行动作：{instruction}",
                "exit_condition": "人工坐席已接收本次服务请求。",
                "node_key_info": f"来源分支：{quote}",
                "transitions": [],
                "child_journeys": [],
                "is_end_state": True,
            })
            ids.add(target_id)
        edges = [edge for edge in _ensure_list(source.get("transitions")) if isinstance(edge, dict)]
        if any(
            str(edge.get("target_state_id") or "") == target_id
            and _branch_condition_score(condition, str(edge.get("condition") or ""))
            >= SOURCE_CONTRACT_MATCH_THRESHOLD
            for edge in edges
        ):
            continue
        source["transitions"] = [*edges, {
            "target_state_id": target_id,
            "condition": condition,
            "source": "explicit_source_handoff",
            "evidence": quote,
        }]
        outcomes = [str(edge.get("condition") or "") for edge in source["transitions"]]
        source["exit_condition"] = "已出现以下任一可观测路由结果：" + "；".join(outcomes) + "。"
        contract = (source.get("metadata") or {}).get("source_contract")
        if isinstance(contract, dict):
            contract["feedback_conditions"] = [
                {"condition": str(edge.get("condition") or ""),
                 "target_state_id": str(edge.get("target_state_id") or "")}
                for edge in source["transitions"]
            ]
        patches.append(f"explicit_source_handoff:{source_id}->{target_id}")
    out["sop_states"] = states
    return out, patches


_EXPLICIT_NUMBERED_CUSTOMER_EDGE_RE = re.compile(
    r"(?P<condition>客户[^。；;\n]{2,60}?)\s*→\s*节点\s*(?P<target>\d{1,3})(?!\d)"
)


def _restore_source_backed_customer_exits(
    main_sop: Dict[str, Any], sop_text: str,
) -> Tuple[Dict[str, Any], List[str]]:
    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    states = [state for state in _ensure_list(out.get("sop_states")) if isinstance(state, dict)]
    by_id = {str(state.get("state_id") or ""): state for state in states}
    source_key = _compact_route_text(sop_text)
    patches: List[str] = []

    def add_edge(state: Dict[str, Any], target_id: str, condition: str, evidence: str) -> None:
        condition_key = _compact_route_text(condition)
        edges = [edge for edge in _ensure_list(state.get("transitions")) if isinstance(edge, dict)]
        if any(
            _compact_route_text(edge.get("condition")) == condition_key
            and str(edge.get("target_state_id") or "") != target_id
            for edge in edges
        ):
            return
        if any(
            str(edge.get("target_state_id") or "") == target_id
            and (
                condition_key in _compact_route_text(edge.get("condition"))
                or _compact_route_text(edge.get("condition")) in condition_key
            )
            for edge in edges
        ):
            return
        state["transitions"] = [*edges, {
            "target_state_id": target_id,
            "condition": condition,
            "source": "sop_explicit_reference",
            "evidence": evidence,
        }]
        patches.append(f"source_customer_exit:{state.get('state_id')}->{target_id}")

    for state in states:
        if state.get("is_end_state") is True:
            continue
        for match in _EXPLICIT_NUMBERED_CUSTOMER_EDGE_RE.finditer(
            str(state.get("node_key_info") or "")
        ):
            target_id = f"node_{int(match.group('target')):03d}"
            condition = match.group("condition").strip()
            if (
                target_id not in by_id
                or target_id == str(state.get("state_id") or "")
                or _compact_route_text(match.group(0)) not in source_key
            ):
                continue
            add_edge(state, target_id, condition, match.group(0))

    revoke_evidence = "客户在说明前明确撤回同意或要求不再联系，停止承接并礼貌结束通话"
    if _compact_route_text(revoke_evidence) in source_key:
        intro = [state for state in states if "来意介绍" in str(state.get("state_name") or "")]
        endings = [
            state for state in states
            if state.get("is_end_state") is True
            and "结束通话" in str(state.get("state_name") or "")
        ]
        if len(intro) == len(endings) == 1:
            intro_id = str(intro[0].get("state_id") or "")
            target_id = str(endings[0].get("state_id") or "")
            predecessors = [
                state for state in states
                if "身份核实" in str(state.get("state_name") or "")
                and any(
                    str(edge.get("target_state_id") or "") == intro_id
                    for edge in _ensure_list(state.get("transitions"))
                    if isinstance(edge, dict)
                )
            ]
            for state in [*predecessors, intro[0]]:
                add_edge(
                    state, target_id,
                    "客户在说明前明确撤回同意或要求不再联系",
                    revoke_evidence,
                )
            for state in predecessors:
                retained_edges = []
                misrouted_stop = False
                for edge in _ensure_list(state.get("transitions")):
                    if not isinstance(edge, dict):
                        continue
                    edge_target = by_id.get(str(edge.get("target_state_id") or "")) or {}
                    if (
                        str(edge.get("target_state_id") or "") != target_id
                        and edge_target.get("is_end_state") is not True
                        and re.search(
                            r"停呼表述|要求(?:停止联系|不再联系|停呼)|别再打|明确拒绝继续沟通",
                            str(edge.get("condition") or ""),
                        )
                    ):
                        misrouted_stop = True
                        patches.append(
                            f"drop_misrouted_stop:{state.get('state_id')}->{edge.get('target_state_id')}"
                        )
                        continue
                    retained_edges.append(edge)
                state["transitions"] = retained_edges
                if misrouted_stop:
                    add_edge(state, target_id, "客户要求不再联系", revoke_evidence)
            confirmation = "客户明确确认且无忙碌、拒绝等负面表述"
            confirmation_source = "若客户明确确认且无忙碌、拒绝等负面表述则进入来意介绍节点"
            if _compact_route_text(confirmation_source) in source_key:
                for state in predecessors:
                    for edge in _ensure_list(state.get("transitions")):
                        if (
                            isinstance(edge, dict)
                            and str(edge.get("target_state_id") or "") == intro_id
                            and "确认" in str(edge.get("condition") or "")
                            and "拒绝" not in str(edge.get("condition") or "")
                        ):
                            if edge.get("condition") != confirmation:
                                edge["condition"] = confirmation
                                edge["evidence"] = confirmation_source
                                patches.append(
                                    f"align_confirm_without_negative:{state.get('state_id')}->{intro_id}"
                                )
    out["sop_states"] = states
    return out, patches


def _remove_ungrounded_opening_seconds(
    main_sop: Dict[str, Any], grounding_text: str,
) -> Tuple[Dict[str, Any], List[str]]:
    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    states = [state for state in _ensure_list(out.get("sop_states")) if isinstance(state, dict)]
    durations = {
        match.group(0)
        for state in states
        if re.search(r"开场|亮明身份|身份核实", str(state.get("state_name") or ""))
        for match in re.finditer(r"\d+秒", str(state.get("state_name") or ""))
        if not re.search(
            rf"(?<!\d){re.escape(match.group(0)[:-1])}\s*个?\s*秒",
            grounding_text,
        )
    }
    patches: List[str] = []

    def rewrite(value: str) -> str:
        revised = value
        for duration in durations:
            escaped = re.escape(duration)
            revised = re.sub(rf"[（(]\s*{escaped}(?:内)?\s*[)）]", "", revised)
            revised = re.sub(rf"在\s*{escaped}内", "及时", revised)
            revised = re.sub(rf"{escaped}内[，,]\s*", "", revised)
            revised = revised.replace(duration + "内", "及时").replace(duration, "")
        return revised

    for state in states:
        for field in ("state_name", "instruction", "chat_state", "node_key_info", "description", "exit_condition"):
            value = state.get(field)
            if not isinstance(value, str):
                continue
            revised = rewrite(value)
            if field == "state_name" and re.search(r"开场|亮明身份|身份核实", revised):
                revised = revised.strip()
            if revised != value:
                state[field] = revised
                patches.append(f"remove_ungrounded_opening_seconds:{state.get('state_id')}:{field}")
        metadata = state.get("metadata")
        source_contract = metadata.get("source_contract") if isinstance(metadata, dict) else None
        if isinstance(source_contract, dict) and isinstance(source_contract.get("action"), str):
            current_action = source_contract["action"]
            revised_action = rewrite(current_action)
            if revised_action != current_action:
                source_contract["action"] = revised_action
                patches.append(
                    f"remove_ungrounded_opening_seconds:{state.get('state_id')}:metadata.source_contract.action"
                )
    for field in ("sop_title", "sop_description"):
        value = out.get(field)
        if isinstance(value, str):
            revised = rewrite(value)
            if revised != value:
                out[field] = revised
                patches.append(f"remove_ungrounded_opening_seconds:{field}")
    return out, patches


def _apply_source_contract_branch_edges(
    main_sop: Dict[str, Any],
    manifest: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """Materialize block branch/sequence contracts after LLM rewriting."""
    from ..utils.business_text_utils import main_sop_terminal_class

    out, terminal_patches = _ensure_source_contract_terminal_states(
        main_sop, manifest
    )
    states = [state for state in _ensure_list(out.get("sop_states")) if isinstance(state, dict)]
    by_id = {
        str(state.get("state_id") or "").strip(): state
        for state in states
        if str(state.get("state_id") or "").strip()
    }
    from ..utils.sop_requirement_manifest import (
        SOURCE_CONTRACT_MATCH_THRESHOLD,
        _branch_condition_score,
        _target_specific_requirement_semantic_score,
        resolve_manifest_state,
        resolve_manifest_target,
        terminal_branch_contract_satisfied,
    )

    source_mode = str((manifest or {}).get("source_mode") or "flat").strip().lower()
    has_sequence_contracts = any(
        isinstance(requirement, dict)
        and requirement.get("type") == "sequence"
        and requirement.get("enforcement") == "block"
        for requirement in _ensure_list((manifest or {}).get("requirements"))
    )
    if has_sequence_contracts:
        for state in states:
            state["transitions"] = [
                transition
                for transition in _ensure_list(state.get("transitions"))
                if not (
                    isinstance(transition, dict)
                    and transition.get("source") == "source_sequence_contract"
                )
            ]
    expected: Dict[Tuple[str, str], List[Tuple[str, str]]] = {}
    condition_alignment_patches: List[str] = []
    source_nodes_by_id = {
        str(node.get("node_id") or "").strip(): node
        for node in _ensure_list((manifest or {}).get("nodes"))
        if isinstance(node, dict) and str(node.get("node_id") or "").strip()
    }
    for requirement in _ensure_list((manifest or {}).get("requirements")):
        if not isinstance(requirement, dict) or requirement.get("type") != "branch":
            continue
        if requirement.get("expected_target_node_id") or requirement.get("expected_terminal_class"):
            continue
        quote = str((requirement.get("source_ref") or {}).get("quote") or "")
        source_id = str(requirement.get("from_node_id") or "").strip()
        state = by_id.get(source_id)
        if not state or "使用话术" not in quote:
            continue
        scripts = re.findall(r"[“\"]([^“”\"]{4,240})[”\"]", quote)
        if len(scripts) != 1:
            continue
        condition = str(requirement.get("condition") or "").split("→", 1)[0].strip()
        if not condition:
            continue
        script = scripts[0].strip()
        clause = f"{condition}时，使用固定话术：“{script}”"
        for field in ("instruction", "chat_state"):
            existing = str(state.get(field) or "")
            if script not in existing:
                state[field] = (existing.rstrip() + "\n" + clause).strip()
    for requirement in _ensure_list((manifest or {}).get("requirements")):
        if not isinstance(requirement, dict):
            continue
        aligned_source_condition = False
        if requirement.get("type") in {"branch", "sequence"}:
            source_id = str(requirement.get("from_node_id") or "").strip()
            target_id = str(requirement.get("expected_target_node_id") or "").strip()
            condition = str(requirement.get("condition") or "").strip()
            quote = str((requirement.get("source_ref") or {}).get("quote") or "").strip()
            source_state = by_id.get(source_id) or {}
            expected_ref = str(requirement.get("expected_target_ref") or "").strip()
            resolved_ref_id = ""
            if expected_ref:
                ref_key = _compact_route_text(expected_ref)
                ref_matches = [
                    state
                    for state in states
                    if ref_key
                    and (name_key := _compact_route_text(
                        str(state.get("state_name") or state.get("node_name") or "")
                    ))
                    and (
                        ref_key in name_key or name_key in ref_key
                    )
                ]
                if len(ref_matches) == 1:
                    resolved_ref_id = str(ref_matches[0].get("state_id") or "").strip()
                    if not target_id or target_id not in by_id or target_id != resolved_ref_id:
                        target_id = resolved_ref_id
            source_node = source_nodes_by_id.get(source_id) or {}
            source_text = str(
                source_node.get("source_body")
                or source_node.get("node_key_info")
                or ""
            )
            quote_anchor = _compact_route_text(quote[:40])
            evidence_matches = bool(
                condition in quote
                or (
                    condition in source_text
                    and len(quote_anchor) >= 8
                    and quote_anchor in _compact_route_text(source_text)
                )
            )
            condition_key = _compact_route_text(condition)
            other_contract_targets = {
                str(other.get("expected_target_node_id") or "").strip()
                for other in _ensure_list((manifest or {}).get("requirements"))
                if isinstance(other, dict)
                and other is not requirement
                and other.get("type") in {"branch", "sequence"}
                and str(other.get("from_node_id") or "").strip() == source_id
                and _compact_route_text(other.get("condition")) == condition_key
                and str(other.get("expected_target_node_id") or "").strip()
            }
            same_target = [
                edge
                for edge in _ensure_list(source_state.get("transitions"))
                if isinstance(edge, dict)
                and str(edge.get("target_state_id") or "").strip() == target_id
            ]
            if (
                source_id
                and target_id in by_id
                and condition_key
                and evidence_matches
                and not other_contract_targets.difference({target_id})
                and any(
                    _compact_route_text(edge.get("condition")) == condition_key
                    for edge in same_target
                )
            ):
                generated_sources = {
                    "semantic_explicit_reference",
                    "hierarchy_branch",
                    "hierarchy_continue",
                    "hierarchy_implicit_continue",
                }
                duplicates = [
                    edge
                    for edge in _ensure_list(source_state.get("transitions"))
                    if isinstance(edge, dict)
                    and str(edge.get("target_state_id") or "").strip() != target_id
                    and _compact_route_text(edge.get("condition")) == condition_key
                    and str(edge.get("source") or "") in generated_sources
                ]
                if duplicates:
                    duplicate_ids = {
                        id(edge) for edge in duplicates
                    }
                    source_state["transitions"] = [
                        edge for edge in _ensure_list(source_state.get("transitions"))
                        if id(edge) not in duplicate_ids
                    ]
                    condition_alignment_patches.extend(
                        f"drop_duplicate_condition:{source_id}->{str(edge.get('target_state_id') or '').strip()}"
                        for edge in duplicates
                    )
            if (
                source_id
                and target_id
                and condition
                and quote
                and evidence_matches
                and not _is_low_signal_transition_condition(condition)
                and len(same_target) == 1
                and _is_low_signal_transition_condition(same_target[0].get("condition"))
            ):
                existing_condition = str(same_target[0].get("condition") or "").strip()
                state_transitions = [
                    edge
                    for edge in _ensure_list(source_state.get("transitions"))
                    if not (
                        str(edge.get("target_state_id") or "").strip() != target_id
                        and str(edge.get("condition") or "").strip() == existing_condition
                    )
                ]
                source_state["transitions"] = state_transitions
                same_target = [
                    edge
                    for edge in state_transitions
                    if str(edge.get("target_state_id") or "").strip() == target_id
                ]
                if not same_target:
                    continue
                same_target[0]["condition"] = condition
                same_target[0]["source"] = "source_contract_condition_lock"
                if condition in quote:
                    same_target[0]["evidence"] = quote
                else:
                    condition_at = source_text.index(condition)
                    same_target[0]["evidence"] = source_text[
                        max(0, condition_at - 40) : condition_at + len(condition) + 60
                    ]
                source_state["transitions"] = [
                    edge
                    for edge in _ensure_list(source_state.get("transitions"))
                    if not (
                        str(edge.get("target_state_id") or "").strip() != target_id
                        and str(edge.get("condition") or "").strip() == condition
                    )
                ]
                condition_alignment_patches.append(
                    f"align_source_condition:{source_id}->{target_id}"
                )
                aligned_source_condition = True
        if aligned_source_condition:
            continue
        if (
            requirement.get("type") not in {"branch", "sequence"}
            or requirement.get("enforcement") != "block"
        ):
            continue
        source_state = resolve_manifest_state(
            states,
            node_id=str(requirement.get("from_node_id") or "").strip(),
            ref=str(requirement.get("from_ref") or "").strip(),
            source_mode=source_mode,
        )
        source_id = str(source_state.get("state_id") or "").strip()
        if not source_id:
            continue
        if source_state.get("is_end_state") is True:
            continue
        expected_node_id = str(requirement.get("expected_target_node_id") or "").strip()
        expected_ref = str(requirement.get("expected_target_ref") or "").strip()
        terminal_class = str(requirement.get("expected_terminal_class") or "").strip()
        if (
            terminal_class
            and not expected_node_id
            and terminal_branch_contract_satisfied(
                states,
                requirement,
                source_mode=source_mode,
            )
        ):
            continue
        if terminal_class and not expected_node_id:
            target_id = resolve_main_sop_terminal_state_id(states, terminal_class)
        else:
            target_state = resolve_manifest_target(
                states,
                node_id=expected_node_id,
                ref=expected_ref,
                terminal_class=terminal_class,
                source_mode=source_mode,
            )
            target_id = str(target_state.get("state_id") or "").strip()
        condition = str(requirement.get("condition") or "").strip()
        if expected_node_id and expected_node_id in by_id:
            cand = by_id[expected_node_id]
            cand_name = str(cand.get("state_name") or cand.get("node_name") or "")
            ref_ok = (not expected_ref) or (
                expected_ref in cand_name or cand_name in expected_ref
            )
            if ref_ok:
                target_id = expected_node_id
        if not target_id or target_id not in by_id or target_id == source_id or not condition:
            continue
        from ..utils.business_text_utils import is_confirm_gate_name, main_sop_terminal_class
        from ..utils.journey_exit_polarity import (
            is_outcome_pair,
            should_skip_mixed_handoff_contract,
        )

        _src_obj = by_id.get(source_id) or {}
        _src_name = str(_src_obj.get("state_name") or _src_obj.get("node_name") or "")
        _tgt_obj = by_id.get(target_id) or {}
        _tgt_name = str(_tgt_obj.get("state_name") or _tgt_obj.get("node_name") or "")
        if _is_low_signal_transition_condition(condition):
            semantic_condition = _reference_transition_condition_basis(_src_obj, _tgt_obj)
            if semantic_condition:
                condition = semantic_condition
        _tgt_kind = (
            "confirm"
            if is_confirm_gate_name(_tgt_name)
            else (
                "handoff"
                if main_sop_terminal_class(_tgt_obj) == "handoff"
                else ""
            )
        )
        if should_skip_mixed_handoff_contract(condition, _tgt_kind):
            continue
        if is_outcome_pair(_src_name, _tgt_name):
            continue
        existing_transitions = [
            item
            for item in _ensure_list((by_id.get(source_id) or {}).get("transitions"))
            if isinstance(item, dict)
        ]
        retargeted_handoff = False
        if (
            terminal_class == "handoff"
            and isinstance((by_id.get(target_id) or {}).get("synthetic_provenance"), dict)
        ):
            for edge in existing_transitions:
                old_target = str(edge.get("target_state_id") or "").strip()
                old_condition = str(edge.get("condition") or "")
                if (
                    old_target != target_id
                    and main_sop_terminal_class(by_id.get(old_target) or {}) == "end"
                    and re.search(r"转人工|人工坐席|人工客服|转接专员|转真人", old_condition)
                    and _branch_condition_score(condition, old_condition)
                    >= SOURCE_CONTRACT_MATCH_THRESHOLD
                ):
                    edge["target_state_id"] = target_id
                    edge["source"] = "source_contract_terminal_repair"
                    condition_alignment_patches.append(
                        f"retarget_handoff:{source_id}:{old_target}->{target_id}"
                    )
                    retargeted_handoff = True
        if retargeted_handoff:
            continue
        existing_targets = {
            str(item.get("target_state_id") or "").strip()
            for item in existing_transitions
        }
        if expected_node_id and expected_node_id in existing_targets:
            existing_target_transitions = [
                item
                for item in existing_transitions
                if str(item.get("target_state_id") or "").strip() == expected_node_id
            ]
            repaired_transition = next(
                (
                    item
                    for item in existing_target_transitions
                    if str(item.get("source") or "").strip()
                    in {"step3_graph_completion", "target_state_semantics"}
                    and not _is_low_signal_transition_condition(
                        str(item.get("condition") or "")
                    )
                ),
                None,
            )
            if repaired_transition is not None:
                if (
                    source_mode == "hierarchy"
                    and evidence_matches
                    and condition in quote
                    and not any(
                        _branch_condition_score(condition, str(item.get("condition") or ""))
                        >= SOURCE_CONTRACT_MATCH_THRESHOLD
                        for item in existing_target_transitions
                    )
                ):
                    repaired_transition["condition"] = condition
                    repaired_transition["source"] = "source_contract_condition_lock"
                    repaired_transition["evidence"] = quote
                    condition_alignment_patches.append(
                        f"align_source_condition:{source_id}->{expected_node_id}"
                    )
                continue
            lexical_match = any(
                _branch_condition_score(
                    condition,
                    str(item.get("condition") or ""),
                )
                >= SOURCE_CONTRACT_MATCH_THRESHOLD
                for item in existing_target_transitions
            )
            if lexical_match:
                continue
            # Do not overwrite the first same-target edge in hierarchy mode.
            # Distinct source outcomes are separate branch contracts; append a
            # new edge unless one of the existing conditions semantically
            # matches this requirement.
            if source_mode == "hierarchy" and len(existing_target_transitions) == 1:
                transition = existing_target_transitions[0]
                transition["condition"] = condition
                transition["source"] = "source_contract_condition_lock"
                condition_alignment_patches.append(
                    f"align_source_condition:{source_id}->{expected_node_id}"
                )
                continue
            if any(
                _target_specific_requirement_semantic_score(
                    condition,
                    str(item.get("condition") or ""),
                    expected_target=_tgt_obj,
                )
                >= SOURCE_CONTRACT_MATCH_THRESHOLD
                for item in existing_target_transitions
            ):
                continue

        sibling_outs = [
            tid
            for tid in existing_targets
            if tid
            and tid != target_id
            and (by_id.get(tid) or {}).get("is_end_state") is not True
            and main_sop_terminal_class(by_id.get(tid) or {})
            not in {"end", "handoff", "appointment", "reject"}
        ]
        target_obj = by_id.get(target_id) or {}
        target_is_semantic_sink = (
            target_obj.get("is_end_state") is True
            or isinstance(target_obj.get("synthetic_provenance"), dict)
            or main_sop_terminal_class(str(target_obj.get("state_name") or ""))
            in {"end", "handoff", "appointment", "reject"}
        )
        is_new_synthetic = isinstance(target_obj.get("synthetic_provenance"), dict)
        if (
            source_mode == "hierarchy"
            and sibling_outs
            and target_is_semantic_sink
            and not is_new_synthetic
        ):
            # Numbered exclusive children already exist; do not merge their
            # conditions onto an existing appointment/handoff/end sink.
            continue
        expected.setdefault((source_id, target_id), [])
        contract_item = (condition, str(requirement.get("type") or "branch"))
        if contract_item not in expected[(source_id, target_id)]:
            expected[(source_id, target_id)].append(contract_item)

    patches: List[str] = list(terminal_patches) + condition_alignment_patches
    for (source_id, target_id), contract_items in expected.items():
        state = by_id[source_id]
        same_target_existing = [
            transition
            for transition in _ensure_list(state.get("transitions"))
            if isinstance(transition, dict)
            and str(transition.get("target_state_id") or "").strip() == target_id
        ]
        contract_conditions = [condition for condition, _ in contract_items if condition]
        transitions = [
            transition
            for transition in _ensure_list(state.get("transitions"))
            if isinstance(transition, dict)
            and str(transition.get("target_state_id") or "").strip() != target_id
        ]
        for transition in same_target_existing:
            existing_condition = str(transition.get("condition") or "").strip()
            if not existing_condition or _is_low_signal_transition_condition(existing_condition):
                continue
            if any(
                max(
                    _branch_condition_score(condition, existing_condition),
                    _target_specific_requirement_semantic_score(
                        condition,
                        existing_condition,
                        expected_target=by_id.get(target_id) or {},
                    ),
                )
                >= SOURCE_CONTRACT_MATCH_THRESHOLD
                for condition in contract_conditions
            ):
                continue
            transitions.append(transition)
        for condition, contract_type in contract_items:
            if any(
                str(transition.get("target_state_id") or "").strip() == target_id
                and max(
                    _branch_condition_score(
                        condition,
                        str(transition.get("condition") or ""),
                    ),
                    _target_specific_requirement_semantic_score(
                        condition,
                        str(transition.get("condition") or ""),
                        expected_target=by_id.get(target_id) or {},
                    ),
                )
                >= SOURCE_CONTRACT_MATCH_THRESHOLD
                for transition in transitions
                if isinstance(transition, dict)
            ):
                continue
            transitions.append(
                {
                    "target_state_id": target_id,
                    "condition": condition,
                    "source": (
                        "source_sequence_contract"
                        if contract_type == "sequence"
                        else "source_contract"
                    ),
                }
            )
        state["transitions"] = transitions
        patches.append(f"source_contract:{source_id}->{target_id}")
    global_stop_requirements = [
        requirement
        for requirement in _ensure_list((manifest or {}).get("requirements"))
        if isinstance(requirement, dict)
        and requirement.get("type") == "branch"
        and requirement.get("enforcement") == "block"
        and (
            str(requirement.get("expected_terminal_class") or "") in {"end", "reject"}
            or re.search(
                r"结束通话|结束对话|礼貌结束|停止触达",
                str((requirement.get("source_ref") or {}).get("quote") or ""),
            )
        )
        and re.search(r"拒绝", str(requirement.get("condition") or ""))
        and re.search(r"不再来电|不再联系|停止联系|停呼", str(requirement.get("condition") or ""))
    ]
    end_states = [
        state for state in states
        if main_sop_terminal_class(state) == "end"
        and state.get("is_end_state") is True
    ]
    if len(end_states) == 1 and global_stop_requirements:
        end_id = str(end_states[0].get("state_id") or "")
        stop_condition = "客户明确拒绝继续沟通或要求不再联系"
        for state in states:
            state_id = str(state.get("state_id") or "")
            if state_id == end_id or state.get("is_end_state") is True:
                continue
            edges = _ensure_list(state.get("transitions"))
            if any(
                isinstance(edge, dict)
                and str(edge.get("target_state_id") or "") == end_id
                and re.search(r"拒绝|停呼|不再联系|不再来电", str(edge.get("condition") or ""))
                for edge in edges
            ):
                continue
            state["transitions"] = [
                *edges,
                {"target_state_id": end_id, "condition": stop_condition,
                 "source": "source_contract_global_stop"},
            ]
            patches.append(f"global_stop_exit:{state_id}->{end_id}")
    out["sop_states"] = states
    return out, patches


def _prune_orphan_source_contract_terminals(
    main_sop: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """Remove only provenance-marked synthetic terminals with no valid inbound edge."""
    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    states = [state for state in _ensure_list(out.get("sop_states")) if isinstance(state, dict)]
    ids = {
        str(state.get("state_id") or "").strip()
        for state in states
        if str(state.get("state_id") or "").strip()
    }
    inbound = {state_id: 0 for state_id in ids}
    for state in states:
        for transition in _ensure_list(state.get("transitions")):
            if not isinstance(transition, dict):
                continue
            target_id = str(transition.get("target_state_id") or "").strip()
            if target_id in inbound:
                inbound[target_id] += 1
    removable = {
        str(state.get("state_id") or "").strip()
        for state in states
        if isinstance(state.get("synthetic_provenance"), dict)
        and state["synthetic_provenance"].get("kind") == "source_contract_terminal"
        and inbound.get(str(state.get("state_id") or "").strip(), 0) == 0
    }
    if not removable:
        return out, []
    out["sop_states"] = [
        state
        for state in states
        if str(state.get("state_id") or "").strip() not in removable
    ]
    patches = [f"prune_orphan_synthetic_terminal:{state_id}" for state_id in sorted(removable)]
    return out, patches


def _align_semantic_terminal_routes(
    main_sop: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """Keep close/handoff terminals distinct and route action states correctly."""
    from ..utils.business_text_utils import main_sop_terminal_class

    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    states = [state for state in _ensure_list(out.get("sop_states")) if isinstance(state, dict)]
    by_id = {
        str(state.get("state_id") or "").strip(): state
        for state in states
        if str(state.get("state_id") or "").strip()
    }
    patches: List[str] = []

    for state in states:
        state_id = str(state.get("state_id") or "").strip()
        transitions = [item for item in _ensure_list(state.get("transitions")) if isinstance(item, dict)]
        state_name = str(state.get("state_name") or "")
        name_class = main_sop_terminal_class(state_name)
        is_handoff_action = bool(
            name_class == "handoff"
            and re.search(r"(创建工单|工单创建|发起转接|转人工与|转接准备)", state_name)
        )
        if (
            not transitions
            and name_class in {"end", "handoff", "reject"}
            and not is_handoff_action
        ):
            if state.get("is_end_state") is not True:
                state["is_end_state"] = True
                patches.append(f"mark_terminal:{state_id}:{name_class}")
            continue
        if state.get("is_end_state") is True:
            continue
        if name_class not in {"handoff", "appointment", "reject"}:
            continue
        target_id = resolve_main_sop_terminal_state_id(states, name_class)
        if not target_id or target_id == state_id:
            continue
        target = by_id.get(target_id) or {}
        target_class = main_sop_terminal_class(target)
        if target_class != name_class:
            continue
        # Container/decision nodes already have numbered sibling branches
        # (e.g. 3.4.1 点击卡片 / 3.4.2 坚持立即结清). Do not collapse them
        # onto a semantic appointment/handoff sink.
        business_outs = [
            item
            for item in transitions
            if str(item.get("target_state_id") or "").strip()
            and str(item.get("target_state_id") or "").strip() != target_id
            and (by_id.get(str(item.get("target_state_id") or "").strip()) or {}).get(
                "is_end_state"
            )
            is not True
        ]
        if len(transitions) >= 2 or business_outs:
            continue
        # An action state such as "create ticket and hand off" must not also
        # retain a generic polite-close edge injected by an earlier fallback.
        filtered_transitions = [
            item
            for item in transitions
            if (
                main_sop_terminal_class(
                    by_id.get(str(item.get("target_state_id") or "").strip(), {})
                )
                in {"", name_class}
            )
        ]
        if len(filtered_transitions) != len(transitions):
            patches.append(f"remove_terminal_mismatch:{state_id}:{name_class}")
        transitions = filtered_transitions
        matching = [
            item
            for item in transitions
            if str(item.get("target_state_id") or "").strip() == target_id
        ]
        if matching:
            state["transitions"] = transitions
            continue
        state["transitions"] = transitions + [
            {
                "target_state_id": target_id,
                "condition": str(state.get("exit_condition") or "").strip()
                or f"已完成{name_class}前置动作",
                "source": "terminal_class_route",
            }
        ]
        patches.append(f"terminal_route:{state_id}->{target_id}:{name_class}")

    out["sop_states"] = states
    return out, patches


def _ordered_main_state_ids(states: List[dict]) -> List[str]:
    return [
        str(s.get("state_id") or "").strip()
        for s in states
        if isinstance(s, dict) and str(s.get("state_id") or "").strip()
    ]


def _align_main_sop_business_transitions(main_sop: Dict[str, Any]) -> Dict[str, Any]:
    """Structural transition alignment only; do not inject industry semantics."""
    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    states = [s for s in _ensure_list(out.get("sop_states")) if isinstance(s, dict)]
    state_ids = _ordered_main_state_ids(states)
    if not state_ids:
        return out
    terminal_state_id = terminal_main_state_id(states)
    safety_state_id = resolve_main_sop_safety_state_id(states) or terminal_state_id
    state_by_id = {str(s.get("state_id") or "").strip(): s for s in states}

    for idx, sid in enumerate(state_ids):
        terminal_candidate = state_by_id.get(sid) or {}
        if sid == terminal_state_id and (
            terminal_candidate.get("is_end_state") is True
            or not _ensure_list(terminal_candidate.get("transitions"))
        ):
            continue
        st = state_by_id.get(sid)
        if not st:
            continue
        st["is_end_state"] = st.get("is_end_state") is True
        if st.get("is_end_state") is True:
            st["transitions"] = []
            st["child_journeys"] = []
            continue
        transitions = [t for t in _ensure_list(st.get("transitions")) if isinstance(t, dict)]
        # §30：已有规划出边时不改拓扑、不叠「安全收尾」模板边；
        # 仅真叶子/显式收口且无出边时关终态（中间业务态禁止静默礼貌收尾）。
        has_planned = bool(transitions)
        if (
            not has_planned
            and safety_state_id
            and safety_state_id != sid
            and node_allows_p0_close(st)
        ):
            close_cond = derive_close_transition_condition(st)
            transitions = _upsert_transition(transitions, safety_state_id, close_cond)
        st["transitions"] = transitions

    if terminal_state_id in state_by_id and (
        state_by_id[terminal_state_id].get("is_end_state") is True
        or not _ensure_list(state_by_id[terminal_state_id].get("transitions"))
    ):
        st = state_by_id[terminal_state_id]
        st["transitions"] = []
        st["child_journeys"] = []
        st["is_end_state"] = True
    return out


def _dedupe_transition_conditions_in_sop(sop_data: Dict[str, Any]) -> Dict[str, Any]:
    """Ensure each state has unique transition conditions after language normalization."""
    out = json.loads(json.dumps(sop_data, ensure_ascii=False))
    for state in _ensure_list(out.get("sop_states")):
        if not isinstance(state, dict):
            continue
        transitions = [t for t in _ensure_list(state.get("transitions")) if isinstance(t, dict)]
        seen: set[str] = set()
        for idx, transition in enumerate(transitions, start=1):
            cond = str(transition.get("condition") or "").strip()
            if not cond:
                continue
            key = re.sub(r"\s+", "", cond.lower())
            if key in seen:
                target = str(transition.get("target_state_id") or "next_state")
                transition["condition"] = f"{cond} Target transition: {target} (alternative path {idx})."
                key = re.sub(r"\s+", "", str(transition["condition"]).lower())
            seen.add(key)
        state["transitions"] = transitions
    return out


def _drop_dangling_transitions_in_sop(sop_data: Dict[str, Any]) -> Dict[str, Any]:
    """Remove transitions that target states not present in the same SOP."""
    out = json.loads(json.dumps(sop_data, ensure_ascii=False))
    states = [state for state in _ensure_list(out.get("sop_states")) if isinstance(state, dict)]
    state_ids = {str(state.get("state_id") or "").strip() for state in states if str(state.get("state_id") or "").strip()}
    if not state_ids:
        return out
    for state in states:
        cleaned: List[Dict[str, Any]] = []
        seen: set[Tuple[str, str]] = set()
        for transition in _ensure_list(state.get("transitions")):
            if not isinstance(transition, dict):
                continue
            target = str(transition.get("target_state_id") or "").strip()
            if not target or target not in state_ids:
                continue
            condition = str(transition.get("condition") or "").strip()
            key = (target, re.sub(r"\s+", "", condition.lower()))
            if key in seen:
                continue
            seen.add(key)
            cleaned.append(transition)
        state["transitions"] = cleaned
    return out


def _build_main_journey_guidelines(
    main_journey_name: str,
    global_guidelines: Optional[dict],
    sop_scoped_guidelines: Optional[List[dict]] = None,
) -> dict:
    """
    构建主journey的sop_guidelines.json。
    有 LLM 生成的 journey 级规则时写入 sop_scoped_guidelines（与全局规则库互补、不重合）；
    无生成结果时回退为纯引用全局规则的 stub。
    """
    scoped = [g for g in (sop_scoped_guidelines or []) if isinstance(g, dict)]
    if scoped:
        remark = f"主Journey专属规则 {len(scoped)} 条（与全局规则库互补，不重合）；其余通用约束引用全局规则"
    else:
        remark = "主Journey引用全局规则，不生成专属规则"
    return {
        "sop_id": f"{main_journey_name}_sop",
        "sop_title": f"{main_journey_name} 主流程规则",
        "remark": remark,
        "sop_canned_responses": [],
        "sop_scoped_guidelines": scoped,
        "global_guideline_reference": "01_agent_rules/agent_guidelines.json",
    }


def _add_parent_link_to_journey(
    sop_data: dict,
    parent_sop_id: str,
    parent_node_id: str,
    is_edge_case: bool = False,
) -> dict:
    """
    为子journey添加父journey链接
    """
    sop_data["parent_sop_id"] = parent_sop_id
    sop_data["parent_state_id"] = parent_node_id
    # Backward compatibility: if old field exists in source payload, drop it to avoid ambiguity.
    if "parent_node_id" in sop_data:
        del sop_data["parent_node_id"]
    if is_edge_case:
        sop_data["is_edge_case"] = True
    return sop_data


def _fix_branch_sop_transitions(sop_data: dict) -> dict:
    """
    修复分支SOP的transitions字段
    确保每个state都有正确的transitions字段
    """
    sop_states = sop_data.get("sop_states", [])
    if not sop_states:
        return sop_data
    
    fixed_states = []
    for idx, state in enumerate(sop_states):
        if not isinstance(state, dict):
            fixed_states.append(state)
            continue
        
        state_id = state.get("state_id", f"state_{idx}")
        
        if "transitions" not in state or not state.get("transitions"):
            transitions = []
            next_idx = idx + 1
            if next_idx < len(sop_states):
                next_state = sop_states[next_idx]
                if isinstance(next_state, dict):
                    next_state_id = next_state.get("state_id", f"state_{next_idx}")
                    condition = state.get("condition", "当前节点目标已完成且用户同意继续进入下一阶段")
                    transitions.append({
                        "target_state_id": next_state_id,
                        "condition": condition,
                    })
            
            if state.get("is_end_state") is True:
                transitions = []
            
            state["transitions"] = transitions
        
        fixed_states.append(state)
    
    sop_data["sop_states"] = fixed_states
    return sop_data


def _selected_shadow_rework_contract(
    shadow: Any, authority_audit: Dict[str, Any]
) -> Dict[str, Any] | None:
    if (
        isinstance(shadow, dict)
        and authority_audit.get("selected_producer") == "shadow_compiler"
    ):
        return shadow
    return None


async def step7_config_assembly_handler(context: Dict[str, Any], orchestrator) -> Dict[str, Any]:
    logger.info("Step 7(v2): config assembly started - integrating previous step outputs")
    output_dir = Path(context.get("output_dir", "./output/step7_config_assembly"))
    output_dir.mkdir(parents=True, exist_ok=True)
    log_dir = Path(context.get("step_log_dir", output_dir / "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)
    msg_dir = Path(context.get("step_message_archive_dir", output_dir / "message_archive"))
    msg_dir.mkdir(parents=True, exist_ok=True)
    step_log_file = log_dir / "step7_config_assembly.log"
    archive_file = msg_dir / "step7_config_assembly_messages.jsonl"

    def _append_log(msg: str):
        with open(step_log_file, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat()}] {msg}\n")

    def _append_archive(event: str, payload: dict):
        with open(archive_file, "a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {"ts": datetime.now().isoformat(), "event": event, "payload": payload},
                    ensure_ascii=False,
                )
                + "\n"
            )

    _append_log("Step7 started")
    quality_pkg = is_question_confirm_quality_path(context)
    _append_archive("input_loaded", {"output_dir": str(output_dir)})

    try:
        output_base = Path(context.get("output_base_dir", output_dir.parent))
        raw_ctx_cfg = context.get("config") or {}
        orch_cfg = getattr(orchestrator, "config", {}) or {}
        run_cfg = (
            raw_ctx_cfg
            if isinstance(raw_ctx_cfg, dict) and raw_ctx_cfg.get("pipeline_steps") is not None
            else orch_cfg if isinstance(orch_cfg, dict) else {}
        )
        sys_cfg = (
            run_cfg.get("system_config")
            if isinstance(run_cfg, dict) and isinstance(run_cfg.get("system_config"), dict)
            else (run_cfg if isinstance(run_cfg, dict) else {})
        )
        generate_sop_observations = generate_sop_observations_enabled(sys_cfg)
        include_user_profiles = generate_user_profiles_in_package_enabled(sys_cfg)
        include_observability = generate_agent_observability_enabled(sys_cfg)
        # Tools/Glossary 继续下线；Variables 可单独开启
        legacy_elements_on = generate_tools_glossary_variables_enabled(sys_cfg)
        variables_on = generate_variables_enabled(sys_cfg)
        scenario_variable_mode = str(context.get("agent_scenario") or "") in {"inbound", "outbound"}
        if not legacy_elements_on:
            _append_log("Tools/Glossary elements retired: skip glossary/tools assembly")
        if variables_on:
            _append_log("Variables element enabled: will extract and assemble variables")
        else:
            _append_log("Variables element disabled: metadata variables=[]")
        if not generate_sop_observations:
            _append_log("parlant_output.generate_sop_observations=false，组装时跳过 sop_observations.json")

        # Step1 在 v2 中产出主 SOP 主干；保留旧目录兼容历史产物。
        step1_dir = output_base / "step1_objective_alignment_main_sop"
        step2_legacy_dir = output_base / "step2_objective_alignment_main_sop"
        step3_dir = output_base / "step3_global_rules_and_glossary"
        step4_dir = output_base / "step4_user_profile"
        step5_dir = output_base / "step5_branch_sop_parallel"
        step6_dir = output_base / "step6_edge_cases"
        step_extract_dir = output_base / "step_extract_canned_obs"
        step5_enabled = is_step_enabled(run_cfg, 5)
        step6_enabled = is_step_enabled(run_cfg, 6)
        child_pipeline_enabled = is_child_journey_pipeline_enabled(run_cfg)
        
        if not step3_dir.exists():
            raise ValueError(f"Step3输出目录不存在: {step3_dir}")
        if not step4_dir.exists():
            if is_step_enabled(run_cfg, 4):
                raise ValueError(f"Step4输出目录不存在: {step4_dir}")
            if include_user_profiles:
                write_step4_skipped_outputs(
                    output_dir=step4_dir,
                    business_desc=str(context.get("business_desc") or ""),
                )
                _append_log("Step4 skipped: created stub user profiles for assembly")
        
        agent_name, agent_name_explicit = _resolve_agent_directory_name(context)
        if agent_name_explicit:
            logger.info(f"Step7: 使用显式指定的 agent 包目录名: {agent_name}")
        else:
            logger.info(f"Step7: 使用业务描述推导的 agent 包目录名: {agent_name}")
        primary_language = context.get("primary_language", "zh-CN")
        supported_languages = context.get("supported_languages", [primary_language])
        main_journey_name = _resolve_main_journey_name(context)
        if not child_pipeline_enabled:
            _append_log("Child journey pipeline disabled (Step5/6 off): main-only assembly")
        
        parlant_root = output_base / "parlant_agent_config"
        if parlant_root.exists():
            shutil.rmtree(parlant_root)
        agent_root = parlant_root / "agents" / agent_name
        (agent_root / "00_agent_base").mkdir(parents=True, exist_ok=True)
        (agent_root / "01_agent_rules").mkdir(parents=True, exist_ok=True)
        (agent_root / "02_journeys").mkdir(parents=True, exist_ok=True)
        if legacy_elements_on:
            (agent_root / "03_tools").mkdir(parents=True, exist_ok=True)
        
        assembled_files: List[str] = []
        integration_issues: List[str] = []
        _shadow_preflight_records: List[Dict[str, Any]] = []
        
        global_guidelines_data = None
        step3_global_guidelines = step3_dir / "agent_guidelines.json"
        extracted_global_guidelines = step_extract_dir / "global_guidelines.json"
        global_guidelines_source = (
            extracted_global_guidelines
            if extracted_global_guidelines.exists()
            else step3_global_guidelines
        )
        if global_guidelines_source.exists():
            data, err = _load_json_file(global_guidelines_source)
            if err:
                integration_issues.append(f"Step3全局规则加载失败: {err}")
            else:
                global_guidelines_data = data
                if not generate_agent_observations_enabled(sys_cfg) and isinstance(global_guidelines_data, dict):
                    global_guidelines_data = dict(global_guidelines_data)
                    global_guidelines_data.pop("agent_observations", None)
                    strip_observation_links_from_guidelines(
                        global_guidelines_data.get("agent_guidelines"),
                    )
                # 全局规则契约清理：剥离 condition/action 中夹带的 node_xxx 指代（节点级约束归 journey guideline）
                if isinstance(global_guidelines_data, dict):
                    _strip_notes = strip_node_refs_from_global_guidelines(
                        global_guidelines_data.get("agent_guidelines") or []
                    )
                    if _strip_notes:
                        _append_log(
                            "Global guideline node-ref strip: " + "; ".join(_strip_notes[:8])
                        )
                if isinstance(global_guidelines_data, dict):
                    _guideline_source = str(
                        context.get("raw_main_sop_text")
                        or context.get("sop")
                        or context.get("step1_main_sop_file")
                        or context.get("source_main_sop_markdown")
                        or context.get("main_sop_markdown")
                        or ""
                    )
                    _guideline_grounding = "\n".join(
                        part
                        for part in (
                            _guideline_source,
                            clarification_answers_text(context.get("clarification_answers")),
                        )
                        if str(part or "").strip()
                    )
                    _grounded_guidelines, _fact_notes = sanitize_guideline_literal_facts(
                        global_guidelines_data.get("agent_guidelines") or [],
                        grounded_text=_guideline_grounding,
                    )
                    if _fact_notes:
                        global_guidelines_data = dict(global_guidelines_data)
                        global_guidelines_data["agent_guidelines"] = _grounded_guidelines
                        _append_log(
                            "Global guideline literal-fact grounding: "
                            + "; ".join(_fact_notes[:8])
                        )
                # 全局规则同层语义去重：目标 ~20 条且任意两条 condition 不重合
                if isinstance(global_guidelines_data, dict):
                    _gl_list = global_guidelines_data.get("agent_guidelines")
                    if isinstance(_gl_list, list) and len(_gl_list) > 1:
                        _gl_list, _gl_dedupe_notes = dedupe_guidelines_intra(_gl_list)
                        if _gl_dedupe_notes:
                            global_guidelines_data = dict(global_guidelines_data)
                            global_guidelines_data["agent_guidelines"] = _gl_list
                            _append_log(
                                "Global guideline intra dedupe: "
                                + "; ".join(_gl_dedupe_notes[:6])
                            )
                rules_out = agent_root / "01_agent_rules" / "agent_guidelines.json"
                rules_out.write_text(
                    json.dumps(
                        _build_global_guidelines_output_payload(
                            global_guidelines_data or {},
                            agent_name=agent_name,
                            primary_language=primary_language,
                        ),
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                assembled_files.append(str(rules_out))
        else:
            integration_issues.append(
                "全局规则文件不存在: "
                f"{extracted_global_guidelines} / {step3_global_guidelines}"
            )

        all_canned_responses: List[dict] = []
        
        global_canned_file = step_extract_dir / "global_canned_responses.json"
        if global_canned_file.exists():
            data, err = _load_json_file(global_canned_file)
            if err:
                integration_issues.append(f"提取步骤全局canned responses加载失败: {err}")
            else:
                cr_list = data.get("agent_canned_responses", [])
                if isinstance(cr_list, list):
                    all_canned_responses.extend(cr_list)
                target = agent_root / "01_agent_rules" / "agent_canned_responses.json"
                target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                assembled_files.append(str(target))
                _append_log(f"Loaded global canned responses from extraction step: {len(cr_list)} items")
        else:
            step3_canned = step3_dir / "agent_canned_responses.json"
            if step3_canned.exists():
                data, err = _load_json_file(step3_canned)
                if err:
                    integration_issues.append(f"Step3全局话术加载失败: {err}")
                else:
                    cr_list = data.get("agent_canned_responses", [])
                    if isinstance(cr_list, list):
                        all_canned_responses.extend(cr_list)
                    target = agent_root / "01_agent_rules" / "agent_canned_responses.json"
                    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    assembled_files.append(str(target))
                    _append_log(f"Loaded global canned responses from step3: {len(cr_list)} items")

        if generate_agent_observations_enabled(sys_cfg):
            global_obs_file = step_extract_dir / "global_observations.json"
            if global_obs_file.exists():
                data, err = _load_json_file(global_obs_file)
                if err:
                    integration_issues.append(f"提取步骤全局observations加载失败: {err}")
                else:
                    target = agent_root / "01_agent_rules" / "agent_observations.json"
                    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    assembled_files.append(str(target))
                    _append_log(f"Loaded global observations from extraction step")
            else:
                step3_observations = step3_dir / "agent_observations.json"
                if step3_observations.exists():
                    data, err = _load_json_file(step3_observations)
                    if err:
                        integration_issues.append(f"Step3全局observation加载失败: {err}")
                    else:
                        target = agent_root / "01_agent_rules" / "agent_observations.json"
                        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                        assembled_files.append(str(target))
                        _append_log(f"Loaded global observations from step3")
        else:
            _append_log("parlant_output.generate_agent_observations=false，组装时跳过 agent_observations.json")

        if include_user_profiles:
            step4_profiles = step4_dir / "agent_user_profiles.json"
            if step4_profiles.exists():
                data, err = _load_json_file(step4_profiles)
                if err:
                    integration_issues.append(f"Step4用户画像加载失败: {err}")
                else:
                    target = agent_root / "00_agent_base" / "agent_user_profiles.json"
                    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    assembled_files.append(str(target))
            elif not is_step_enabled(run_cfg, 4):
                write_step4_skipped_outputs(
                    output_dir=step4_dir,
                    business_desc=str(context.get("business_desc") or ""),
                )
                target = agent_root / "00_agent_base" / "agent_user_profiles.json"
                data, err = _load_json_file(step4_dir / "agent_user_profiles.json")
                if not err and isinstance(data, dict):
                    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    assembled_files.append(str(target))
                    _append_log("Step4 skipped: stub user profiles copied to agent package")
            else:
                integration_issues.append(f"Step4用户画像文件不存在: {step4_profiles}")
        else:
            _append_log("parlant_output.generate_user_profiles=false，组装时跳过 agent_user_profiles.json")

        if legacy_elements_on:  # glossary 元素已下线：跳过术语库合并与写包
            # 加载并合并glossary（Step3主术语库 + Step5子分支术语库）
            step3_glossary_master = step3_dir / "step3_glossary_master.json"
            all_glossary_terms = []
            glossary_agent_id = f"{agent_name}_001"
            glossary_remark = "支撑当前业务流程与子流程生成的术语体系"
        
            if step3_glossary_master.exists():
                data, err = _load_json_file(step3_glossary_master)
                if err:
                    integration_issues.append(f"Step3术语库加载失败: {err}")
                else:
                    if isinstance(data, dict):
                        glossary_agent_id = data.get("agent_id", glossary_agent_id)
                        glossary_remark = data.get("remark", glossary_remark)
                        step3_terms = _ensure_list(data.get("terms", []))
                        all_glossary_terms.extend(step3_terms)
                        _append_log(f"Loaded {len(step3_terms)} terms from Step3 glossary")
            else:
                integration_issues.append(f"Step3术语库文件不存在: {step3_glossary_master}")
        
            # 收集 Step5 子分支术语（默认关闭，见 system_config.glossary.merge_step5_into_master）
            step5_glossary_terms = []
            if merge_step5_glossary_into_master(context=context) and step5_dir.exists():
                for glossary_file in step5_dir.rglob("step5_glossary_*.json"):
                    data, err = _load_json_file(glossary_file)
                    if err:
                        continue
                    if isinstance(data, dict) and not data.get("skipped"):
                        terms = _ensure_list(data.get("terms", []))
                        if terms:
                            step5_glossary_terms.extend(terms)
                            _append_log(f"Loaded {len(terms)} terms from {glossary_file.name}")
            elif step5_dir.exists():
                _append_log("Skipping Step5 branch glossary merge (glossary.merge_step5_into_master=false)")

            # 合并术语并去重（优先基于术语内容，避免跨步骤 term_id 不同导致重复）
            seen_term_ids = set()
            seen_content_keys = set()
            merged_terms = []
            for term in all_glossary_terms + step5_glossary_terms:
                if not isinstance(term, dict):
                    continue

                term_name = str(term.get("name", "")).strip()
                term_desc = str(term.get("description", "")).strip()
                name_key = _normalize_term_text(term_name)
                content_key = name_key or f"desc:{_normalize_term_text(term_desc)}"

                if content_key and content_key in seen_content_keys:
                    # 同内容术语：尽量合并同义词到首次出现项
                    for existing in merged_terms:
                        existing_name_key = _normalize_term_text(str(existing.get("name", "")))
                        if existing_name_key == name_key and name_key:
                            _merge_term_synonyms(existing, term)
                            break
                    continue

                term_id = str(term.get("term_id", "")).strip()
                if term_id and term_id in seen_term_ids:
                    continue

                if term_id:
                    seen_term_ids.add(term_id)
                else:
                    term["term_id"] = f"{_to_ascii_slug(agent_name, fallback='agent')}_term_{len(merged_terms) + 1:03d}"
                if content_key:
                    seen_content_keys.add(content_key)
                merged_terms.append(term)
        
            # 重新编号所有术语
            for i, term in enumerate(merged_terms, start=1):
                term["term_id"] = f"{_to_ascii_slug(agent_name, fallback='agent')}_term_{i:03d}"
        
            # 写入合并后的glossary
            merged_glossary = {
                "agent_id": glossary_agent_id,
                "remark": glossary_remark,
                "terms": merged_terms,
            }
            if not glossary_terms_match_business(
                merged_glossary,
                business_desc=str(context.get("business_desc") or ""),
                business_scenario=str(context.get("business_scenario") or ""),
                industry=str(context.get("industry") or ""),
            ):
                _append_log("Glossary domain guard: cross-domain terms detected, annotating warning")
                merged_glossary = coerce_glossary_for_business(
                    merged_glossary,
                    business_desc=str(context.get("business_desc") or ""),
                    business_scenario=str(context.get("business_scenario") or ""),
                    industry=str(context.get("industry") or ""),
                    use_case=str(context.get("use_case") or ""),
                    agent_id=glossary_agent_id,
                    language=primary_language,
                )
                merged_terms = _ensure_list(merged_glossary.get("terms"))
            (agent_root / "00_agent_base" / "glossary").mkdir(parents=True, exist_ok=True)
            merged_glossary = sanitize_glossary_payload_for_primary(
                merged_glossary if isinstance(merged_glossary, dict) else {},
                primary_language,
            )
            glossary_target = agent_root / "00_agent_base" / "glossary" / "glossary_master.json"
            glossary_target.write_text(
                json.dumps(normalize_glossary_master_payload(merged_glossary), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            assembled_files.append(str(glossary_target))
            _append_log(f"Merged glossary written with {len(merged_terms)} total terms")
        
        branch_journey_map: Dict[str, List[str]] = {}
        edge_journey_map: Dict[str, List[str]] = {}
        
        main_backbone = context.get("main_sop_backbone") if isinstance(context.get("main_sop_backbone"), dict) else None
        main_backbone_source = "context.main_sop_backbone" if main_backbone else ""
        if not main_backbone:
            main_backbone_candidates = [
                step1_dir / "main_sop_backbone.json",
                step1_dir / "step2_main_sop_backbone.json",
                step2_legacy_dir / "main_sop_backbone.json",
                step2_legacy_dir / "step2_main_sop_backbone.json",
                step3_dir / "step3_refined_main_sop.json",
            ]
            for candidate in main_backbone_candidates:
                if not candidate.exists():
                    continue
                loaded, err = _load_json_file(candidate)
                if err:
                    integration_issues.append(f"主SOP主干加载失败: {candidate}: {err}")
                    continue
                if isinstance(loaded, dict) and loaded.get("main_sop_nodes"):
                    main_backbone = loaded
                    main_backbone_source = str(candidate)
                    break
            if not main_backbone:
                integration_issues.append("主SOP主干不存在，跳过主Journey生成")
            else:
                _append_log(f"Loaded main backbone from: {main_backbone_source}")

        # 主 Journey 节点结构以 Step3 LLM 规划为准（接口3 规划优先）：
        # refined 节点数量合理（非空且不爆量）时直接作为 journey 结构，backbone 按 node_id 回填缺失字段；
        # 仅"特别不合理"（空或爆量）时退回 backbone 结构 + refined 语义补全。
        refined_main_file = step3_dir / "step3_refined_main_sop.json"
        if main_backbone and refined_main_file.exists():
            refined_data, refined_err = _load_json_file(refined_main_file)
            if refined_err:
                integration_issues.append(f"Step3精化主SOP加载失败: {refined_err}")
            elif isinstance(refined_data, dict):
                refined_nodes = [n for n in _ensure_list(refined_data.get("main_sop_nodes")) if isinstance(n, dict)]
                backbone_nodes = [n for n in _ensure_list(main_backbone.get("main_sop_nodes")) if isinstance(n, dict)]
                backbone_by_id = {
                    str(n.get("node_id") or "").strip(): n
                    for n in backbone_nodes
                    if str(n.get("node_id") or "").strip()
                }
                source_topology_locked = (
                    str(context.get("main_sop_source_mode") or "").strip().lower() == "hierarchy"
                    and len(backbone_by_id) == len(backbone_nodes)
                    and bool(backbone_nodes)
                )
                refined_ids = [str(n.get("node_id") or "").strip() for n in refined_nodes]
                source_ids = list(backbone_by_id)
                refined_changes_source_nodes = source_topology_locked and refined_ids != source_ids
                max_reasonable = max(12, len(backbone_nodes) * 2) if backbone_nodes else 12
                if refined_nodes and len(refined_nodes) <= max_reasonable and not refined_changes_source_nodes:
                    from ..utils.sop_hierarchy_semantics import (
                        preserve_confirmed_node_scripts,
                    )

                    adopted_nodes: List[dict] = []
                    for rnode in refined_nodes:
                        node = dict(rnode)
                        bnode = backbone_by_id.get(str(node.get("node_id") or "").strip()) or {}
                        for key in ("node_name", "node_key_info", "exit_condition", "instruction"):
                            if not str(node.get(key) or "").strip() and str(bnode.get(key) or "").strip():
                                node[key] = bnode.get(key)
                        # 规划出边：refined 优先；refined 为空时回填 backbone
                        planned = normalize_planned_transitions(node.get("transitions"))
                        if not planned:
                            planned = normalize_planned_transitions(bnode.get("transitions"))
                        if planned:
                            node["transitions"] = planned
                        adopted_nodes.append(
                            preserve_confirmed_node_scripts(node, bnode)
                        )
                    main_backbone["main_sop_nodes"] = adopted_nodes
                    logger.info(
                        "Step7 refined adoption: nodes={} key_info 非空={}",
                        len(adopted_nodes),
                        sum(1 for n in adopted_nodes if str(n.get("node_key_info") or "").strip()),
                    )
                    if len(adopted_nodes) != len(backbone_nodes):
                        _append_log(
                            f"Main journey structure adopted from Step3 planning: "
                            f"{len(adopted_nodes)} states (seed={len(backbone_nodes)})"
                        )
                else:
                    from ..utils.sop_hierarchy_semantics import (
                        preserve_confirmed_node_scripts,
                    )

                    if len(refined_nodes) > max_reasonable:
                        integration_issues.append(
                            f"Step3精化主SOP节点数异常({len(refined_nodes)}>{max_reasonable})，回退 backbone 结构"
                        )
                    refined_by_id = {
                        str(n.get("node_id") or "").strip(): n
                        for n in refined_nodes
                        if str(n.get("node_id") or "").strip()
                    }
                    merged_nodes: List[dict] = []
                    for node in backbone_nodes:
                        node_id = str(node.get("node_id") or "").strip()
                        refined_node = refined_by_id.get(node_id, {})
                        merged = dict(node)
                        if refined_node:
                            if refined_node.get("node_key_info") and not merged.get("node_key_info"):
                                merged["node_key_info"] = refined_node.get("node_key_info")
                            if refined_node.get("exit_condition"):
                                merged["exit_condition"] = refined_node.get("exit_condition")
                            if not merged.get("instruction") and refined_node.get("node_key_info"):
                                merged["instruction"] = refined_node.get("node_key_info")
                            if not source_topology_locked:
                                planned = normalize_planned_transitions(refined_node.get("transitions"))
                                if planned:
                                    merged["transitions"] = planned
                        merged_nodes.append(
                            preserve_confirmed_node_scripts(merged, node)
                        )
                    if merged_nodes:
                        main_backbone["main_sop_nodes"] = merged_nodes

        context_element_doc = load_context_element_blueprint(step3_dir)
        step3_agent_level_tools: List[dict] = []
        step3_agent_level_variables: List[dict] = []
        step3_agent_level_retrievers: List[dict] = []
        if isinstance(context_element_doc, dict):
            agent_level = context_element_doc.get("agent_level") if isinstance(context_element_doc.get("agent_level"), dict) else {}
            journey_level_tools = _extract_journey_level_context_elements(context_element_doc)
            journey_level_retrievers = _extract_journey_level_retrievers(context_element_doc)
            step3_agent_level_tools = _normalize_agent_level_tools(
                _ensure_list(agent_level.get("tools")) + journey_level_tools
            )
            step3_agent_level_variables = _normalize_agent_level_variables(
                _ensure_list(agent_level.get("variables"))
            )
            step3_agent_level_retrievers = _normalize_agent_level_retrievers(
                _ensure_list(agent_level.get("retrievers")) + journey_level_retrievers,
                primary_language=primary_language,
            )
            _append_log(
                f"Loaded Step3 context blueprint agent-level semantic: "
                f"tools={len(step3_agent_level_tools)}, variables={len(step3_agent_level_variables)}, "
                f"retrievers={len(step3_agent_level_retrievers)}"
            )
        
        local_semantic_variables: List[dict] = []
        if step5_dir.exists() and step5_enabled:
            backbone_nodes_for_ignore = _ensure_list((main_backbone or {}).get("main_sop_nodes"))
            backbone_ids_for_ignore = [
                str(n.get("node_id") or "").strip()
                for n in backbone_nodes_for_ignore
                if isinstance(n, dict) and str(n.get("node_id") or "").strip()
            ]
            terminal_ignore = backbone_ids_for_ignore[-1] if backbone_ids_for_ignore else ""
            ignored_branch_node_ids = {terminal_ignore} if terminal_ignore else set()
            step5_json_files = sorted([p for p in step5_dir.rglob("*.json") if p.is_file()])
            skipped_branch_node_ids = set()
            branch_sop_id_by_node: Dict[str, str] = {}
            for pre_src in step5_json_files:
                pre_name = pre_src.stem
                if not pre_name.startswith("step5_journeys_"):
                    continue
                pre_data, pre_err = _load_json_file(pre_src)
                if pre_err or not isinstance(pre_data, dict):
                    continue
                pre_key = pre_name.removeprefix("step5_journeys_") or "branch"
                if pre_data.get("skipped_by_model") is True or pre_data.get("skipped") is True:
                    skipped_branch_node_ids.add(pre_key)
                    continue
                if pre_data.get("sop_id"):
                    branch_sop_id_by_node[pre_key] = str(pre_data.get("sop_id"))
            for src in step5_json_files:
                data, err = _load_json_file(src)
                if err:
                    integration_issues.append(f"{src}: JSON无效: {err}")
                    continue
                name = src.stem
                if name.startswith("step5_journeys_"):
                    key = name.removeprefix("step5_journeys_") or "branch"
                    if key in ignored_branch_node_ids:
                        _append_log(f"Skipping branch journey for {key}: end-state child journey disabled")
                        continue
                    
                    # 检查是否被模型跳过，如果跳过则不创建分支目录
                    if data.get("skipped_by_model") is True or data.get("skipped") is True:
                        skip_reason = data.get("skip_reason", data.get("reason", "模型判断该节点不需要二级分支"))
                        _append_log(f"Skipping branch directory for {key}: {skip_reason}")
                        continue
                    
                    # 使用有意义的命名：节点名称+序号
                    node_name_for_dir = _to_ascii_slug(key, fallback="node")
                    
                    journey_name = f"branch_{node_name_for_dir}"
                    
                    if main_backbone and main_backbone.get("sop_id"):
                        data = _add_parent_link_to_journey(
                            data,
                            parent_sop_id=main_backbone.get("sop_id", f"{main_journey_name}_sop"),
                            parent_node_id=key,
                            is_edge_case=False,
                        )
                    
                    data = _fix_branch_sop_transitions(data)
                    
                    target = agent_root / "02_journeys" / journey_name / "sop.json"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    assembled_files.append(str(target))
                    
                    node_id = key
                    if node_id not in branch_journey_map:
                        branch_journey_map[node_id] = []
                    branch_journey_map[node_id].append(journey_name)
                    
                elif name.startswith("step5_guidelines_"):
                    key = name.removeprefix("step5_guidelines_") or "branch"
                    if key in ignored_branch_node_ids:
                        _append_log(f"Skipping guidelines file for {key}: end-state child journey disabled")
                        continue
                    if key in skipped_branch_node_ids:
                        _append_log(f"Skipping guidelines file for {key}: parent branch skipped")
                        continue
                    
                    # 检查是否被模型跳过，如果跳过则跳过处理
                    if data.get("skipped") is True:
                        _append_log(f"Skipping guidelines file for {key}: marked as skipped by model")
                        continue
                    
                    # 使用有意义的命名：节点名称+序号
                    node_name_for_dir = _to_ascii_slug(key, fallback="node")
                    
                    journey_name = f"branch_{node_name_for_dir}"
                    journey_dir = agent_root / "02_journeys" / journey_name
                    journey_dir.mkdir(parents=True, exist_ok=True)
                    
                    sop_crs = data.get("sop_canned_responses", [])
                    sop_gl = data.get("sop_scoped_guidelines", [])
                    sop_id = branch_sop_id_by_node.get(key) or data.get("sop_id", f"{journey_name}_sop")
                    local_obs: List[dict] = []
                    if generate_sop_observations:
                        obs_hint = step5_dir / f"sop_observations_{key}.json"
                        if obs_hint.exists():
                            obs_data, _obs_err = _load_json_file(obs_hint)
                            if isinstance(obs_data, dict):
                                local_obs = obs_data.get("sop_observations", []) or []
                    sop_gl, sop_crs, _ = _strengthen_journey_relations(
                        journey_name=journey_name,
                        sop_id=sop_id,
                        guidelines=sop_gl if isinstance(sop_gl, list) else [],
                        canned_responses=sop_crs if isinstance(sop_crs, list) else [],
                        observations=local_obs if isinstance(local_obs, list) else [],
                    )
                    sop_crs = _normalize_journey_canned_responses(
                        sop_crs if isinstance(sop_crs, list) else [],
                        sop_gl if isinstance(sop_gl, list) else [],
                    )
                    
                    guidelines_payload = normalize_sop_guidelines_payload(
                        {
                            "sop_id": sop_id,
                            "sop_title": data.get("sop_title", f"{journey_name} 二级分支 Journey"),
                            "remark": data.get("remark", "Step5 生成：二级分支局部 guidelines（sop_only）"),
                            "relation_scope": "journey_local",
                            "sop_scoped_guidelines": sop_gl,
                        }
                    )
                    target = journey_dir / "sop_guidelines.json"
                    target.write_text(json.dumps(guidelines_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                    assembled_files.append(str(target))
                    
                    extracted_canned_file = step_extract_dir / "local_canned_responses" / f"sop_canned_responses_{key}.json"
                    if extracted_canned_file.exists():
                        ext_data, ext_err = _load_json_file(extracted_canned_file)
                        if not ext_err and isinstance(ext_data, dict):
                            ext_crs = ext_data.get("sop_canned_responses", [])
                            if isinstance(ext_crs, list) and len(ext_crs) > 0:
                                _, ext_crs, _ = _strengthen_journey_relations(
                                    journey_name=journey_name,
                                    sop_id=sop_id,
                                    guidelines=sop_gl if isinstance(sop_gl, list) else [],
                                    canned_responses=ext_crs,
                                    observations=local_obs if isinstance(local_obs, list) else [],
                                )
                                ext_crs = _normalize_journey_canned_responses(
                                    ext_crs,
                                    sop_gl if isinstance(sop_gl, list) else [],
                                )
                                ext_data["relation_scope"] = "journey_local"
                                ext_data["sop_canned_responses"] = ext_crs
                                ext_data = _sanitize_canned_payload_texts(ext_data)
                                cr_target = journey_dir / "sop_canned_responses.json"
                                cr_target.write_text(json.dumps(ext_data, ensure_ascii=False, indent=2), encoding="utf-8")
                                assembled_files.append(str(cr_target))
                                _append_log(f"Loaded sop_canned_responses from extraction step: {cr_target} ({len(ext_crs)} items)")
                    elif isinstance(sop_crs, list) and len(sop_crs) > 0:
                        cr_payload = {
                            "sop_id": sop_id,
                            "sop_title": data.get("sop_title", f"{journey_name} 二级分支 Journey"),
                            "remark": f"{journey_name} SOP专属模板话术",
                            "relation_scope": "journey_local",
                            "sop_canned_responses": sop_crs,
                        }
                        cr_payload = _sanitize_canned_payload_texts(cr_payload)
                        cr_target = journey_dir / "sop_canned_responses.json"
                        cr_target.write_text(json.dumps(cr_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                        assembled_files.append(str(cr_target))
                        _append_log(f"Generated sop_canned_responses from step5: {cr_target} ({len(sop_crs)} items)")
                elif name.startswith("sop_observations_"):
                    if not generate_sop_observations:
                        _append_log(f"Skipping {name}: generate_sop_observations=false")
                        continue
                    key = name.removeprefix("sop_observations_") or "branch"
                    if key in ignored_branch_node_ids:
                        _append_log(f"Skipping observations file for {key}: end-state child journey disabled")
                        continue
                    if key in skipped_branch_node_ids:
                        _append_log(f"Skipping observations file for {key}: parent branch skipped")
                        continue
                    
                    # 检查是否被模型跳过，如果跳过则跳过处理
                    if isinstance(data, dict) and data.get("skipped") is True:
                        _append_log(f"Skipping observations file for {key}: marked as skipped by model")
                        continue
                    
                    # 使用有意义的命名：节点名称+序号
                    node_name_for_dir = _to_ascii_slug(key, fallback="node")
                    
                    journey_name = f"branch_{node_name_for_dir}"
                    journey_dir = agent_root / "02_journeys" / journey_name
                    
                    extracted_obs_file = step_extract_dir / "local_observations" / f"sop_observations_{key}.json"
                    if extracted_obs_file.exists():
                        ext_data, ext_err = _load_json_file(extracted_obs_file)
                        if not ext_err and isinstance(ext_data, dict):
                            if "sop_id" not in ext_data:
                                ext_data["sop_id"] = ext_data.get("sop_id", f"{journey_name}_sop")
                            ext_obs = ext_data.get("sop_observations", []) or []
                            actual_sop_id = branch_sop_id_by_node.get(key) or str(ext_data.get("sop_id") or f"{journey_name}_sop")
                            ext_data["sop_id"] = actual_sop_id
                            gl_file = journey_dir / "sop_guidelines.json"
                            gl_data, _gl_err = _load_json_file(gl_file)
                            gl_items = gl_data.get("sop_scoped_guidelines", []) if isinstance(gl_data, dict) else []
                            _, _, ext_obs = _strengthen_journey_relations(
                                journey_name=journey_name,
                                sop_id=actual_sop_id,
                                guidelines=gl_items if isinstance(gl_items, list) else [],
                                canned_responses=[],
                                observations=ext_obs if isinstance(ext_obs, list) else [],
                            )
                            ext_data["relation_scope"] = "journey_local"
                            ext_data["sop_observations"] = ext_obs
                            target = agent_root / "02_journeys" / journey_name / "sop_observations.json"
                            target.parent.mkdir(parents=True, exist_ok=True)
                            target.write_text(json.dumps(ext_data, ensure_ascii=False, indent=2), encoding="utf-8")
                            assembled_files.append(str(target))
                            _append_log(f"Loaded sop_observations from extraction step: {target}")
                    else:
                        obs_payload = data
                        if isinstance(data, dict):
                            if "sop_id" not in data:
                                obs_payload = {
                                    "sop_id": data.get("sop_id", f"{journey_name}_sop"),
                                    "sop_title": data.get("sop_title", f"{journey_name} 二级分支 Journey"),
                                    "sop_observations": data.get("sop_observations", []),
                                }
                            obs_payload["sop_id"] = branch_sop_id_by_node.get(key) or str(obs_payload.get("sop_id") or f"{journey_name}_sop")
                            gl_file = agent_root / "02_journeys" / journey_name / "sop_guidelines.json"
                            gl_data, _gl_err = _load_json_file(gl_file)
                            gl_items = gl_data.get("sop_scoped_guidelines", []) if isinstance(gl_data, dict) else []
                            _, _, obs_items = _strengthen_journey_relations(
                                journey_name=journey_name,
                                sop_id=str(obs_payload.get("sop_id") or f"{journey_name}_sop"),
                                guidelines=gl_items if isinstance(gl_items, list) else [],
                                canned_responses=[],
                                observations=(obs_payload.get("sop_observations", []) or []),
                            )
                            obs_payload["relation_scope"] = "journey_local"
                            obs_payload["sop_observations"] = obs_items
                        target = agent_root / "02_journeys" / journey_name / "sop_observations.json"
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(json.dumps(obs_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                        assembled_files.append(str(target))
                elif name.startswith("step5_tools_"):
                    if not legacy_elements_on:
                        _append_log(f"Skipping tools file {name}: Tools element retired")
                        continue
                    if data.get("skipped") is True:
                        _append_log(f"Skipping tools file {name}: marked as skipped")
                        continue
                    key = name.removeprefix("step5_tools_") or "tool"
                    if key in ignored_branch_node_ids:
                        _append_log(f"Skipping tools file for {key}: end-state child journey disabled")
                        continue
                    if key in skipped_branch_node_ids:
                        _append_log(f"Skipping tools file for {key}: parent branch skipped")
                        continue
                    
                    # 使用有意义的命名：节点名称+序号
                    node_name_for_dir = _to_ascii_slug(key, fallback="node")
                    
                    target = agent_root / "03_tools" / f"step5_{node_name_for_dir}" / "tool_meta.json"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    assembled_files.append(str(target))
                    for item in _ensure_list(data.get("variables")):
                        if isinstance(item, dict):
                            local = dict(item)
                            local.setdefault("source_node_id", key)
                            local.setdefault("source_journey", f"branch_{node_name_for_dir}")
                            local_semantic_variables.append(local)
                elif name.startswith("step5_glossary_"):
                    if not legacy_elements_on:
                        _append_log(f"Skipping glossary file {name}: glossary element retired")
                        continue
                    if not emit_step5_per_node_glossary_files(context=context):
                        _append_log(
                            f"Skipping glossary file {name}: glossary.emit_step5_per_node_files=false"
                        )
                        continue
                    if data.get("skipped") is True:
                        _append_log(f"Skipping glossary file {name}: marked as skipped")
                        continue
                    (agent_root / "00_agent_base" / "glossary").mkdir(parents=True, exist_ok=True)
                    key = name.removeprefix("step5_glossary_") or "branch"
                    if key in ignored_branch_node_ids:
                        _append_log(f"Skipping glossary file for {key}: end-state child journey disabled")
                        continue
                    if key in skipped_branch_node_ids:
                        _append_log(f"Skipping glossary file for {key}: parent branch skipped")
                        continue
                    
                    # 使用有意义的命名：节点名称+序号
                    node_name_for_dir = _to_ascii_slug(key, fallback="node")
                    
                    target = agent_root / "00_agent_base" / "glossary" / f"step5_{node_name_for_dir}.json"
                    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    assembled_files.append(str(target))
        elif step5_dir.exists() and not step5_enabled:
            _append_log("Step5 disabled by pipeline_steps; skip branch SOP assembly even if old step5 artifacts exist")
        else:
            integration_issues.append(f"Step5输出目录不存在: {step5_dir}")

        step3_json_files = sorted([p for p in step3_dir.rglob("*.json") if p.is_file()])

        for src in step3_json_files:
            data, err = _load_json_file(src)
            if err:
                integration_issues.append(f"{src}: JSON无效: {err}")
                continue

            name = src.stem
            if name in ("agent_guidelines", "step3_glossary_master"):
                continue
            if name.startswith("step3_journeys_"):
                # 新流程中 Step3 不再提供 branch/edge journey，避免旧产物污染 Step5/Step6 的结果。
                _append_log(f"Skip legacy Step3 journey artifact: {src.name}")
                continue
            elif name.startswith("step3_guidelines_"):
                journey_name = name.removeprefix("step3_guidelines_") or "journey"
                target = agent_root / "02_journeys" / journey_name / "sop_guidelines.json"
                target.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(data, dict) and "sop_scoped_guidelines" not in data:
                    if "guidelines" in data:
                        data = {
                            "sop_id": f"{journey_name}_sop_001",
                            "sop_scoped_guidelines": _ensure_list(data.get("guidelines")),
                        }
                elif isinstance(data, list):
                    data = {
                        "sop_id": f"{journey_name}_sop_001",
                        "sop_scoped_guidelines": _ensure_list(data),
                    }
                if isinstance(data, dict):
                    data = normalize_sop_guidelines_payload(data)
                target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                assembled_files.append(str(target))
            elif name.startswith("step3_tools_"):
                if not legacy_elements_on:
                    _append_log(f"Skip legacy Step3 tools artifact: {src.name}")
                    continue
                tool_name = name.removeprefix("step3_tools_") or "tool"
                target = agent_root / "03_tools" / tool_name / "tool_meta.json"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                assembled_files.append(str(target))
            elif name.startswith("step3_glossary_"):
                if not legacy_elements_on:
                    _append_log(f"Skip legacy Step3 glossary artifact: {src.name}")
                    continue
                (agent_root / "00_agent_base" / "glossary").mkdir(parents=True, exist_ok=True)
                glossary_name = name.removeprefix("step3_glossary_") or "glossary"
                target = agent_root / "00_agent_base" / "glossary" / f"{glossary_name}.json"
                target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                assembled_files.append(str(target))
        if step6_dir.exists() and step6_enabled:
            step6_sops_file = step6_dir / "step6_edge_case_sops.json"
            if step6_sops_file.exists():
                edge_sops, err = _load_json_file(step6_sops_file)
                if err:
                    integration_issues.append(f"Step6边缘场景加载失败: {err}")
                elif isinstance(edge_sops, list):
                    for idx, sop in enumerate(edge_sops):
                        if not isinstance(sop, dict):
                            continue
                        sop_id = str(sop.get("sop_id") or f"edge_journey_{idx + 1}")
                        journey_name = re.sub(r"[^a-zA-Z0-9_\-]+", "_", sop_id).strip("_") or "edge_journey"

                        parent_node_id = sop.get("parent_node_id", "")
                        if main_backbone and main_backbone.get("sop_id"):
                            sop = _add_parent_link_to_journey(
                                sop,
                                parent_sop_id=main_backbone.get("sop_id", f"{main_journey_name}_sop"),
                                parent_node_id=parent_node_id,
                                is_edge_case=True,
                            )

                        sop = _fix_branch_sop_transitions(sop)

                        target = agent_root / "02_journeys" / journey_name / "sop.json"
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(json.dumps(sop, ensure_ascii=False, indent=2), encoding="utf-8")
                        assembled_files.append(str(target))

                        if parent_node_id:
                            if parent_node_id not in edge_journey_map:
                                edge_journey_map[parent_node_id] = []
                            edge_journey_map[parent_node_id].append(journey_name)
        elif step6_dir.exists() and not step6_enabled:
            _append_log("Step6 disabled by pipeline_steps; skip edge SOP assembly even if old step6 artifacts exist")

        # 第二次关联修正：在所有 branch/edge 文件落盘后统一回填，确保链路不被中间步骤打断。
        journeys_root = agent_root / "02_journeys"
        relation_overview_items: List[Dict[str, Any]] = []
        if child_pipeline_enabled and journeys_root.exists():
            for journey_dir in [p for p in journeys_root.iterdir() if p.is_dir()]:
                g_file = journey_dir / "sop_guidelines.json"
                o_file = journey_dir / "sop_observations.json"
                c_file = journey_dir / "sop_canned_responses.json"
                s_file = journey_dir / "sop.json"
                g_data, _ = _load_json_file(g_file)
                o_data, _ = _load_json_file(o_file)
                c_data, _ = _load_json_file(c_file)
                s_data, _ = _load_json_file(s_file)
                if not isinstance(g_data, dict):
                    continue
                gl_items = g_data.get("sop_scoped_guidelines", []) or []
                obs_items = (o_data.get("sop_observations", []) if isinstance(o_data, dict) else []) or []
                cr_items = (c_data.get("sop_canned_responses", []) if isinstance(c_data, dict) else []) or []
                sop_id = str(
                    (s_data.get("sop_id") if isinstance(s_data, dict) else "")
                    or g_data.get("sop_id")
                    or f"{journey_dir.name}_sop"
                )
                gl_items, cr_items, obs_items = _strengthen_journey_relations(
                    journey_name=journey_dir.name,
                    sop_id=sop_id,
                    guidelines=gl_items if isinstance(gl_items, list) else [],
                    canned_responses=cr_items if isinstance(cr_items, list) else [],
                    observations=obs_items if isinstance(obs_items, list) else [],
                )
                cr_items = _normalize_journey_canned_responses(
                    cr_items if isinstance(cr_items, list) else [],
                    gl_items if isinstance(gl_items, list) else [],
                )
                g_data["sop_scoped_guidelines"] = gl_items
                g_data = normalize_sop_guidelines_payload(g_data)
                g_file.write_text(json.dumps(g_data, ensure_ascii=False, indent=2), encoding="utf-8")
                if generate_sop_observations and isinstance(o_data, dict) and o_file.exists():
                    o_data["sop_observations"] = obs_items
                    o_file.write_text(json.dumps(o_data, ensure_ascii=False, indent=2), encoding="utf-8")
                if isinstance(c_data, dict) and c_file.exists():
                    c_data["sop_canned_responses"] = cr_items
                    c_data = _sanitize_canned_payload_texts(c_data)
                    c_file.write_text(json.dumps(c_data, ensure_ascii=False, indent=2), encoding="utf-8")

                # 关系图摘要：输出每个 journey 的可追踪链路快照，供人工审阅和回归对比。
                relation_summary = _build_journey_relation_summary(
                    journey_name=journey_dir.name,
                    sop_id=sop_id,
                    guidelines=gl_items if isinstance(gl_items, list) else [],
                    observations=obs_items if isinstance(obs_items, list) else [],
                    canned_responses=cr_items if isinstance(cr_items, list) else [],
                )
                relation_summary_file = journey_dir / "relation_summary.json"
                relation_summary_file.write_text(
                    json.dumps(relation_summary, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                assembled_files.append(str(relation_summary_file))
                relation_overview_items.append(relation_summary)

        if relation_overview_items:
            overview_counts = {
                "journey_count": len(relation_overview_items),
                "guidelines": sum(int((x.get("counts") or {}).get("guidelines", 0) or 0) for x in relation_overview_items),
                "observations": sum(int((x.get("counts") or {}).get("observations", 0) or 0) for x in relation_overview_items),
                "canned_responses": sum(int((x.get("counts") or {}).get("canned_responses", 0) or 0) for x in relation_overview_items),
                "guideline_with_observation_links": sum(
                    int((x.get("counts") or {}).get("guideline_with_observation_links", 0) or 0)
                    for x in relation_overview_items
                ),
                "guideline_with_response_links": sum(
                    int((x.get("counts") or {}).get("guideline_with_response_links", 0) or 0)
                    for x in relation_overview_items
                ),
            }
            overview_payload = {
                "generated_at": datetime.now().isoformat(),
                "summary": overview_counts,
                "journeys": relation_overview_items,
            }
            overview_file = agent_root / "00_agent_base" / "relation_overview.json"
            overview_file.parent.mkdir(parents=True, exist_ok=True)
            overview_file.write_text(json.dumps(overview_payload, ensure_ascii=False, indent=2), encoding="utf-8")
            assembled_files.append(str(overview_file))

        sys_cfg = (context.get("config") or {}) if isinstance(context.get("config"), dict) else {}
        bp_doc_for_main_sop = (
            load_child_journey_blueprint(step3_dir) if child_pipeline_enabled else {}
        )
        main_sop_file: Optional[Path] = None

        if main_backbone:
            allocator_cfg = (sys_cfg.get("main_sop_child_allocator", {}) or {})
            node_ids_for_allocator = [
                str(n.get("node_id") or "").strip()
                for n in _ensure_list(main_backbone.get("main_sop_nodes"))
                if isinstance(n, dict) and str(n.get("node_id") or "").strip()
            ]
            if child_pipeline_enabled:
                end_state_id_for_allocator = node_ids_for_allocator[-1] if node_ids_for_allocator else ""
                if bool(allocator_cfg.get("enabled", False)):
                    _append_log(
                        "main_sop_child_allocator.enabled is true but Step7 uses assembly-only mapping; "
                        "LLM remapping is ignored. Set enabled: false in system_config."
                    )
                new_branch_map, new_edge_map, allocator_meta = finalize_child_journey_maps_for_assembly(
                    node_ids=node_ids_for_allocator,
                    branch_map=branch_journey_map,
                    edge_map=edge_journey_map,
                    end_state_id=end_state_id_for_allocator or (node_ids_for_allocator[-1] if node_ids_for_allocator else ""),
                )
                branch_journey_map = new_branch_map
                edge_journey_map = new_edge_map
                _append_log(
                    "Main SOP child journey maps (assembly-only): "
                    + json.dumps(allocator_meta, ensure_ascii=False)
                )
                _append_archive("main_sop_child_journey_assembly", allocator_meta)
            else:
                branch_journey_map = {}
                edge_journey_map = {}

            biz_desc_merged = dedupe_business_text(
                str(context.get("business_desc") or ""),
                str(context.get("business_scenario") or ""),
            )
            primary_lang = str(context.get("primary_language") or "zh-CN")
            clar_items: List[dict] = []
            ca_raw = context.get("clarification_answers")
            if isinstance(ca_raw, dict):
                if isinstance(ca_raw.get("questions"), list):
                    clar_items = [x for x in ca_raw["questions"] if isinstance(x, dict)]
                else:
                    clar_items = [
                        {"question": str(k), "answer": str(v)}
                        for k, v in ca_raw.items()
                        if k != "questions" and k != "business_desc"
                    ]
            elif isinstance(ca_raw, list):
                clar_items = [x for x in ca_raw if isinstance(x, dict)]
            clar_hints = build_clarification_node_hints(clar_items)

            main_journey_sop = _build_main_journey_sop(
                main_backbone,
                main_journey_name,
                branch_journey_map,
                edge_journey_map,
                business_desc=biz_desc_merged,
                business_scenario=str(context.get("business_scenario") or ""),
                primary_language=primary_lang,
                structure_mode=str(context.get("main_sop_source_mode") or "auto"),
            )

            fast_path = bool(context.get("question_confirm_fast_path"))
            quality_pkg = is_question_confirm_quality_path(context)
            enrich_cfg = (sys_cfg.get("main_sop_semantic_enricher", {}) or {})
            if (bool(enrich_cfg.get("enabled", True)) or quality_pkg) and not fast_path:
                main_journey_sop, enrich_meta = enrich_main_sop_business_semantics(
                    main_journey_sop,
                    main_backbone=main_backbone,
                    business_desc=biz_desc_merged,
                    business_scenario=str(context.get("business_scenario") or ""),
                    primary_language=primary_lang,
                    clarification_hints=clar_hints,
                )
                _append_log("Main SOP semantic enricher: " + json.dumps(enrich_meta, ensure_ascii=False))
                _append_archive("main_sop_semantic_enricher", enrich_meta)

            main_journey_sop = _align_main_sop_business_transitions(main_journey_sop)
            coherent_ok, coherence_issues = detect_main_transition_coherence_issues(main_journey_sop)
            if not coherent_ok:
                main_journey_sop, coherence_patches = repair_main_transition_coherence(main_journey_sop)
                _append_log(
                    "Main SOP transition coherence repair (pre-rewriter): "
                    + json.dumps(
                        {"issues": coherence_issues[:10], "patches": coherence_patches},
                        ensure_ascii=False,
                    )
                )
                _append_archive(
                    "main_sop_transition_coherence_pre_rewriter",
                    {"issues": coherence_issues, "patches": coherence_patches},
                )
            main_journey_sop, pre_sanitize_patches = sanitize_main_sop_state_fields(main_journey_sop)
            if pre_sanitize_patches:
                _append_log(
                    "Main SOP pre-rewriter sanitize: "
                    + json.dumps(pre_sanitize_patches[:20], ensure_ascii=False)
                )
                _append_archive("main_sop_pre_sanitize", {"patches": pre_sanitize_patches})

            main_sop_rewriter_cfg = (sys_cfg.get("main_sop_rewriter", {}) or {})
            main_sop_gate_cfg = (sys_cfg.get("main_sop_quality_gate", {}) or {})
            # 有格式层级 / inline_flow / named_flat 拓扑已锁定：跳过 rewriter
            rewriter_enabled = (
                bool(main_sop_rewriter_cfg.get("enabled", False))
                and not fast_path
                and not bool(context.get("main_sop_hierarchy_mode"))
                and not bool(context.get("main_sop_inline_flow_mode"))
                and not bool(context.get("main_sop_named_flat_lock"))
            )
            if bool(context.get("main_sop_hierarchy_mode")):
                _append_log("Main SOP rewriter skipped: hierarchy topology mode")
            if bool(context.get("main_sop_inline_flow_mode")):
                _append_log("Main SOP rewriter skipped: inline_flow source topology mode")
            if bool(context.get("main_sop_named_flat_lock")):
                _append_log("Main SOP rewriter skipped: named_flat lock")
            gate_enabled = bool(main_sop_gate_cfg.get("enabled", True))
            gate_threshold = int(main_sop_gate_cfg.get("threshold", 85))
            rewriter_max_retry = int(main_sop_rewriter_cfg.get("max_retry", 2))
            preserve_state_name = bool(main_sop_rewriter_cfg.get("preserve_state_name", False))
            min_cjk_ratio = float(main_sop_rewriter_cfg.get("min_cjk_ratio", 0.6))
            min_cjk_ratio_enforce = str(main_sop_rewriter_cfg.get("min_cjk_ratio_enforce", "observe"))
            on_failure = str(main_sop_rewriter_cfg.get("on_failure", "keep_input"))

            # These inputs are also consumed by the final shared Step8/Step9
            # preflight.  Load them even when the optional business rewriter is
            # disabled, which is the normal API3 configuration.
            _sop_text_for_fidelity = str(
                context.get("raw_main_sop_text")
                or context.get("source_main_sop_markdown")
                or context.get("main_sop_markdown")
                or context.get("sop")
                or ""
            )
            _grounding_text_for_fidelity = clarification_answers_text(
                context.get("clarification_answers")
            )
            _semantic_map_for_fidelity: Dict[str, Any] = {}
            try:
                _rm_obj_fid = repair_json(
                    (step3_dir / "step3_refined_main_sop.json").read_text(
                        encoding="utf-8"
                    ),
                    return_objects=True,
                )
                if isinstance(_rm_obj_fid, dict) and isinstance(
                    _rm_obj_fid.get("sop_semantic_map"), dict
                ):
                    _semantic_map_for_fidelity = _rm_obj_fid["sop_semantic_map"]
            except Exception:
                pass

            if rewriter_enabled:
                # SOP 原文供重写器保真校验（B5/B7/B8/C3 重试反馈）；多级兜底防止环静默失效
                _sop_text_for_fidelity = str(
                    context.get("source_main_sop_markdown")
                    or context.get("raw_main_sop_text")
                    or ""
                )
                for _source_name in ("main_sop.source.md", "main_sop.md"):
                    if _sop_text_for_fidelity.strip():
                        break
                    _main_sop_md = step1_dir / _source_name
                    if _main_sop_md.exists():
                        try:
                            _sop_text_for_fidelity = _main_sop_md.read_text(encoding="utf-8")
                        except Exception:
                            _sop_text_for_fidelity = ""
                if not _sop_text_for_fidelity.strip():
                    _step1_result = step1_dir / "result.json"
                    if _step1_result.exists():
                        try:
                            _r1 = json.loads(_step1_result.read_text(encoding="utf-8"))
                            if isinstance(_r1, dict):
                                _sop_text_for_fidelity = str(
                                    _r1.get("main_sop_markdown")
                                    or _r1.get("sop_markdown")
                                    or _r1.get("sop")
                                    or ""
                                )
                        except Exception:
                            pass
                if not _sop_text_for_fidelity.strip():
                    logger.warning(
                        "Main SOP rewriter fidelity loop disabled: no SOP source text found under step1_dir"
                    )
                # 反虚构对照语料扩展：澄清答案（questions）属合法输入出处（§24 A1）
                _grounding_text_for_fidelity = clarification_answers_text(
                    context.get("clarification_answers")
                )
                # §24 B3：instruction_points 完备性纳入重写反馈环（来自 step3 语义分层产物）
                _semantic_map_for_fidelity: Dict[str, Any] = {}
                try:
                    _rm_obj_fid = repair_json(
                        (step3_dir / "step3_refined_main_sop.json").read_text(encoding="utf-8"),
                        return_objects=True,
                    )
                    if isinstance(_rm_obj_fid, dict) and isinstance(_rm_obj_fid.get("sop_semantic_map"), dict):
                        _semantic_map_for_fidelity = _rm_obj_fid["sop_semantic_map"]
                except Exception:
                    pass
                _rewriter_baseline = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                rewritten_sop, rewrite_meta = await rewrite_main_sop_business_readable(
                    main_sop=main_journey_sop,
                    orchestrator=orchestrator,
                    business_desc=biz_desc_merged,
                    business_scenario=str(context.get("business_scenario") or ""),
                    primary_language=primary_lang,
                    max_retry=rewriter_max_retry,
                    sop_text=_sop_text_for_fidelity,
                    grounding_text=_grounding_text_for_fidelity,
                    semantic_map=_semantic_map_for_fidelity or None,
                    preserve_state_name=preserve_state_name,
                    min_cjk_ratio=min_cjk_ratio,
                    min_cjk_ratio_enforce=min_cjk_ratio_enforce,
                    on_failure=on_failure,
                )
                main_journey_sop = rewritten_sop
                # Flat-only：允许润色文案，禁止无契约证据改 target_state_id。
                # Hierarchy 已在上方 skip rewriter，不会进入本分支。
                _is_flat_source = (
                    str(context.get("main_sop_source_mode") or "").strip().lower() == "flat"
                    or (
                        not bool(context.get("main_sop_hierarchy_mode"))
                        and str(context.get("main_sop_parse_mode") or "").strip().lower()
                        == "flat"
                    )
                )
                if _is_flat_source and isinstance(main_journey_sop, dict):
                    _evidence_edges: set[tuple[str, str]] = set()
                    _manifest = (
                        context.get("sop_requirement_manifest")
                        if isinstance(context.get("sop_requirement_manifest"), dict)
                        else {}
                    )
                    for _req in (_manifest.get("requirements") or []):
                        if not isinstance(_req, dict) or _req.get("type") != "branch":
                            continue
                        if str(_req.get("enforcement") or "") != "block":
                            continue
                        _from_id = str(_req.get("from_node_id") or "").strip()
                        _to_id = str(_req.get("expected_target_node_id") or "").strip()
                        if _from_id and _to_id:
                            _evidence_edges.add((_from_id, _to_id))
                    main_journey_sop, _flat_lock_patches = lock_flat_transition_targets(
                        _rewriter_baseline,
                        main_journey_sop,
                        evidence_edges=_evidence_edges,
                    )
                    if _flat_lock_patches:
                        rewrite_meta = {
                            **(rewrite_meta if isinstance(rewrite_meta, dict) else {}),
                            "flat_target_lock_patches": _flat_lock_patches[:40],
                        }
                        _append_log(
                            "Main SOP flat target lock: "
                            + json.dumps(_flat_lock_patches[:20], ensure_ascii=False)
                        )
                _append_log(
                    "Main SOP rewriter applied: "
                    + json.dumps(rewrite_meta, ensure_ascii=False)
                )
                _append_archive("main_sop_rewriter", rewrite_meta)
                # §24 D：声明分支确定性补边兜底（重写器 LLM 未修完 B5/C3 时的结构防线；
                # 只补 SOP/exit 声明的分支，condition 取自声明触发原句，非内容发明）
                if isinstance(main_journey_sop, dict) and str(_sop_text_for_fidelity or "").strip():
                    try:
                        main_journey_sop, _branch_patches = patch_main_sop_declared_branch_edges(
                            main_journey_sop, _sop_text_for_fidelity
                        )
                        if _branch_patches:
                            _append_log(
                                "Main SOP declared-branch edge patch: "
                                + json.dumps(_branch_patches, ensure_ascii=False)
                            )
                            _append_archive("main_sop_declared_branch_patch", {"patches": _branch_patches})
                    except Exception as _bp_err:
                        logger.warning(f"Main SOP declared-branch edge patch failed: {_bp_err}")
                # §24 E：无出处数字参数确定性对账（C5 类杜撰值→语料声明参数，可溯源替换；
                # 无可靠对应句时保留原样交由 step8 判红）
                if isinstance(main_journey_sop, dict) and str(_sop_text_for_fidelity or "").strip():
                    try:
                        main_journey_sop, _param_patches = reconcile_invented_numeric_params(
                            main_journey_sop,
                            _sop_text_for_fidelity,
                            _grounding_text_for_fidelity,
                        )
                        if _param_patches:
                            _append_log(
                                "Main SOP numeric param reconcile: "
                                + json.dumps(_param_patches, ensure_ascii=False)
                            )
                            _append_archive("main_sop_param_reconcile", {"patches": _param_patches})
                    except Exception as _pr_err:
                        logger.warning(f"Main SOP numeric param reconcile failed: {_pr_err}")
                    # §24 F：对账无源的杜撰参数语法安全删除（守卫不过则留给 step8 判红）
                    try:
                        main_journey_sop, _scrub_patches = scrub_unsourced_numeric_params(
                            main_journey_sop,
                            _sop_text_for_fidelity,
                            _grounding_text_for_fidelity,
                        )
                        if _scrub_patches:
                            _append_log(
                                "Main SOP numeric param scrub: "
                                + json.dumps(_scrub_patches, ensure_ascii=False)
                            )
                            _append_archive("main_sop_param_scrub", {"patches": _scrub_patches})
                    except Exception as _ps_err:
                        logger.warning(f"Main SOP numeric param scrub failed: {_ps_err}")
                    # §24 G：B3 信息点缺口定向 LLM 补全；锁定拓扑跳过，避免改写已冻结 instruction
                    _locked_graph = bool(
                        context.get("main_sop_hierarchy_mode")
                        or context.get("main_sop_inline_flow_mode")
                        or context.get("main_sop_named_flat_lock")
                    )
                    if (
                        isinstance(_semantic_map_for_fidelity, dict)
                        and _semantic_map_for_fidelity
                        and not _locked_graph
                    ):
                        try:
                            _filled = await fill_missing_instruction_points_via_llm(
                                sop=main_journey_sop,
                                semantic_map=_semantic_map_for_fidelity,
                                orchestrator=orchestrator,
                                business_desc=biz_desc_merged,
                                primary_language=primary_lang,
                            )
                            if _filled:
                                _append_log(f"Main SOP instruction point fill: fixed={_filled}")
                                _append_archive("main_sop_instruction_point_fill", {"fixed": _filled})
                        except Exception as _pf_err:
                            logger.warning(f"Main SOP instruction point fill failed: {_pf_err}")

            # §24 A3：缺陷 instruction 补全兜底（重写器 keep_input 或残留截断时的句子级修复）
            if isinstance(main_journey_sop, dict):
                _completed = await complete_defective_instructions_via_llm(
                    sop=main_journey_sop,
                    orchestrator=orchestrator,
                    business_desc=biz_desc_merged,
                    primary_language=primary_lang,
                )
                if _completed:
                    _append_log(f"Main SOP instruction completion fallback: fixed={_completed}")
                    _append_archive("main_sop_instruction_completion", {"fixed": _completed})

            # §24 C：空 instruction 确定性兜底（LLM 补全失败/不可用时的最后防线——空字段不外发）
            if isinstance(main_journey_sop, dict):
                _empty_backstop: List[str] = []
                for _st in [x for x in (main_journey_sop.get("sop_states") or []) if isinstance(x, dict)]:
                    if len(str(_st.get("instruction") or "").strip()) >= 10:
                        continue
                    _kinfo = _st.get("node_key_info")
                    _ktext = (
                        _kinfo.strip()
                        if isinstance(_kinfo, str)
                        else "；".join(str(x).strip() for x in _kinfo if str(x).strip())
                        if isinstance(_kinfo, list)
                        else ""
                    )
                    _sname = str(_st.get("state_name") or "").strip()
                    if _ktext:
                        _st["instruction"] = f"本节点需完成：{_ktext[:120]}。"
                    elif _sname:
                        _st["instruction"] = f"本节点需按业务要求完成「{_sname}」环节的全部规定动作。"
                    else:
                        continue
                    _empty_backstop.append(str(_st.get("state_id") or ""))
                if _empty_backstop:
                    _append_log(
                        "Main SOP empty-instruction deterministic backstop: "
                        + json.dumps(_empty_backstop, ensure_ascii=False)
                    )

            main_journey_sop, post_rewrite_sanitize = sanitize_main_sop_state_fields(main_journey_sop)
            if post_rewrite_sanitize:
                _append_log(
                    "Main SOP post-rewriter sanitize: "
                    + json.dumps(post_rewrite_sanitize[:20], ensure_ascii=False)
                )
                _append_archive("main_sop_post_rewrite_sanitize", {"patches": post_rewrite_sanitize})

            main_instr_policy = resolve_main_instruction_policy(
                {**(sys_cfg.get("main_sop_rewriter") or {}), **(sys_cfg.get("pipeline") or {})}
            )
            if (main_instr_policy.get("enabled") or quality_pkg) and isinstance(main_journey_sop, dict):
                states = [x for x in (main_journey_sop.get("sop_states") or []) if isinstance(x, dict)]
                polished_states, instr_patches = polish_main_sop_states(states, policy=main_instr_policy)
                if instr_patches:
                    main_journey_sop = dict(main_journey_sop)
                    main_journey_sop["sop_states"] = polished_states
                    _append_log(
                        "Main SOP instruction slim: "
                        + json.dumps(instr_patches[:20], ensure_ascii=False)
                    )
                    _append_archive("main_sop_instruction_slim", {"patches": instr_patches})

            description_policy = resolve_main_state_description_policy(sys_cfg)
            if description_policy.get("enabled") and isinstance(main_journey_sop, dict):
                main_journey_sop, description_patches = build_main_state_descriptions(
                    main_journey_sop,
                    policy=description_policy,
                    primary_language=primary_lang,
                )
                if description_patches:
                    _append_log(
                        "Main SOP state descriptions: "
                        + json.dumps(description_patches[:20], ensure_ascii=False)
                    )
                    _append_archive(
                        "main_sop_state_descriptions", {"patches": description_patches}
                    )

            if gate_enabled:
                gate_result = validate_main_sop_quality(main_journey_sop, threshold=gate_threshold)
                _append_log(
                    "Main SOP quality gate result: "
                    + json.dumps(
                        {
                            "passed": gate_result.get("passed"),
                            "score": gate_result.get("score"),
                            "threshold": gate_result.get("threshold"),
                            "issues_count": len(gate_result.get("issues") or []),
                        },
                        ensure_ascii=False,
                    )
                )
                _append_archive("main_sop_quality_gate", gate_result)
                if not gate_result.get("passed", False):
                    for item in gate_result.get("issues") or []:
                        _append_log(
                            "MainSOPGate[{rule}] {msg} (observe only, does not alter sop)".format(
                                rule=str(item.get("rule_id") or "unknown"),
                                msg=str(item.get("message") or "").strip(),
                            )
                        )

            activation_cfg = dict((sys_cfg.get("main_journey_activation", {}) or {}))
            if quality_pkg:
                activation_cfg.setdefault("enabled", True)
                # 优先复用 Step3/已有 DR；无缓存时 fetch 内会降级 fresh
                _dr_mode = str(activation_cfg.get("use_deep_research") or "reuse_step3").strip().lower()
                if _dr_mode in ("off", "false", "0", "no"):
                    activation_cfg["use_deep_research"] = "off"
                else:
                    activation_cfg["use_deep_research"] = (
                        _dr_mode if _dr_mode in ("reuse_step3", "step3", "reuse", "reuse_step5", "step5", "fresh")
                        else "reuse_step3"
                    )
            activation_condition = ""
            activation_examples: List[str] = []
            activation_description_examples: List[str] = []
            activation_meta: Dict[str, Any] = {}
            # §24 B1：journey_triggers 种子注入激活条件 LLM（触发语义与规划层一致，如来流方向不得写反）
            _journey_triggers_for_activation: List[Any] = []
            try:
                _rm_obj_act = repair_json(
                    (step3_dir / "step3_refined_main_sop.json").read_text(encoding="utf-8"),
                    return_objects=True,
                )
                if isinstance(_rm_obj_act, dict):
                    _rm_map_act = _rm_obj_act.get("semantic_routing_map")
                    if isinstance(_rm_map_act, dict) and isinstance(_rm_map_act.get("journey_triggers"), list):
                        _journey_triggers_for_activation = _rm_map_act["journey_triggers"]
            except Exception:
                pass
            if bool(activation_cfg.get("enabled", True)) and not fast_path:
                activation_result = await build_main_journey_activation(
                    journey=main_journey_sop,
                    orchestrator=orchestrator,
                    business_desc=biz_desc_merged,
                    business_scenario=str(context.get("business_scenario") or ""),
                    global_objective=str(context.get("global_objective") or ""),
                    core_goal=str(context.get("core_goal") or ""),
                    primary_language=primary_lang,
                    clarification_items=clar_items,
                    journey_triggers=_journey_triggers_for_activation,
                    context=context,
                    cfg=activation_cfg,
                )
                activation_condition = str(
                    activation_result.get("activation_condition") or ""
                ).strip()
                activation_examples = [
                    str(x).strip()
                    for x in (activation_result.get("trigger_examples") or [])
                    if str(x).strip()
                ]
                activation_description_examples = [
                    str(x).strip()
                    for x in (activation_result.get("description_examples") or [])
                    if str(x).strip()
                ]
                activation_meta = dict(activation_result.get("meta") or {})
                if (
                    quality_pkg
                    and activation_cfg.get("use_llm", True)
                    and activation_meta.get("fallback")
                ):
                    raise RuntimeError(
                        "[question_confirm_quality] 主 journey 激活条件退化为 rule_fallback: "
                        + json.dumps(activation_meta.get("errors") or [], ensure_ascii=False)
                    )
                _append_log(
                    "Main journey activation: "
                    + json.dumps(activation_meta, ensure_ascii=False)
                )
                _append_archive("main_journey_activation", activation_meta)

            _finalize_main_journey_parlant_shape(
                journey=main_journey_sop,
                business_desc=biz_desc_merged,
                business_scenario=str(context.get("business_scenario") or ""),
                global_objective=str(context.get("global_objective") or ""),
                core_goal=str(context.get("core_goal") or ""),
                main_journey_name=main_journey_name,
                primary_language=primary_lang,
                activation_condition=activation_condition,
                activation_examples=activation_examples or None,
                activation_description_examples=(
                    activation_description_examples or None
                ),
            )
            if child_pipeline_enabled:
                main_journey_sop = _apply_blueprint_main_sop_controls(
                    main_sop=main_journey_sop,
                    blueprint_doc=bp_doc_for_main_sop,
                    branch_journey_map=branch_journey_map,
                    edge_journey_map=edge_journey_map,
                )
            else:
                main_journey_sop = _strip_child_journeys_from_main_sop(main_journey_sop)
            main_journey_sop = _align_main_sop_business_transitions(main_journey_sop)
            coherent_ok, coherence_issues = detect_main_transition_coherence_issues(main_journey_sop)
            if not coherent_ok:
                main_journey_sop, coherence_patches = repair_main_transition_coherence(main_journey_sop)
                _append_log(
                    "Main SOP transition coherence repair (post-shape): "
                    + json.dumps(
                        {"issues": coherence_issues[:10], "patches": coherence_patches},
                        ensure_ascii=False,
                    )
                )
                _append_archive(
                    "main_sop_transition_coherence_post_shape",
                    {"issues": coherence_issues, "patches": coherence_patches},
                )

            if child_pipeline_enabled:
                authority_cfg = (sys_cfg.get("main_child_journey_trigger_authority", {}) or {})
                main_journey_sop, child_trigger_meta = apply_main_child_triggers_from_blueprint(
                    main_journey_sop,
                    bp_doc_for_main_sop,
                    authority_cfg=authority_cfg,
                )
                main_journey_sop, trigger_lang_meta = ensure_main_child_journey_triggers_language(
                    main_journey_sop,
                    bp_doc_for_main_sop,
                    primary_language=primary_language,
                )
                if int(trigger_lang_meta.get("rewritten") or 0) > 0:
                    _append_log(
                        "Main child_journeys triggers rewritten to zh-CN: "
                        + json.dumps(trigger_lang_meta, ensure_ascii=False)
                    )
                _append_log(
                    "Main child_journeys triggers from blueprint (main authority): "
                    + json.dumps(
                        {
                            "applied_count": child_trigger_meta.get("applied_count"),
                            "missing_count": child_trigger_meta.get("missing_count"),
                            "coerced_single_count": child_trigger_meta.get("coerced_single_count"),
                        },
                        ensure_ascii=False,
                    )
                )
                _append_archive("main_child_trigger_blueprint", child_trigger_meta)
            else:
                main_journey_sop = _strip_child_journeys_from_main_sop(main_journey_sop)
            sync_cfg = (sys_cfg.get("main_child_journey_trigger_sync", {}) or {})
            if bool(sync_cfg.get("enabled", False)):
                _append_log(
                    "main_child_journey_trigger_sync.enabled=true is deprecated; "
                    "child→main trigger sync is disabled. Use blueprint main authority only."
                )

            _handoff_manifest = context.get("sop_requirement_manifest")
            if isinstance(_handoff_manifest, dict):
                main_journey_sop, handoff_patches = _materialize_explicit_source_handoff_exit(
                    main_journey_sop, _handoff_manifest
                )
                if handoff_patches:
                    _append_log("Main SOP explicit source handoff: " + "; ".join(handoff_patches))

            audit_cfg = (sys_cfg.get("main_sop_semantic_audit", {}) or {})
            if bool(audit_cfg.get("enabled", False)):
                audit_result = audit_main_sop_semantics(main_journey_sop)
                _append_log("Main SOP semantic audit: " + json.dumps(audit_result, ensure_ascii=False))
                _append_archive("main_sop_semantic_audit", audit_result)
            _mutator_audit_records: List[Dict[str, Any]] = []

            def _audit_main_journey_mutator(
                function_name: str,
                before: Dict[str, Any],
                after: Dict[str, Any],
                *,
                evidence: str,
                metadata: Optional[Dict[str, Any]] = None,
            ) -> None:
                record = build_mutator_execution_record(
                    function_name,
                    before,
                    after,
                    evidence=evidence,
                    metadata=metadata,
                )
                authorization_issues = mutator_authorization_issues(record)
                no_regression_cfg = sys_cfg.get("journey_quality_no_regression", {}) or {}
                if bool(no_regression_cfg.get("enabled", True)):
                    before_quality = validate_main_sop_quality(
                        before,
                        threshold=int((sys_cfg.get("main_sop_quality_gate") or {}).get("threshold", 85)),
                    )
                    after_quality = validate_main_sop_quality(
                        after,
                        threshold=int((sys_cfg.get("main_sop_quality_gate") or {}).get("threshold", 85)),
                    )
                    record.setdefault("metadata", {})["quality_before"] = before_quality.get("score")
                    record.setdefault("metadata", {})["quality_after"] = after_quality.get("score")
                    if int(after_quality.get("score", 0)) < int(before_quality.get("score", 0)):
                        authorization_issues.append(
                            "journey_quality_regressed:"
                            f"{before_quality.get('score')}:{after_quality.get('score')}"
                        )
                if authorization_issues:
                    after.clear()
                    after.update(json.loads(json.dumps(before, ensure_ascii=False)))
                    record = mark_mutator_record_rolled_back(
                        record,
                        rollback_journey=after,
                        authorization_issues=authorization_issues,
                    )
                    _append_log(
                        "Main SOP mutator rolled back: "
                        f"{function_name}; reasons={authorization_issues}"
                    )
                else:
                    record["committed"] = True
                    record["rolled_back"] = False
                    record["authorization_issues"] = []
                _mutator_audit_records.append(record)

            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop, post_blueprint_sanitize = sanitize_main_sop_state_fields(main_journey_sop)
            _audit_main_journey_mutator(
                "sanitize_main_sop_state_fields",
                _mutator_before,
                main_journey_sop,
                evidence="runtime schema and field whitelist",
                metadata={"phase": "post_blueprint"},
            )
            if post_blueprint_sanitize:
                _append_log(
                    "Main SOP post-blueprint sanitize: "
                    + json.dumps(post_blueprint_sanitize[:20], ensure_ascii=False)
                )
                _append_archive("main_sop_post_blueprint_sanitize", {"patches": post_blueprint_sanitize})

            _repair_audit_records: List[Dict[str, Any]] = []
            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            if bool(context.get("main_sop_inline_flow_mode")):
                safety_transition_patched = False
                _append_log(
                    "Main SOP pre-terminal safety transition skipped: "
                    "inline_flow has source-defined multi-terminal topology"
                )
            elif bool(context.get("main_sop_named_flat_lock")):
                safety_transition_patched = False
                _append_log(
                    "Main SOP pre-terminal safety transition skipped: "
                    "named_flat lock already has sequential stage edges"
                )
            else:
                main_journey_sop, safety_transition_patched = ensure_pre_terminal_safety_transition(
                    main_journey_sop,
                    primary_language=primary_lang,
                )
            _audit_main_journey_mutator(
                "ensure_pre_terminal_safety_transition",
                _mutator_before,
                main_journey_sop,
                evidence="configured_safety_policy",
                metadata={"applied": safety_transition_patched},
            )
            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop = _apply_observable_exit_conditions(
                main_journey_sop,
                primary_language=primary_lang,
            )
            _audit_main_journey_mutator(
                "apply_observable_exit_conditions",
                _mutator_before,
                main_journey_sop,
                evidence="observable transition contract",
                metadata={"phase": "pre_graph_repair"},
            )
            if safety_transition_patched:
                _repair_audit_records.append(
                    {
                        "repair_type": "pre_terminal_safety_transition",
                        "evidence": "configured_safety_policy",
                        "condition": escalation_condition_for_language(primary_lang),
                        "applied": True,
                    }
                )
                _append_log(
                    "Main SOP: auto-added pre-terminal -> terminal safety transition (异常/转人工)"
                )
                _append_archive(
                    "main_sop_safety_transition_patch",
                    {
                        "patched": True,
                        "condition": escalation_condition_for_language(primary_lang),
                    },
                )

            before_transition_cleanup = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop = _drop_dangling_transitions_in_sop(main_journey_sop)
            _audit_main_journey_mutator(
                "drop_dangling_transitions",
                before_transition_cleanup,
                main_journey_sop,
                evidence="target state existence check",
            )
            if before_transition_cleanup != main_journey_sop:
                _append_log("Main SOP: removed dangling transitions before validation/write")
                _append_archive("main_sop_dangling_transition_cleanup", {"patched": True})

            # 写盘前：先补不可达，再对有格式做层级拓扑最终加锁（必须在 rewriter/align/repair 之后）
            if isinstance(main_journey_sop, dict) and isinstance(main_journey_sop.get("sop_states"), list):
                from ..utils.main_sop_reachability_repair import repair_unreachable_states
                from ..utils.sop_requirement_manifest import load_requirement_manifest

                _manifest = (
                    context.get("sop_requirement_manifest")
                    if isinstance(context.get("sop_requirement_manifest"), dict)
                    else load_requirement_manifest(step1_dir / "sop_requirement_manifest.json")
                )
                _inline_flow_mode = bool(context.get("main_sop_inline_flow_mode"))
                if _inline_flow_mode:
                    _contract_edge_patches = []
                    _terminal_route_patches = []
                else:
                    _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                    main_journey_sop, _contract_edge_patches = _apply_source_contract_branch_edges(
                        main_journey_sop,
                        _manifest,
                    )
                    _audit_main_journey_mutator(
                        "apply_source_contract_branch_edges",
                        _mutator_before,
                        main_journey_sop,
                        evidence="source_contract",
                        metadata={"patches": _contract_edge_patches},
                    )
                    _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                    main_journey_sop, _terminal_route_patches = _align_semantic_terminal_routes(
                        main_journey_sop
                    )
                    _audit_main_journey_mutator(
                        "align_semantic_terminal_routes",
                        _mutator_before,
                        main_journey_sop,
                        evidence="source terminal semantics",
                        metadata={"patches": _terminal_route_patches},
                    )
                    from ..utils.journey_exit_polarity import (
                        repair_exclusive_exits_and_continue_edges,
                    )

                    _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                    main_journey_sop, _exit_patches = repair_exclusive_exits_and_continue_edges(
                        main_journey_sop,
                        allow_sequential_continue=not bool(
                            context.get("main_sop_hierarchy_mode")
                        ),
                    )
                    _audit_main_journey_mutator(
                        "repair_exclusive_exits_and_continue_edges",
                        _mutator_before,
                        main_journey_sop,
                        evidence="source branch polarity",
                        metadata={"patches": _exit_patches},
                    )
                    if _exit_patches:
                        _terminal_route_patches = list(_terminal_route_patches) + _exit_patches
                if _contract_edge_patches or _terminal_route_patches:
                    _graph_patches = _contract_edge_patches + _terminal_route_patches
                    _append_log(
                        "Main SOP source/terminal graph patch: "
                        + "; ".join(_graph_patches[:20])
                    )
                    _append_archive(
                        "main_sop_source_terminal_graph_patch",
                        {"patches": _graph_patches},
                    )
                _evidence_edges = {
                    (
                        str(req.get("from_node_id") or "").strip(),
                        str(req.get("expected_target_node_id") or "").strip(),
                    )
                    for req in (_manifest.get("requirements") or [])
                    if isinstance(req, dict)
                    and req.get("type") in {"branch", "sequence"}
                    and str(req.get("from_node_id") or "").strip()
                    and str(req.get("expected_target_node_id") or "").strip()
                }
                _bb_for_evidence = []
                if isinstance(main_backbone, dict):
                    _bb_for_evidence = [
                        n
                        for n in (main_backbone.get("main_sop_nodes") or [])
                        if isinstance(n, dict)
                    ]
                for _bn in _bb_for_evidence:
                    _pid = str(_bn.get("parent_node_id") or "").strip()
                    _cid = str(_bn.get("node_id") or "").strip()
                    if _pid and _cid:
                        _evidence_edges.add((_pid, _cid))
                _repair_cfg = (sys_cfg.get("main_sop_repair_policy", {}) or {})
                _repair_mode = str(_repair_cfg.get("mode") or "evidence_only").strip().lower()

                if _inline_flow_mode:
                    _reach_repairs = []
                    _append_log(
                        "Main SOP generic reachability repair skipped: "
                        "inline_flow source topology is authoritative"
                    )
                else:
                    _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                    main_journey_sop["sop_states"], _reach_repairs = repair_unreachable_states(
                        main_journey_sop["sop_states"],
                        mode=_repair_mode,
                        evidence_edges=_evidence_edges,
                        audit_records=_repair_audit_records,
                    )
                    _audit_main_journey_mutator(
                        "repair_unreachable_states",
                        _mutator_before,
                        main_journey_sop,
                        evidence="source_contract or source_hierarchy",
                        metadata={"repairs": _reach_repairs, "phase": "pre_write"},
                    )
                if _reach_repairs:
                    _append_log("Reachability repair (pre-write): " + "; ".join(_reach_repairs[:10]))
                    _append_archive("main_sop_reachability_repair", {"repairs": _reach_repairs})

                try:
                    from ..utils.main_sop_hierarchy_graph import (
                        is_hierarchical_main_sop,
                        lock_hierarchy_transitions_onto_states,
                        validate_main_journey_connectivity,
                    )
                    from ..utils.parlant_resume_seed import build_main_sop_backbone_from_markdown

                    # Step3 LLM 可能丢掉 parent_node_id：优先从原始 sopMarkdown 重建层级种子
                    _bb_nodes = []
                    _md_seed = str(
                        context.get("source_main_sop_markdown")
                        or context.get("main_sop_markdown")
                        or context.get("sop")
                        or context.get("step1_main_sop_file")
                        or ""
                    ).strip()
                    if _md_seed:
                        try:
                            _parsed = build_main_sop_backbone_from_markdown(_md_seed)
                            _cand = [
                                n
                                for n in (_parsed.get("main_sop_nodes") or [])
                                if isinstance(n, dict)
                            ]
                            if is_hierarchical_main_sop(
                                _cand,
                                structure_mode=str(
                                    context.get("main_sop_source_mode") or "auto"
                                ),
                            ):
                                _bb_nodes = _cand
                        except Exception:
                            _bb_nodes = []
                    if not _bb_nodes and isinstance(main_backbone, dict):
                        _bb_nodes = [
                            n
                            for n in (main_backbone.get("main_sop_nodes") or [])
                            if isinstance(n, dict)
                        ]
                    _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                    main_journey_sop["sop_states"], _hier_lock = lock_hierarchy_transitions_onto_states(
                        main_journey_sop.get("sop_states") or [],
                        backbone_nodes=_bb_nodes,
                        structure_mode=str(
                            context.get("main_sop_source_mode") or "auto"
                        ),
                    )
                    _audit_main_journey_mutator(
                        "lock_hierarchy_transitions",
                        _mutator_before,
                        main_journey_sop,
                        evidence="source_hierarchy",
                        metadata=_hier_lock,
                    )
                    if _hier_lock.get("applied"):
                        _repair_audit_records.extend(
                            edge
                            for edge in (_hier_lock.get("edges") or [])
                            if isinstance(edge, dict)
                        )
                        _append_log(
                            "Main SOP hierarchy lock: "
                            + f"changed={_hier_lock.get('changed')} "
                            + f"reachable={_hier_lock.get('reachable_ratio')} "
                            + f"passed={_hier_lock.get('connectivity_passed')}"
                        )
                        _append_archive("main_sop_hierarchy_lock", _hier_lock)
                        if not _hier_lock.get("connectivity_passed"):
                            _append_log(
                                "Main SOP hierarchy lock has provisional connectivity issues; "
                                "defer enforcement until source-contract reconciliation: "
                                + str((_hier_lock.get("connectivity_issues") or [])[:8])
                            )

                    if _inline_flow_mode:
                        from ..utils.sop_inline_flow import (
                            lock_inline_flow_transitions_onto_states,
                        )

                        _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                        main_journey_sop["sop_states"], _inline_lock = (
                            lock_inline_flow_transitions_onto_states(
                                main_journey_sop.get("sop_states") or [],
                                backbone_nodes=(main_backbone or {}).get(
                                    "main_sop_nodes", []
                                ),
                            )
                        )
                        _audit_main_journey_mutator(
                            "lock_inline_flow_transitions",
                            _mutator_before,
                            main_journey_sop,
                            evidence="confirmed inline-flow IR",
                            metadata=_inline_lock,
                        )
                        _append_log(
                            "Main SOP inline_flow lock: "
                            + f"changed={_inline_lock.get('changed')} "
                            + f"passed={_inline_lock.get('connectivity_passed')}"
                        )
                        _append_archive("main_sop_inline_flow_lock", _inline_lock)
                        if not _inline_lock.get("connectivity_passed"):
                            integration_issues.append(
                                "inline_flow 来源拓扑未通过连通性检查: "
                                + str((_inline_lock.get("topology") or {}))
                            )

                    # hierarchy lock is the source-topology authority, so source
                    # contracts must be replayed after it.  This preserves
                    # explicit contract-only exits without allowing an earlier
                    # synthetic edge to be overwritten by the lock.
                    if _inline_flow_mode:
                        _post_lock_contract_patches = []
                        _post_lock_terminal_patches = []
                        _orphan_terminal_patches = []
                    else:
                        _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                        main_journey_sop, _post_lock_contract_patches = (
                            _apply_source_contract_branch_edges(
                                main_journey_sop,
                                _manifest,
                            )
                        )
                        _audit_main_journey_mutator(
                            "apply_source_contract_branch_edges",
                            _mutator_before,
                            main_journey_sop,
                            evidence="source_contract",
                            metadata={"patches": _post_lock_contract_patches, "phase": "post_lock"},
                        )
                        _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                        main_journey_sop, _post_lock_terminal_patches = (
                            _align_semantic_terminal_routes(main_journey_sop)
                        )
                        _audit_main_journey_mutator(
                            "align_semantic_terminal_routes",
                            _mutator_before,
                            main_journey_sop,
                            evidence="source terminal semantics",
                            metadata={"patches": _post_lock_terminal_patches, "phase": "post_lock"},
                        )
                        _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                        main_journey_sop, _orphan_terminal_patches = (
                            _prune_orphan_source_contract_terminals(main_journey_sop)
                        )
                        _audit_main_journey_mutator(
                            "prune_orphan_source_contract_terminals",
                            _mutator_before,
                            main_journey_sop,
                            evidence="unreachable synthetic terminal without source path",
                            metadata={"patches": _orphan_terminal_patches},
                        )
                    _post_lock_patches = (
                        _post_lock_contract_patches
                        + _post_lock_terminal_patches
                        + _orphan_terminal_patches
                    )
                    if _post_lock_patches:
                        _append_log(
                            "Main SOP post-lock source contract reconciliation: "
                            + "; ".join(_post_lock_patches[:20])
                        )
                        _append_archive(
                            "main_sop_post_lock_source_contract_reconciliation",
                            {"patches": _post_lock_patches},
                        )
                    if not _inline_flow_mode:
                        from ..utils.main_sop_hierarchy_graph import (
                            restore_numbered_child_edges_on_states,
                        )

                        _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                        main_journey_sop["sop_states"], _child_restored = (
                            restore_numbered_child_edges_on_states(
                                main_journey_sop.get("sop_states") or [],
                                backbone_nodes=_bb_nodes,
                            )
                        )
                        _audit_main_journey_mutator(
                            "restore_numbered_child_edges",
                            _mutator_before,
                            main_journey_sop,
                            evidence="source_hierarchy",
                            metadata={"restored": _child_restored, "phase": "post_lock"},
                        )
                        if _child_restored:
                            _append_log(
                                f"Main SOP restored numbered-child edges after contract/align: {_child_restored}"
                            )

                    _conn = validate_main_journey_connectivity(
                        main_journey_sop.get("sop_states") or [],
                        id_key="state_id",
                    )
                    _append_archive("main_sop_connectivity_gate", _conn)
                    _append_log(
                        "Main SOP connectivity gate: "
                        + f"passed={_conn.get('passed')} reachable={_conn.get('reachable')}/{_conn.get('total')} "
                        + f"issues={_conn.get('issues')}"
                    )
                    if not _conn.get("passed"):
                        for _iss in (_conn.get("issues") or [])[:8]:
                            integration_issues.append(f"connectivity:{_iss}")
                except Exception as _conn_exc:
                    _append_log(f"Main SOP hierarchy lock/connectivity skipped: {_conn_exc}")

                if description_policy.get("enabled"):
                    _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                    main_journey_sop, final_description_patches = build_main_state_descriptions(
                        main_journey_sop,
                        policy=description_policy,
                        primary_language=primary_lang,
                    )
                    _audit_main_journey_mutator(
                        "build_main_state_descriptions",
                        _mutator_before,
                        main_journey_sop,
                        evidence="assembled state and transition semantics",
                        metadata={"patches": final_description_patches},
                    )
                    if final_description_patches:
                        _append_log(
                            "Main SOP state descriptions refreshed after graph repair: "
                            + json.dumps(final_description_patches[:20], ensure_ascii=False)
                        )
                        _append_archive(
                            "main_sop_state_descriptions_final",
                            {"patches": final_description_patches},
                        )

                _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                main_journey_sop = _apply_observable_exit_conditions(
                    main_journey_sop,
                    primary_language=primary_lang,
                )
                _audit_main_journey_mutator(
                    "apply_observable_exit_conditions",
                    _mutator_before,
                    main_journey_sop,
                    evidence="observable transition contract",
                    metadata={"phase": "post_graph_repair"},
                )
                _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                main_journey_sop, final_state_sanitize = sanitize_main_sop_state_fields(
                    main_journey_sop,
                    primary_language=primary_lang,
                )
                _audit_main_journey_mutator(
                    "sanitize_main_sop_state_fields",
                    _mutator_before,
                    main_journey_sop,
                    evidence="runtime schema and field whitelist",
                    metadata={"phase": "final_state_sanitize", "patches": final_state_sanitize},
                )
                if final_state_sanitize:
                    _append_log(
                        "Main SOP final state sanitize: "
                        + json.dumps(final_state_sanitize[:20], ensure_ascii=False)
                    )
                    _append_archive(
                        "main_sop_final_state_sanitize",
                        {"patches": final_state_sanitize},
                    )

                _suppressed_container_edges = set()
                if not fast_path and not bool(context.get("mock_mode")):
                    try:
                        from ..utils.step3_graph_completion import (
                            review_assembled_journey_graph,
                        )

                        _fid_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get(
                            "CoordinatorAgent"
                        )
                        _sop_text = str(
                            context.get("raw_main_sop_text")
                            or context.get("source_main_sop_markdown")
                            or context.get("sop")
                            or ""
                        )
                        _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                        main_journey_sop, _fid_meta = await review_assembled_journey_graph(
                            main_journey_sop,
                            agent=_fid_agent,
                            sop_text=_sop_text,
                            context=context,
                            inline_flow=bool(context.get("main_sop_inline_flow_mode")),
                            primary_language=primary_lang,
                        )
                        context["step7_graph_review"] = _fid_meta
                        _audit_main_journey_mutator(
                            "review_assembled_journey_graph",
                            _mutator_before,
                            main_journey_sop,
                            evidence="immutable SOP evidence and transactional regression checks",
                            metadata=_fid_meta,
                        )
                        _suppressed_container_edges = {
                            (str(item[0]), str(item[1]))
                            for item in (_fid_meta.get("suppressed_container_edges") or [])
                            if isinstance(item, (list, tuple)) and len(item) == 2
                        }
                        _append_log(
                            "Main SOP post-assembly fidelity: "
                            + json.dumps(
                                {
                                    k: _fid_meta.get(k)
                                    for k in (
                                        "applied",
                                        "skipped",
                                        "reason",
                                        "ops",
                                        "stripped_terminal_outbound",
                                        "rejected",
                                        "restored_ids",
                                        "defects",
                                        "transaction",
                                        "suppressed_container_edges",
                                    )
                                },
                                ensure_ascii=False,
                                default=str,
                            )[:2500]
                        )
                        _append_archive("main_sop_post_assembly_fidelity", _fid_meta)
                    except Exception as _fid_exc:
                        _append_log(f"Main SOP post-assembly fidelity skipped: {_fid_exc}")
                        from ..utils.step3_graph_completion import enforce_terminal_no_outbound

                        _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                        main_journey_sop, _stripped = enforce_terminal_no_outbound(main_journey_sop)
                        _audit_main_journey_mutator(
                            "enforce_terminal_no_outbound",
                            _mutator_before,
                            main_journey_sop,
                            evidence="terminal invariant",
                            metadata={"stripped": _stripped, "after_fidelity_error": True},
                        )
                        if _stripped:
                            _append_log(
                                "Main SOP terminal outbound stripped after fidelity error: "
                                + json.dumps(_stripped, ensure_ascii=False)
                            )
                else:
                    from ..utils.step3_graph_completion import enforce_terminal_no_outbound

                    _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                    main_journey_sop, _stripped = enforce_terminal_no_outbound(main_journey_sop)
                    _audit_main_journey_mutator(
                        "enforce_terminal_no_outbound",
                        _mutator_before,
                        main_journey_sop,
                        evidence="terminal invariant",
                        metadata={"stripped": _stripped},
                    )
                    if _stripped:
                        _append_log(
                            "Main SOP terminal outbound stripped: "
                            + json.dumps(_stripped, ensure_ascii=False)
                        )

                from ..utils.journey_quality_config import graph_completion_settings

                _gc = graph_completion_settings()
                if (
                    not _inline_flow_mode
                    and _gc.get("post_polish_second_repair", True)
                    and isinstance(main_journey_sop.get("sop_states"), list)
                ):
                    from ..utils.main_sop_hierarchy_graph import (
                        restore_numbered_child_edges_on_states,
                    )
                    from ..utils.main_sop_reachability_repair import (
                        repair_unreachable_after_polish,
                    )
                    from ..utils.step3_graph_completion import graph_health_snapshot

                    _round2_sop = str(
                        context.get("raw_main_sop_text")
                        or context.get("source_main_sop_markdown")
                        or context.get("sop")
                        or ""
                    )
                    _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                    main_journey_sop["sop_states"], _child_r2 = (
                        restore_numbered_child_edges_on_states(
                            main_journey_sop.get("sop_states") or [],
                            backbone_nodes=_bb_nodes if "_bb_nodes" in locals() else _bb_for_evidence,
                            excluded_edges=_suppressed_container_edges,
                        )
                    )
                    _audit_main_journey_mutator(
                        "restore_numbered_child_edges",
                        _mutator_before,
                        main_journey_sop,
                        evidence="source_hierarchy",
                        metadata={"restored": _child_r2, "phase": "post_polish"},
                    )
                    if _child_r2:
                        _append_log(
                            f"Main SOP second-round numbered-child restore: {_child_r2}"
                        )
                    _round2_evidence = set(_evidence_edges)
                    for _st in main_journey_sop.get("sop_states") or []:
                        if not isinstance(_st, dict):
                            continue
                        _pid = str(_st.get("parent_node_id") or "").strip()
                        _cid = str(_st.get("state_id") or _st.get("node_id") or "").strip()
                        if _pid and _cid:
                            _round2_evidence.add((_pid, _cid))
                    _round2_baseline = json.loads(
                        json.dumps(main_journey_sop, ensure_ascii=False)
                    )
                    _round2_before_health = graph_health_snapshot(_round2_baseline)
                    _round2_before_contract = _source_contract_blockers_for_repair_transaction(
                        _round2_baseline,
                        _manifest,
                    )
                    main_journey_sop, _round2_notes = repair_unreachable_after_polish(
                        main_journey_sop,
                        sop_text=_round2_sop,
                        evidence_edges=_round2_evidence,
                        max_repairs=int(_gc.get("max_second_repairs") or 8),
                    )
                    from ..utils.journey_exit_polarity import (
                        repair_exclusive_exits_and_continue_edges,
                    )

                    main_journey_sop, _exit_r2 = repair_exclusive_exits_and_continue_edges(
                        main_journey_sop,
                        allow_sequential_continue=not bool(
                            context.get("main_sop_hierarchy_mode")
                        ),
                    )
                    if _exit_r2:
                        _round2_notes = list(_round2_notes or []) + _exit_r2
                    _round2_after_health = graph_health_snapshot(main_journey_sop)
                    _round2_after_contract = _source_contract_blockers_for_repair_transaction(
                        main_journey_sop,
                        _manifest,
                    )
                    _round2_new_contract = sorted(
                        set(_round2_after_contract) - set(_round2_before_contract)
                    )
                    _round2_regressed = _repair_transaction_regressions(
                        _round2_before_health,
                        _round2_after_health,
                        _round2_before_contract,
                        _round2_after_contract,
                    )
                    if _round2_regressed:
                        main_journey_sop = _round2_baseline
                        _round2_notes = []
                        _repair_audit_records.append(
                            {
                                "source": "post_polish_second_repair",
                                "applied": False,
                                "rolled_back": True,
                                "regressed_metrics": _round2_regressed,
                                "before_health": _round2_before_health,
                                "candidate_health": _round2_after_health,
                                "before_source_contract_blockers": _round2_before_contract,
                                "candidate_source_contract_blockers": _round2_after_contract,
                                "new_source_contract_blockers": _round2_new_contract,
                            }
                        )
                        _append_log(
                            "Main SOP second-round repair rolled back: "
                            + ",".join(_round2_regressed)
                        )
                    if _round2_notes:
                        _repair_audit_records.append(
                            {
                                "source": "post_polish_second_repair",
                                "applied": True,
                                "notes": _round2_notes,
                            }
                        )
                        _append_log(
                            "Main SOP second-round reachability: "
                            + "; ".join(_round2_notes[:16])
                        )
                        _append_archive(
                            "main_sop_post_polish_second_repair",
                            {"notes": _round2_notes},
                        )
                    _audit_main_journey_mutator(
                        "post_polish_second_repair",
                        _round2_baseline,
                        main_journey_sop,
                        evidence="source-backed graph regression transaction",
                        metadata={
                            "notes": _round2_notes,
                            "rolled_back": bool(_round2_regressed),
                            "regressed_metrics": _round2_regressed,
                        },
                    )

                # Frozen graphs cannot accept inferred topology. Remaining
                # unreachable states are routed to Step3 rework.
                from ..utils.step3_graph_completion import graph_health_snapshot

                _pre_inference_health = graph_health_snapshot(main_journey_sop)
                if _pre_inference_health.get("unreachable_ids"):
                    _inference_meta = {
                        "applied": False,
                        "reason": "post_freeze_topology_inference_forbidden",
                        "owner_stage": "step3_rework",
                        "unreachable_ids": _pre_inference_health.get("unreachable_ids"),
                    }
                    _audit_main_journey_mutator(
                        "infer_connectivity_edges",
                        main_journey_sop,
                        main_journey_sop,
                        evidence="not authorized after freeze; emit repair request",
                        metadata=_inference_meta,
                    )
                    _append_log(
                        "Main SOP inferred connectivity repair skipped: "
                        + json.dumps(_inference_meta, ensure_ascii=False, default=str)[:2500]
                    )
                    _append_archive(
                        "main_sop_inferred_connectivity_repair", _inference_meta
                    )
                    integration_issues.append(
                        "main_sop_graph:step3_rework_required:unreachable_ids="
                        + ",".join(map(str, _pre_inference_health.get("unreachable_ids") or []))
                    )

                # Deterministic last resort: the assembled Journey must have one
                # entry and 100% reachability before the Step8 release gate.
                from ..utils.main_sop_reachability_repair import (
                    repair_unreachable_states,
                )

                _final_states = [
                    state
                    for state in (main_journey_sop.get("sop_states") or [])
                    if isinstance(state, dict)
                ]
                _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                main_journey_sop["sop_states"], _forced_connectivity_repairs = (
                    repair_unreachable_states(
                        _final_states,
                        max_repairs=max(1, len(_final_states)),
                        mode="evidence_only",
                        evidence_edges=_evidence_edges,
                        audit_records=_repair_audit_records,
                    )
                )
                _audit_main_journey_mutator(
                    "repair_unreachable_states",
                    _mutator_before,
                    main_journey_sop,
                    evidence="source_contract or source_hierarchy",
                    metadata={
                        "repairs": _forced_connectivity_repairs,
                        "phase": "final_connectivity_closure",
                        "mode": "evidence_only",
                    },
                )
                if _forced_connectivity_repairs:
                    _append_log(
                        "Main SOP final connectivity closure: "
                        + "; ".join(_forced_connectivity_repairs[:20])
                    )
                    _append_archive(
                        "main_sop_final_connectivity_closure",
                        {"repairs": _forced_connectivity_repairs},
                    )

                # Connectivity cannot detect duplicated or polarity-reversed
                # branch conditions. Repair those semantics before preflight.
                from ..utils.step3_graph_completion import (
                    prune_redundant_same_target_sequence_transitions,
                    repair_transition_semantics,
                )

                _semantic_agent = orchestrator.agents.get(
                    "GlobalRulesAgent"
                ) or orchestrator.agents.get("CoordinatorAgent")
                _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                main_journey_sop, _semantic_repair_meta = (
                    await repair_transition_semantics(
                        main_journey_sop,
                        agent=_semantic_agent,
                        sop_text=str(
                            context.get("raw_main_sop_text")
                            or context.get("source_main_sop_markdown")
                            or ""
                        ),
                        context=context,
                        primary_language=primary_lang,
                    )
                )
                _audit_main_journey_mutator(
                    "repair_transition_semantics",
                    _mutator_before,
                    main_journey_sop,
                    evidence="existing edge and source-backed state semantics",
                    metadata=_semantic_repair_meta,
                )
                _append_log(
                    "Main SOP transition semantic repair: "
                    + json.dumps(
                        _semantic_repair_meta,
                        ensure_ascii=False,
                        default=str,
                    )[:3000]
                )
                _append_archive(
                    "main_sop_transition_semantic_repair",
                    _semantic_repair_meta,
                )

                if _inline_flow_mode:
                    _late_source_contract_patches = []
                    _late_low_signal_patches = []
                    _late_answer_routing_patches = []
                    _late_explicit_exit_patches = []
                    _late_duplicate_condition_patches = []
                    _late_orphan_terminal_patches = []
                else:
                    _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                    main_journey_sop, _late_source_contract_patches = (
                        _apply_source_contract_branch_edges(
                            main_journey_sop,
                            _manifest,
                        )
                    )
                    _audit_main_journey_mutator(
                        "apply_source_contract_branch_edges",
                        _mutator_before,
                        main_journey_sop,
                        evidence="source_contract",
                        metadata={"patches": _late_source_contract_patches, "phase": "final_convergence"},
                    )
                    _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                    main_journey_sop, _late_low_signal_patches = (
                        _repair_low_signal_reference_transition_conditions(
                            main_journey_sop
                        )
                    )
                    _audit_main_journey_mutator(
                        "repair_low_signal_transition_conditions",
                        _mutator_before,
                        main_journey_sop,
                        evidence="existing target state semantics",
                        metadata={"patches": _late_low_signal_patches},
                    )
                    _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                    main_journey_sop, _late_answer_routing_patches = (
                        _repair_answer_routing_followup_transitions(
                            main_journey_sop
                        )
                    )
                    _audit_main_journey_mutator(
                        "repair_answer_routing_transitions",
                        _mutator_before,
                        main_journey_sop,
                        evidence="confirmed answer routing semantics",
                        metadata={"patches": _late_answer_routing_patches},
                    )
                    _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                    main_journey_sop, _late_explicit_exit_patches = (
                        _restore_source_backed_customer_exits(
                            main_journey_sop,
                            str(context.get("raw_main_sop_text") or context.get("sop") or ""),
                        )
                    )
                    _audit_main_journey_mutator(
                        "restore_source_backed_customer_exits",
                        _mutator_before,
                        main_journey_sop,
                        evidence="source_contract",
                        metadata={"patches": _late_explicit_exit_patches},
                    )
                    _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                    main_journey_sop, _late_duplicate_condition_patches = (
                        _repair_duplicate_transition_conditions_from_targets(
                            main_journey_sop
                        )
                    )
                    _audit_main_journey_mutator(
                        "repair_duplicate_transition_conditions",
                        _mutator_before,
                        main_journey_sop,
                        evidence="existing target state semantics",
                        metadata={"patches": _late_duplicate_condition_patches},
                    )
                    _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                    main_journey_sop, _late_orphan_terminal_patches = (
                        _prune_orphan_source_contract_terminals(main_journey_sop)
                    )
                    _audit_main_journey_mutator(
                        "prune_orphan_source_contract_terminals",
                        _mutator_before,
                        main_journey_sop,
                        evidence="unreachable synthetic terminal without source path",
                        metadata={"patches": _late_orphan_terminal_patches, "phase": "final_convergence"},
                    )
                _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                main_journey_sop, _late_same_target_patches = (
                    prune_redundant_same_target_sequence_transitions(
                        main_journey_sop
                    )
                )
                _audit_main_journey_mutator(
                    "prune_redundant_same_target_transitions",
                    _mutator_before,
                    main_journey_sop,
                    evidence="same source and target with redundant sequence edge",
                    metadata={"patches": _late_same_target_patches},
                )
                _late_contract_patches = (
                    _late_source_contract_patches
                    + _late_low_signal_patches
                    + _late_answer_routing_patches
                    + _late_explicit_exit_patches
                    + _late_duplicate_condition_patches
                    + _late_orphan_terminal_patches
                    + _late_same_target_patches
                )
                if _late_contract_patches:
                    _append_log(
                        "Main SOP final source contract convergence: "
                        + "; ".join(_late_contract_patches[:24])
                    )
                    _append_archive(
                        "main_sop_final_source_contract_convergence",
                        {"patches": _late_contract_patches},
                    )

                _final_graph_health = graph_health_snapshot(main_journey_sop)
                _append_archive("main_sop_final_graph_health", _final_graph_health)
                for _metric, _values in (
                    ("unreachable", _final_graph_health.get("unreachable_ids") or []),
                    ("dangling", _final_graph_health.get("dangling_edges") or []),
                    ("dead_ends", _final_graph_health.get("dead_end_ids") or []),
                    (
                        "terminal_outbound",
                        _final_graph_health.get("terminal_outbound_ids") or [],
                    ),
                    ("duplicate_ids", _final_graph_health.get("duplicate_ids") or []),
                    ("duplicate_names", _final_graph_health.get("duplicate_names") or []),
                ):
                    if _values:
                        integration_issues.append(
                            f"main_sop_graph:{_metric}:" + ",".join(map(str, _values[:12]))
                        )
                _final_source_contract_blockers = (
                    _source_contract_blockers_for_repair_transaction(
                        main_journey_sop,
                        _manifest,
                    )
                )
                if _final_source_contract_blockers:
                    _append_archive(
                        "main_sop_final_source_contract_blockers",
                        {"blockers": _final_source_contract_blockers},
                    )
                    for _blocker in _final_source_contract_blockers[:24]:
                        integration_issues.append(
                            "main_sop_source:contract_blocker:" + _blocker
                        )
                _flat_acceptance = context.get("step3_flat_source_acceptance")
                if (
                    isinstance(_flat_acceptance, dict)
                    and not _flat_acceptance.get("passed", False)
                    and not bool(context.get("main_sop_named_flat_lock"))
                ):
                    from ..utils.sop_llm_skeleton import (
                        evaluate_flat_skeleton_candidate,
                    )

                    _final_flat_acceptance = evaluate_flat_skeleton_candidate(
                        str(
                            context.get("raw_main_sop_text")
                            or context.get("source_main_sop_markdown")
                            or context.get("main_sop_markdown")
                            or ""
                        ),
                        [
                            state
                            for state in (main_journey_sop.get("sop_states") or [])
                            if isinstance(state, dict)
                        ],
                    )
                    context["step3_flat_source_acceptance"] = _final_flat_acceptance
                    if _final_flat_acceptance.get("passed", False):
                        _append_log(
                            "Main SOP final flat source acceptance recovered: "
                            + json.dumps(_final_flat_acceptance, ensure_ascii=False)
                        )
                    else:
                        integration_issues.append(
                            "main_sop_source:flat_acceptance_failed:"
                            + json.dumps(_final_flat_acceptance, ensure_ascii=False)[:800]
                        )

                if bool(_repair_cfg.get("write_audit", True)):
                    _repair_audit_path = output_dir / "main_sop_repair_audit.json"
                    write_json(
                        {
                            "version": "1.0",
                            "mode": _repair_mode,
                            "source_sha256": str(context.get("main_sop_source_sha256") or ""),
                            "records": _repair_audit_records,
                        },
                        str(_repair_audit_path),
                    )
                    _append_log(f"Main SOP repair audit written: {_repair_audit_path}")

            if gate_enabled:
                post_gate_result = validate_main_sop_quality(main_journey_sop, threshold=gate_threshold)
                _append_log(
                    "Main SOP post-blueprint quality gate result: "
                    + json.dumps(
                        {
                            "passed": post_gate_result.get("passed"),
                            "score": post_gate_result.get("score"),
                            "threshold": post_gate_result.get("threshold"),
                            "issues_count": len(post_gate_result.get("issues") or []),
                        },
                        ensure_ascii=False,
                    )
                )
                _append_archive("main_sop_post_blueprint_quality_gate", post_gate_result)
                if not post_gate_result.get("passed", False):
                    for item in post_gate_result.get("issues") or []:
                        _append_log(
                            "MainSOPPostGate[{rule}] {msg} (observe only)".format(
                                rule=str(item.get("rule_id") or "unknown"),
                                msg=str(item.get("message") or "").strip(),
                            )
                        )

            # Keep source-language conditions intact until the batched LLM translation.
            # Stripping CJK here destroys branch semantics and leaves punctuation-only exits.
            _defer_primary_sanitize = bool(
                uses_pipeline_llm_language_rewrite(primary_lang)
                and contains_cjk_text(main_journey_sop)
            )
            if not _defer_primary_sanitize:
                _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                main_journey_sop = sanitize_main_sop_payload_for_primary(
                    main_journey_sop, primary_lang
                )
                _audit_main_journey_mutator(
                    "sanitize_payload_for_primary_language",
                    _mutator_before,
                    main_journey_sop,
                    evidence="requested output language",
                    metadata={"primary_language": primary_lang},
                )
            from ..utils.step3_graph_completion import (
                enforce_terminal_no_outbound,
                mark_source_success_terminal,
            )

            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop, _source_success_terminals = mark_source_success_terminal(
                main_journey_sop,
                (main_backbone or {}).get("main_sop_nodes") or [],
            )
            _audit_main_journey_mutator(
                "mark_source_success_terminal",
                _mutator_before,
                main_journey_sop,
                evidence="unique success leaf in confirmed SOP",
                metadata={"state_ids": _source_success_terminals},
            )

            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop, _final_term_strip = enforce_terminal_no_outbound(
                main_journey_sop,
                restore_container_edges=not bool(_suppressed_container_edges),
            )
            _audit_main_journey_mutator(
                "enforce_terminal_no_outbound",
                _mutator_before,
                main_journey_sop,
                evidence="terminal invariant",
                metadata={"stripped": _final_term_strip, "phase": "pre_write"},
            )
            if _final_term_strip:
                _append_log(
                    "Main SOP terminal outbound stripped before write: "
                    + json.dumps(_final_term_strip, ensure_ascii=False)
                )

            # Step8 补点发生在字段清洗之后，写盘前再洗一次，避免 S007/S008/缺 description。
            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop = _apply_observable_exit_conditions(
                main_journey_sop,
                primary_language=primary_lang,
            )
            _audit_main_journey_mutator(
                "apply_observable_exit_conditions",
                _mutator_before,
                main_journey_sop,
                evidence="observable transition contract",
                metadata={"phase": "post_polish"},
            )
            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop, _post_polish_sanitize = sanitize_main_sop_state_fields(
                main_journey_sop,
                primary_language=primary_lang,
            )
            _audit_main_journey_mutator(
                "sanitize_main_sop_state_fields",
                _mutator_before,
                main_journey_sop,
                evidence="runtime schema and field whitelist",
                metadata={"phase": "post_polish", "patches": _post_polish_sanitize},
            )
            if _post_polish_sanitize:
                _append_log(
                    "Main SOP post-polish sanitize: "
                    + json.dumps(_post_polish_sanitize[:20], ensure_ascii=False)
                )
            if description_policy.get("enabled"):
                _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
                main_journey_sop, _post_polish_desc = build_main_state_descriptions(
                    main_journey_sop,
                    policy=description_policy,
                    primary_language=primary_lang,
                )
                _audit_main_journey_mutator(
                    "build_main_state_descriptions",
                    _mutator_before,
                    main_journey_sop,
                    evidence="assembled state and transition semantics",
                    metadata={"phase": "post_polish", "patches": _post_polish_desc},
                )
                if _post_polish_desc:
                    _append_log(
                        "Main SOP post-polish descriptions: "
                        + json.dumps(_post_polish_desc[:20], ensure_ascii=False)
                    )

            # Final local repair runs after every mutating assembly pass.  It
            # uses source-backed Step3 quotes and therefore avoids a costly
            # Step3 regeneration for details that were merely lost while
            # slimming or sanitizing the assembled payload.
            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            _source_point_fixes = fill_missing_instruction_points_from_source(
                sop=main_journey_sop,
                semantic_map=_semantic_map_for_fidelity,
            )
            _audit_main_journey_mutator(
                "fill_missing_instruction_points_from_source",
                _mutator_before,
                main_journey_sop,
                evidence="immutable SOP source point",
                metadata={"fixed": _source_point_fixes},
            )
            if _source_point_fixes:
                _append_log(
                    f"Main SOP source-point deterministic restore: fixed={_source_point_fixes}"
                )
                _append_archive(
                    "main_sop_source_point_restore",
                    {"fixed": _source_point_fixes},
                )

            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            _late_instruction_fixes = await complete_defective_instructions_via_llm(
                sop=main_journey_sop,
                orchestrator=orchestrator,
                business_desc=biz_desc_merged,
                primary_language=primary_lang,
            )
            _audit_main_journey_mutator(
                "complete_defective_instructions",
                _mutator_before,
                main_journey_sop,
                evidence="immutable SOP evidence; no state or edge changes",
                metadata={"fixed": _late_instruction_fixes},
            )
            if _late_instruction_fixes:
                _append_log(
                    f"Main SOP final instruction completion: fixed={_late_instruction_fixes}"
                )

            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop, _final_preflight_sanitize = sanitize_main_sop_state_fields(
                main_journey_sop,
                primary_language=primary_lang,
            )
            _audit_main_journey_mutator(
                "sanitize_main_sop_state_fields",
                _mutator_before,
                main_journey_sop,
                evidence="runtime schema and field whitelist",
                metadata={"phase": "final_preflight", "patches": _final_preflight_sanitize},
            )
            if _final_preflight_sanitize:
                _append_log(
                    "Main SOP final preflight sanitize: "
                    + json.dumps(_final_preflight_sanitize[:20], ensure_ascii=False)
                )

            if (
                str(context.get("main_sop_source_mode") or "").strip().lower() == "flat"
                and not bool(context.get("main_sop_named_flat_lock"))
            ):
                from ..utils.sop_llm_skeleton import evaluate_flat_skeleton_candidate

                _final_flat_acceptance = evaluate_flat_skeleton_candidate(
                    str(
                        context.get("raw_main_sop_text")
                        or context.get("source_main_sop_markdown")
                        or context.get("main_sop_markdown")
                        or ""
                    ),
                    [
                        state
                        for state in (main_journey_sop.get("sop_states") or [])
                        if isinstance(state, dict)
                    ],
                )
                context["step3_flat_source_acceptance"] = _final_flat_acceptance
                integration_issues[:] = [
                    issue
                    for issue in integration_issues
                    if not str(issue).startswith(
                        "main_sop_source:flat_acceptance_failed:"
                    )
                ]
                if not _final_flat_acceptance.get("passed", False):
                    integration_issues.append(
                        "main_sop_source:flat_acceptance_failed:"
                        + json.dumps(_final_flat_acceptance, ensure_ascii=False)[:800]
                    )
                _append_log(
                    "Main SOP final flat source acceptance: "
                    + json.dumps(_final_flat_acceptance, ensure_ascii=False)
                )
            elif bool(context.get("main_sop_named_flat_lock")):
                context["step3_flat_source_acceptance"] = {
                    "passed": True,
                    "reason": "named_flat_topology_locked",
                }
                integration_issues[:] = [
                    issue
                    for issue in integration_issues
                    if not str(issue).startswith(
                        "main_sop_source:flat_acceptance_failed:"
                    )
                ]
                _append_log(
                    "Main SOP flat source acceptance skipped: named_flat topology locked"
                )

            from ..utils.main_sop_transition_coherence import drop_misrouted_entry_conditions

            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop, _entry_route_patches = drop_misrouted_entry_conditions(
                main_journey_sop, _sop_text_for_fidelity
            )
            _audit_main_journey_mutator(
                "drop_misrouted_entry_conditions",
                _mutator_before,
                main_journey_sop,
                evidence="source entry condition and existing consent/reject exits",
                metadata={"patches": _entry_route_patches},
            )
            from ..utils.main_sop_transition_coherence import materialize_source_backed_work_order_condition

            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop, _work_order_patches = materialize_source_backed_work_order_condition(
                main_journey_sop,
                "\n".join((_sop_text_for_fidelity, _grounding_text_for_fidelity)),
            )
            _audit_main_journey_mutator(
                "materialize_source_backed_work_order_condition",
                _mutator_before,
                main_journey_sop,
                evidence="confirmed work-order condition and unique existing target",
                metadata={"patches": _work_order_patches},
            )
            from .step8_validation import (
                _extract_procedure_text_for_fidelity,
                collect_main_journey_validation_issues,
            )

            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop, _opening_seconds_patches = _remove_ungrounded_opening_seconds(
                main_journey_sop,
                "\n".join((
                    _extract_procedure_text_for_fidelity(_sop_text_for_fidelity),
                    _grounding_text_for_fidelity,
                )),
            )
            _audit_main_journey_mutator(
                "remove_ungrounded_opening_seconds",
                _mutator_before,
                main_journey_sop,
                evidence="original SOP and confirmed answers lack the generated opening duration",
                metadata={"patches": _opening_seconds_patches},
            )

            _main_preflight_issues = collect_main_journey_validation_issues(
                main_journey_sop,
                sop_text=_extract_procedure_text_for_fidelity(
                    _sop_text_for_fidelity
                ),
                grounding_text=_grounding_text_for_fidelity,
                semantic_map=_semantic_map_for_fidelity,
            )
            context["step8_main_preflight_issues"] = _main_preflight_issues[:40]
            integration_issues[:] = _refresh_main_preflight_integration_issues(
                integration_issues,
                _main_preflight_issues[:24],
            )
            _append_log(
                "Main SOP shared Step8/Step9 preflight: "
                + json.dumps(
                    {
                        "passed": not _main_preflight_issues,
                        "issues_count": len(_main_preflight_issues),
                        "issues": _main_preflight_issues[:12],
                    },
                    ensure_ascii=False,
                )
            )
            from ..pipeline.main_journey_compiler import select_main_journey_authority

            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop, main_journey_authority_audit = select_main_journey_authority(
                main_journey_sop,
                context.get("main_journey_shadow"),
                authority_config=(
                    sys_cfg.get("api3_main_journey_authority", {})
                    if isinstance(sys_cfg, dict)
                    else {}
                ),
            )
            _audit_main_journey_mutator(
                "select_main_journey_authority",
                _mutator_before,
                main_journey_sop,
                evidence="frozen shadow rollout gate",
                metadata=main_journey_authority_audit,
            )
            main_journey_authority_path = output_dir / "main_journey_authority.json"
            main_journey_authority_path.write_text(
                json.dumps(main_journey_authority_audit, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            assembled_files.append(str(main_journey_authority_path))
            context["main_journey_authority_audit"] = main_journey_authority_audit
            _shadow_preflight_records = []
            _shadow_contract_for_rework = _selected_shadow_rework_contract(
                context.get("main_journey_shadow"), main_journey_authority_audit
            )
            if isinstance(_shadow_contract_for_rework, dict):
                for issue in _shadow_contract_for_rework.get("preflight_issues") or []:
                    if not isinstance(issue, dict):
                        continue
                    code = str(issue.get("code") or "SHADOW_PREFLIGHT_FAILED")
                    issue_id = str(issue.get("issue_id") or f"shadow_{len(_shadow_preflight_records) + 1:03d}")
                    source_node_id = str(
                        issue.get("source_node_id")
                        or issue.get("state_id")
                        or issue.get("node_id")
                        or ""
                    )
                    target_node_id = str(
                        issue.get("target_node_id")
                        or issue.get("expected_target_id")
                        or ""
                    )
                    message = str(
                        issue.get("problem")
                        or issue.get("reason")
                        or issue.get("acceptance_check")
                        or code
                    )
                    record = {
                        **dict(issue),
                        "issue_id": issue_id,
                        "code": code,
                        "owner": "generation",
                        "repair_owner": "step3_rework",
                        "repairability": "automatic",
                        "message": message,
                        "problem": message,
                        "source_node_id": source_node_id,
                        "expected_target_id": target_node_id,
                        "affected_ids": [
                            item for item in (source_node_id, target_node_id) if item
                        ],
                        "allowed_ids": [
                            item for item in (source_node_id, target_node_id) if item
                        ],
                    }
                    _shadow_preflight_records.append(record)
                    integration_issues.append(
                        f"main_journey_shadow:[{code}] issue_id={issue_id} {message}"
                    )
            context["main_journey_shadow_preflight_records"] = _shadow_preflight_records
            _selected_shadow_allocation: Dict[str, Any] = {}
            if main_journey_authority_audit.get("selected_producer") == "shadow_compiler":
                _shadow_contract = context.get("main_journey_shadow")
                if isinstance(_shadow_contract, dict):
                    _selected_shadow_allocation = {
                        key: json.loads(json.dumps(_shadow_contract.get(key), ensure_ascii=False))
                        for key in (
                            "candidate_bundle",
                            "selection_plan",
                            "candidate_mappings",
                            "guideline_coverage_ledger",
                            "remaining_guidelines",
                            "needs_repair_candidate_ids",
                        )
                        if _shadow_contract.get(key) is not None
                    }
                    allocation_path = output_dir / "main_journey_guideline_allocation.json"
                    allocation_path.write_text(
                        json.dumps(_selected_shadow_allocation, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    assembled_files.append(str(allocation_path))
                    context["main_journey_guideline_allocation"] = _selected_shadow_allocation
            _append_log(
                "Main Journey authority: "
                + json.dumps(main_journey_authority_audit, ensure_ascii=False)
            )

            from ..utils.sop_hierarchy_semantics import (
                restore_conditional_scripts_in_journey,
                restore_confirmed_scripts_in_journey,
                validate_restored_chat_states,
            )

            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop, _script_restorations = restore_confirmed_scripts_in_journey(
                main_journey_sop,
                (main_backbone or {}).get("main_sop_nodes") or [],
            )
            _source_manifest = context.get("sop_requirement_manifest")
            if isinstance(_source_manifest, dict):
                main_journey_sop, conditional_restorations = restore_conditional_scripts_in_journey(
                    main_journey_sop, _source_manifest
                )
                _script_restorations.extend(conditional_restorations)
            _audit_main_journey_mutator(
                "restore_confirmed_source_scripts",
                _mutator_before,
                main_journey_sop,
                evidence="confirmed sopMarkdown fixed scripts",
                metadata={"restored_fields": _script_restorations},
            )
            if _script_restorations:
                _append_log(
                    "Restored confirmed fixed scripts on final Journey fields: "
                    + str(_script_restorations[:20])
                )

            from ..utils.journey_exit_polarity import (
                complete_source_choice_to_end,
                repair_generic_close_exits,
                repair_response_trigger_exits,
            )

            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop, choice_patches = complete_source_choice_to_end(
                main_journey_sop,
                context.get("sop_requirement_manifest")
                if isinstance(context.get("sop_requirement_manifest"), dict)
                else None,
            )
            _audit_main_journey_mutator(
                "complete_source_choice_to_end",
                _mutator_before,
                main_journey_sop,
                evidence="source-backed handoff or link fulfillment choice",
                metadata={"patches": choice_patches},
            )
            if choice_patches:
                _append_log("Main SOP source choice completion: " + "; ".join(choice_patches))

            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop, response_exit_patches = repair_response_trigger_exits(
                main_journey_sop,
                context.get("sop_requirement_manifest")
                if isinstance(context.get("sop_requirement_manifest"), dict)
                else None,
            )
            _audit_main_journey_mutator(
                "repair_response_trigger_exits",
                _mutator_before,
                main_journey_sop,
                evidence="conditional response cue and resolved customer outcome",
                metadata={"patches": response_exit_patches},
            )
            if response_exit_patches:
                _append_log("Main SOP response-trigger exits: " + "; ".join(response_exit_patches))
            _mutator_before = json.loads(json.dumps(main_journey_sop, ensure_ascii=False))
            main_journey_sop, close_exit_patches = repair_generic_close_exits(main_journey_sop)
            _audit_main_journey_mutator(
                "repair_generic_close_exits",
                _mutator_before,
                main_journey_sop,
                evidence="generated close edge and observable customer completion",
                metadata={"patches": close_exit_patches},
            )
            if close_exit_patches:
                _append_log("Main SOP generic close exits: " + "; ".join(close_exit_patches))
            _chat_state_issues = validate_restored_chat_states(
                main_journey_sop,
                (main_backbone or {}).get("main_sop_nodes") or [],
            )
            integration_issues.extend(
                f"chat_state:{issue}" for issue in _chat_state_issues
            )

            _mutator_audit_issues = validate_mutator_execution_records(
                _mutator_audit_records
            )
            serialized_main_sop = json.dumps(main_journey_sop, ensure_ascii=False, indent=2)
            _mutator_audit_path = output_dir / "main_sop_mutator_audit.json"
            write_json(
                {
                    "version": "1.0",
                    "runtime_step": "step8",
                    "owner_stage": "step8_local",
                    "registry": registered_main_journey_mutators(),
                    "executions": _mutator_audit_records,
                    "final_output_hash": journey_content_hash(json.loads(serialized_main_sop)),
                    "validation_issues": _mutator_audit_issues,
                },
                str(_mutator_audit_path),
            )
            assembled_files.append(str(_mutator_audit_path))
            _append_log(
                "Main SOP mutator audit written: "
                f"{_mutator_audit_path}; executions={len(_mutator_audit_records)} "
                f"issues={len(_mutator_audit_issues)}"
            )
            if _mutator_audit_issues:
                integration_issues.extend(
                    f"main_sop_mutator_audit:{issue}"
                    for issue in _mutator_audit_issues
                )

            main_journey_dir = agent_root / "02_journeys" / main_journey_name
            main_journey_dir.mkdir(parents=True, exist_ok=True)
            
            main_sop_file = main_journey_dir / "sop.json"
            main_sop_file.write_text(serialized_main_sop, encoding="utf-8")
            assembled_files.append(str(main_sop_file))
            _append_log(f"Generated main journey sop: {main_sop_file}")
            
            # 主 Journey 专属 guideline：quality path 下按需规划 1-5 条 state 级约束，
            # 同层/跨层去重在生成器内完成；失败或为空时回退纯引用全局规则的 stub。
            journey_scoped_guidelines: List[dict] = []
            _allocation = context.get("main_journey_guideline_allocation")
            if isinstance(_allocation, dict):
                journey_scoped_guidelines = [
                    dict(item)
                    for item in (_allocation.get("remaining_guidelines") or [])
                    if isinstance(item, dict)
                ]
                _needs_repair = [
                    str(item)
                    for item in (_allocation.get("needs_repair_candidate_ids") or [])
                    if str(item)
                ]
                if _needs_repair:
                    integration_issues.extend(
                        f"journey_candidate_needs_repair:{candidate_id}"
                        for candidate_id in _needs_repair
                    )
                _append_log(
                    "Main journey guidelines allocated from verified candidate ledger: "
                    f"remaining={len(journey_scoped_guidelines)} needs_repair={len(_needs_repair)}"
                )
            elif quality_pkg and not bool(context.get("mock_mode")):
                _jgl_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get(
                    "CoordinatorAgent"
                )
                _global_gl_list = (
                    (global_guidelines_data or {}).get("agent_guidelines") or []
                    if isinstance(global_guidelines_data, dict)
                    else []
                )
                # 语义路由种子透传：journey_rule_seeds 来自 step3 refined_sop.semantic_routing_map
                _jgl_ctx = context
                try:
                    _rm_text = (step3_dir / "step3_refined_main_sop.json").read_text(encoding="utf-8")
                    _rm_obj = json.loads(_rm_text)
                    if isinstance(_rm_obj, dict) and isinstance(_rm_obj.get("semantic_routing_map"), dict):
                        _jgl_ctx = dict(context)
                        _jgl_ctx["semantic_routing_map"] = _rm_obj["semantic_routing_map"]
                except Exception:
                    pass
                journey_scoped_guidelines, _jgl_notes = await generate_journey_scoped_guidelines(
                    main_journey_sop,
                    _global_gl_list,
                    llm_agent=_jgl_agent,
                    context=_jgl_ctx,
                    journey_name=main_journey_name,
                )
                if _jgl_notes:
                    _append_log("Main journey guidelines: " + "; ".join(_jgl_notes[:6]))
                if not journey_scoped_guidelines:
                    journey_scoped_guidelines, seed_notes = build_journey_guidelines_from_seeds(
                        main_journey_sop,
                        (_jgl_ctx.get("semantic_routing_map") or {}),
                        _global_gl_list,
                        journey_name=main_journey_name,
                    )
                    _append_log("Main journey guideline seed fallback: " + "; ".join(seed_notes[:6]))
                _journey_guideline_source = str(
                    context.get("raw_main_sop_text")
                    or context.get("sop")
                    or context.get("step1_main_sop_file")
                    or context.get("source_main_sop_markdown")
                    or context.get("main_sop_markdown")
                    or ""
                )
                _journey_guideline_grounding = "\n".join(
                    part
                    for part in (
                        _journey_guideline_source,
                        clarification_answers_text(context.get("clarification_answers")),
                    )
                    if str(part or "").strip()
                )
                journey_scoped_guidelines, _journey_fact_notes = (
                    sanitize_guideline_literal_facts(
                        journey_scoped_guidelines,
                        grounded_text=_journey_guideline_grounding,
                    )
                )
                journey_scoped_guidelines, vague_notes = filter_vague_guidelines(
                    journey_scoped_guidelines
                )
                if vague_notes:
                    _append_log(
                        "Main journey vague guidelines removed: "
                        + json.dumps(vague_notes[:6], ensure_ascii=False)
                    )
                if not journey_scoped_guidelines:
                    journey_scoped_guidelines, seed_notes = build_journey_guidelines_from_seeds(
                        main_journey_sop,
                        (_jgl_ctx.get("semantic_routing_map") or {}),
                        _global_gl_list,
                        journey_name=main_journey_name,
                    )
                    _append_log("Main journey guideline post-filter fallback: " + "; ".join(seed_notes[:6]))
                if _journey_fact_notes:
                    _append_log(
                        "Main journey guideline literal-fact grounding: "
                        + "; ".join(_journey_fact_notes[:8])
                    )
            main_guidelines = _build_main_journey_guidelines(
                main_journey_name, global_guidelines_data, journey_scoped_guidelines
            )
            main_guidelines = normalize_sop_guidelines_payload(main_guidelines)
            main_guidelines_file = main_journey_dir / "sop_guidelines.json"
            main_guidelines_file.write_text(json.dumps(main_guidelines, ensure_ascii=False, indent=2), encoding="utf-8")
            assembled_files.append(str(main_guidelines_file))
            _append_log(f"Generated main journey guidelines: {main_guidelines_file}")
        else:
            integration_issues.append("主SOP主干不存在，跳过主Journey生成")
        
        metadata_out = agent_root / "00_agent_base" / "agent_metadata.json"
        target_market = _infer_target_market(
            context.get("business_desc", ""),
            primary_language,
            str(context.get("business_scenario") or ""),
            agent_name=agent_name,
        )
        primary_use_case = _infer_primary_use_case(
            context.get("business_desc", ""),
            primary_language,
            str(context.get("business_scenario") or ""),
            agent_name=agent_name,
        )
        tone = "Professional, empathetic, and compliance-first." if primary_language == "en-US" else "专业、真诚、合规优先"
        # Variables：仅保留可绑定到全局 agent guideline 的少量 agent 级变量。
        if not variables_on:
            merged_variables = []
        elif scenario_variable_mode:
            blueprint_variables = [
                dict(item)
                for item in (context_element_doc or {}).get("variable_candidates", [])
                if isinstance(item, dict)
            ]
            confirmed_variables = context.get("confirmed_scenario_variables")
            if confirmed_variables is None:
                merged_variables = blueprint_variables
            else:
                from ..utils.scenario_variable_contract import select_confirmed_candidates

                merged_variables, selection_issues = select_confirmed_candidates(
                    confirmed_variables, blueprint_variables
                )
                if selection_issues:
                    context["scenario_variable_candidate_issues"] = list(dict.fromkeys([
                        *(context.get("scenario_variable_candidate_issues") or []),
                        *selection_issues,
                    ]))
        else:
            extracted_vars = extract_variables_from_sop_context(
                sop_text=str(
                    context.get("source_main_sop_markdown")
                    or context.get("sop")
                    or context.get("main_sop_markdown")
                    or ""
                ),
                nodes=_ensure_list((main_backbone or {}).get("main_sop_nodes")),
                questions=_ensure_list(context.get("questions")),
                business_desc=str(context.get("business_desc") or ""),
                business_scenario=str(context.get("business_scenario") or ""),
                use_case=str(context.get("use_case") or context.get("business_desc") or ""),
            )
            seed_vars = step3_agent_level_variables or _build_runtime_variables(
                primary_language,
                business_desc=str(context.get("business_desc") or ""),
                business_scenario=str(context.get("business_scenario") or ""),
            )
            merged_variables = _merge_semantic_items(
                extracted_vars,
                _merge_semantic_items(
                    seed_vars,
                    local_semantic_variables,
                    id_keys=("title", "name", "variable_id", "id"),
                    title_key="title",
                ),
                id_keys=("title", "name", "variable_id", "id"),
                title_key="title",
            )
        if scenario_variable_mode:
            runtime_variables = []
        elif variables_on and quality_pkg:
            # 质量路径保留规划/抽取的 variables，不因暂未引用而被裁剪为空。
            var_file_map = build_variable_file_map_from_agent_root(agent_root)
            runtime_variables = normalize_agent_variables_output(merged_variables, file_map=var_file_map)
        elif variables_on:
            runtime_variables = filter_and_normalize_agent_variables_from_root(
                merged_variables,
                agent_root,
            )
        else:
            runtime_variables = []
        runtime_variables = enrich_variable_values_with_rules(runtime_variables)
        _variable_values_cfg = dict(
            (sys_cfg.get("variable_values_enrichment", {}) or {})
        )
        _vars_need_llm = any(
            not (isinstance(item.get("values"), list) and item.get("values"))
            for item in runtime_variables
            if isinstance(item, dict)
        )
        if (
            variables_on
            and not scenario_variable_mode
            and quality_pkg
            and not bool(context.get("mock_mode"))
            and bool(_variable_values_cfg.get("use_llm", False))
            and _vars_need_llm
        ):
            llm_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get(
                "CoordinatorAgent"
            )
            runtime_variables, var_value_notes = await enrich_variable_values_via_llm(
                runtime_variables,
                llm_agent=llm_agent,
                context=context,
            )
            if var_value_notes:
                integration_issues.extend(var_value_notes[:5])
                _append_log("Variable values enrich: " + "; ".join(var_value_notes[:5]))
        metadata_payload = {
            "agent_id": f"{agent_name}_001",
            "agent_name": agent_name,
            "agent_description": _infer_agent_description(
                str(context.get("business_desc") or ""),
                primary_language,
                agent_name=agent_name,
            ),
            "target_market": target_market,
            "primary_use_case": primary_use_case,
            "tone": tone,
            "default_language": primary_language,
            "supported_languages": supported_languages,
            "runtime_enabled": True,
            "runtime_binding_name": f"{agent_name}_runtime",
            "status": "active",
            "default_priority": 5,
            "conversation_timeout": 3600,
            "playground_port": 8801,
            "variables": runtime_variables,
            "remark": "Generated by mining_agents step7 config_assembly",
        }
        metadata_out.parent.mkdir(parents=True, exist_ok=True)
        metadata_out.write_text(json.dumps(metadata_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        assembled_files.append(str(metadata_out))

        # retrievers 随 Tools/Variables 一同下线：legacy_elements_on=False 时固定空表
        merged_retrievers = (
            _merge_semantic_items(
                build_default_retrievers(primary_language),
                step3_agent_level_retrievers,
                id_keys=("id", "retriever_id"),
                title_key="title",
            )
            if legacy_elements_on
            else []
        )
        runtime_retrievers = normalize_retriever_list(merged_retrievers, primary_language)

        semantic_out = agent_root / "00_agent_base" / "agent_semantic.json"
        semantic_payload = {
            "agent_id": f"{agent_name}_001",
            "journey": {
                "description": primary_use_case,
            },
            "retrievers": runtime_retrievers,
            "variables": runtime_variables,
            "remark": "Semantic summary for runtime and design alignment",
        }
        semantic_out.parent.mkdir(parents=True, exist_ok=True)
        semantic_out.write_text(json.dumps(semantic_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        assembled_files.append(str(semantic_out))

        for tool in (step3_agent_level_tools if legacy_elements_on else []):
            tool_name = _extract_tool_name(tool, fallback=str(tool.get("tool_name") or tool.get("name") or "tool"))
            target = agent_root / "03_tools" / tool_name / "tool_meta.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(
                    {
                        "tools": [tool],
                        "variables": [],
                        "remark": "Step3 context_element_blueprint agent-level tool assembly",
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            assembled_files.append(str(target))

        _context_binding_before = (
            json.loads(main_sop_file.read_text(encoding="utf-8"))
            if main_sop_file is not None and main_sop_file.exists()
            else None
        )
        context_binding_issues = await _apply_context_element_bindings(
            agent_root,
            orchestrator=orchestrator,
            context=context,
        )
        # observation 元素已下线：跳过 observations 闭环补齐（避免重建 agent_observations.json）
        if generate_agent_observations_enabled(sys_cfg):
            context_binding_issues.extend(
                _normalize_agent_observations_for_context_filtering(agent_root, context=context)
            )
        _context_signal_cfg = dict(
            (sys_cfg.get("context_signal_quality_pass", {}) or {})
        )
        if bool(_context_signal_cfg.get("use_llm", False)):
            context_binding_issues.extend(
                await _refine_agent_context_signals_via_llm(
                    agent_root,
                    orchestrator=orchestrator,
                    context=context,
                )
            )
        context_binding_issues = [
            issue
            for issue in context_binding_issues
            if issue not in {"no tool bindings inferred"}
        ]
        if context_binding_issues:
            integration_issues.extend(context_binding_issues)
            _append_log("Context element binding issues: " + "; ".join(context_binding_issues[:20]))
        if isinstance(_context_binding_before, dict) and main_sop_file is not None and main_sop_file.exists():
            _context_binding_after = json.loads(main_sop_file.read_text(encoding="utf-8"))
            _audit_main_journey_mutator(
                "apply_context_element_bindings",
                _context_binding_before,
                _context_binding_after,
                evidence="context element blueprint and tool registry",
            )
            if _mutator_audit_records[-1].get("rolled_back"):
                main_sop_file.write_text(
                    json.dumps(_context_binding_after, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            write_json(
                {
                    "version": "1.0",
                    "runtime_step": "step8",
                    "owner_stage": "step8_local",
                    "registry": registered_main_journey_mutators(),
                    "executions": _mutator_audit_records,
                    "final_output_hash": journey_content_hash(_context_binding_after),
                    "validation_issues": validate_mutator_execution_records(
                        _mutator_audit_records
                    ),
                },
                str(_mutator_audit_path),
            )
        
        if include_observability:
            observability_out = agent_root / "00_agent_base" / "agent_observability.json"
            observability_payload = {
                "agent_id": f"{agent_name}_001",
                "observability": {
                    "enabled": True,
                    "track_metrics": ["response_time", "resolution_rate", "fallback_rate"],
                    "log_level": "INFO",
                },
            }
            observability_out.write_text(
                json.dumps(observability_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            assembled_files.append(str(observability_out))
        else:
            _append_log(
                "parlant_output.generate_agent_observability=false，组装时跳过 agent_observability.json"
            )
        
        # Bind source-backed fixed scripts directly to the owning Journey
        # state. Guideline bindings remain useful for global policy matching,
        # while this state link guarantees the exact SOP utterance survives
        # final projection even when no global guideline owns the script.
        if isinstance(main_journey_sop, dict) and all_canned_responses:
            fixed_by_node: Dict[str, List[str]] = {}
            for canned_item in all_canned_responses:
                if not isinstance(canned_item, dict):
                    continue
                source = canned_item.get("fixed_script_source")
                source_node = (
                    str(source.get("node_id") or "").strip()
                    if isinstance(source, dict)
                    else ""
                )
                canned_id = str(canned_item.get("canned_response_id") or "").strip()
                if source_node and canned_id:
                    fixed_by_node.setdefault(source_node, []).append(canned_id)
            if fixed_by_node:
                for state in main_journey_sop.get("sop_states") or []:
                    if not isinstance(state, dict):
                        continue
                    sid = str(state.get("state_id") or "").strip()
                    ids = fixed_by_node.get(sid) or []
                    if ids:
                        state["canned_responses"] = _append_unique_str(
                            state.get("canned_responses"), *ids
                        )
                _append_log(
                    "Main Journey fixed-script state bindings: "
                    + str(sum(len(v) for v in fixed_by_node.values()))
                )

        if all_canned_responses:
            seen_ids = set()
            unique_canned_responses = []
            for cr in all_canned_responses:
                cr_id = cr.get("canned_response_id", "")
                if cr_id and cr_id not in seen_ids:
                    seen_ids.add(cr_id)
                    unique_canned_responses.append(cr)

            unique_canned_responses, canned_sanitize_issues = _sanitize_global_canned_responses(
                unique_canned_responses,
                business_desc=str(context.get("business_desc") or ""),
                business_scenario=str(context.get("business_scenario") or ""),
                guidelines=(global_guidelines_data or {}).get("agent_guidelines") if isinstance(global_guidelines_data, dict) else [],
                sop_corpus=_main_sop_corpus_text(main_journey_sop, main_backbone),
            )
            if canned_sanitize_issues:
                integration_issues.extend(canned_sanitize_issues)
                _append_log(
                    "Global canned sanitized: "
                    + "; ".join(canned_sanitize_issues[:20])
                )

            if isinstance(global_guidelines_data, dict):
                reconciled_guidelines, unique_canned_responses, reference_notes = (
                    reconcile_and_prune_unbound_canned_references(
                        global_guidelines_data.get("agent_guidelines") or [],
                        unique_canned_responses,
                    )
                )
                global_guidelines_data = dict(global_guidelines_data)
                global_guidelines_data["agent_guidelines"] = reconciled_guidelines
                if reference_notes:
                    _append_log(
                        f"Global canned dangling references pruned: {reference_notes[:20]}"
                    )

                # canned 清洗可能删除元素并修改 guideline 绑定，必须在最终 canned 落盘前同步重写规则文件。
                rules_out = agent_root / "01_agent_rules" / "agent_guidelines.json"
                rules_out.write_text(
                    json.dumps(
                        _build_global_guidelines_output_payload(
                            global_guidelines_data,
                            agent_name=agent_name,
                            primary_language=primary_language,
                        ),
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )

            canned_quality_issues = _validate_global_canned_quality(
                unique_canned_responses,
                global_guidelines_data,
            )
            if canned_quality_issues:
                integration_issues.extend(canned_quality_issues)
                _append_log(
                    "Global canned quality issues: "
                    + "; ".join(canned_quality_issues)
                )
            
            canned_responses_out = agent_root / "01_agent_rules" / "agent_canned_responses.json"
            canned_responses_payload = normalize_agent_canned_responses_payload(
                {
                    "agent_id": f"{agent_name}_001",
                    "remark": (
                        f"Agent-level canned response templates for {agent_name.replace('_', ' ')}."
                        if primary_language == "en-US"
                        else f"{agent_name} Agent专属全局模板话术，跨所有SOP生效"
                    ),
                    "agent_canned_responses": unique_canned_responses,
                }
            )
            canned_responses_out.write_text(json.dumps(canned_responses_payload, ensure_ascii=False, indent=2), encoding="utf-8")
            assembled_files.append(str(canned_responses_out))
            _append_log(f"Generated agent canned responses: {canned_responses_out} ({len(unique_canned_responses)} items)")
        else:
            canned_responses_out = agent_root / "01_agent_rules" / "agent_canned_responses.json"
            canned_responses_out.parent.mkdir(parents=True, exist_ok=True)
            canned_responses_out.write_text(
                json.dumps(
                    {
                        "agent_id": f"{agent_name}_001",
                        "agent_canned_responses": [],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            assembled_files.append(str(canned_responses_out))
            _append_log("Generated empty agent canned responses array")

        # Main Journey files are written after the earlier child-package relation pass.
        # Reconcile every final Journey once more so no unbound canned survives assembly.
        journeys_root = agent_root / "02_journeys"
        if journeys_root.exists():
            for journey_dir in sorted(path for path in journeys_root.iterdir() if path.is_dir()):
                guideline_file = journey_dir / "sop_guidelines.json"
                canned_file = journey_dir / "sop_canned_responses.json"
                if not guideline_file.exists() or not canned_file.exists():
                    continue
                guideline_payload, guideline_error = _load_json_file(guideline_file)
                canned_payload, canned_error = _load_json_file(canned_file)
                if guideline_error or canned_error:
                    integration_issues.append(
                        f"journey canned binding parse failed: {journey_dir.name}: "
                        f"{guideline_error or canned_error}"
                    )
                    continue
                if not isinstance(guideline_payload, dict) or not isinstance(canned_payload, dict):
                    continue
                reconciled_guidelines, reconciled_canned, reference_notes = (
                    reconcile_and_prune_unbound_canned_references(
                        guideline_payload.get("sop_scoped_guidelines") or [],
                        canned_payload.get("sop_canned_responses") or [],
                    )
                )
                guideline_payload["sop_scoped_guidelines"] = reconciled_guidelines
                canned_payload["sop_canned_responses"] = reconciled_canned
                guideline_file.write_text(
                    json.dumps(
                        normalize_sop_guidelines_payload(guideline_payload),
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                canned_file.write_text(
                    json.dumps(_sanitize_canned_payload_texts(canned_payload), ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                if reference_notes:
                    _append_log(
                        f"Journey canned binding reconciled ({journey_dir.name}): "
                        + "; ".join(reference_notes[:20])
                    )

        # Ensure each tool directory has a minimal implementation placeholder.
        tools_root_for_impl = agent_root / "03_tools"
        for tool_meta_file in (tools_root_for_impl.rglob("tool_meta.json") if tools_root_for_impl.exists() else []):
            try:
                tool_data, _ = _load_json_file(tool_meta_file)
                tool_data = tool_data or {}
                tool_name = _extract_tool_name(tool_data, fallback=tool_meta_file.parent.name)
                impl_file = tool_meta_file.parent / "tool_impl.py"
                if not impl_file.exists():
                    impl_file.write_text(_make_tool_impl_placeholder(tool_name), encoding="utf-8")
                    assembled_files.append(str(impl_file))
            except Exception as e:
                integration_issues.append(f"tool_impl placeholder generate failed: {tool_meta_file}: {type(e).__name__}: {e}")

        if variables_on:
            if scenario_variable_mode:
                from ..utils.scenario_variable_binding import (
                    bind_scenario_variables,
                    journey_binding_quality_regressions,
                    prepare_canned_scenario_variables,
                )

                scenario_limit = int(
                    (sys_cfg.get("variable_extract") or {}).get("scenario_max_variables", 20)
                )
                before_variable_binding = (
                    json.loads(main_sop_file.read_text(encoding="utf-8"))
                    if main_sop_file is not None and main_sop_file.exists()
                    else None
                )
                scenario_candidates, canned_candidate_notes = prepare_canned_scenario_variables(
                    agent_root, merged_variables
                )
                runtime_variables, binding_report = bind_scenario_variables(
                    agent_root,
                    scenario_candidates,
                    max_variables=scenario_limit,
                )
                binding_report["canned_candidate_notes"] = canned_candidate_notes
                binding_report["candidate_decisions"] = [
                    {
                        "id": str(item.get("id") or ""),
                        "availability": str(item.get("availability") or "unknown"),
                        "availability_evidence": str(item.get("availability_evidence") or ""),
                        "source_evidence": str(item.get("source_evidence") or ""),
                        "source_marker": str(item.get("source_marker") or ""),
                        "source_span": str(item.get("source_span") or ""),
                        "binding_hint": str(item.get("binding_hint") or ""),
                    }
                    for item in scenario_candidates if isinstance(item, dict)
                ]
                binding_report["candidate_rejections"] = list(dict.fromkeys(
                    context.get("scenario_variable_candidate_issues") or []
                ))
                context["scenario_variable_binding_report"] = binding_report
                context["scenario_variable_binding_issues"] = list(dict.fromkeys([
                    *(
                        context.get("scenario_variable_candidate_issues") or []
                        if context.get("confirmed_scenario_variables") is not None else []
                    ),
                    *binding_report["issues"],
                ]))
                binding_report_path = output_dir / "scenario_variable_binding_report.json"
                binding_report_path.write_text(
                    json.dumps(binding_report, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                context["scenario_variable_binding_report_path"] = str(binding_report_path)
                variable_binding_notes = binding_report["issues"]
                if isinstance(before_variable_binding, dict):
                    after_variable_binding = json.loads(
                        main_sop_file.read_text(encoding="utf-8")
                    )
                    if journey_content_hash(before_variable_binding) != journey_content_hash(after_variable_binding):
                        quality_regressions = journey_binding_quality_regressions(
                            before_variable_binding,
                            after_variable_binding,
                            threshold=int((sys_cfg.get("main_sop_quality_gate") or {}).get("threshold", 85)),
                        )
                        if quality_regressions:
                            main_sop_file.write_text(
                                json.dumps(before_variable_binding, ensure_ascii=False, indent=2),
                                encoding="utf-8",
                            )
                            context["scenario_variable_binding_issues"].extend(quality_regressions)
                            binding_report["issues"] = list(dict.fromkeys([
                                *binding_report["issues"], *quality_regressions,
                            ]))
                            after_variable_binding = before_variable_binding
                        else:
                            _audit_main_journey_mutator(
                                "bind_scenario_variables",
                                before_variable_binding,
                                after_variable_binding,
                                evidence="SOP-grounded scenario variable binding report",
                                metadata={"bindings": binding_report["bindings"]},
                            )
                            if _mutator_audit_records[-1].get("rolled_back"):
                                main_sop_file.write_text(
                                    json.dumps(after_variable_binding, ensure_ascii=False, indent=2),
                                    encoding="utf-8",
                                )
                                context["scenario_variable_binding_issues"].append(
                                    "journey_variable_binding_mutation_rejected"
                                )
                                runtime_variables = []
                    _context_binding_after = after_variable_binding
                    binding_report_path.write_text(
                        json.dumps(binding_report, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
            else:
                runtime_variables, variable_binding_notes = bind_and_filter_agent_variables(
                    runtime_variables,
                    agent_root,
                    binding_specs=merged_variables,
                )
            metadata_payload["variables"] = runtime_variables
            metadata_out.write_text(
                json.dumps(metadata_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            semantic_payload["variables"] = runtime_variables
            semantic_out.write_text(
                json.dumps(semantic_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            _append_log(
                "Variable binding/filter: "
                + json.dumps(
                    {
                        "retained": len(runtime_variables),
                        "notes": variable_binding_notes[:30],
                    },
                    ensure_ascii=False,
                )
            )

        if main_sop_file is not None and main_sop_file.exists():
            _source_manifest = context.get("sop_requirement_manifest")
            if isinstance(_source_manifest, dict):
                before_conditional_restore = json.loads(
                    main_sop_file.read_text(encoding="utf-8")
                )
                after_conditional_restore, conditional_patches = (
                    restore_conditional_scripts_in_journey(
                        before_conditional_restore, _source_manifest
                    )
                )
                if conditional_patches:
                    _audit_main_journey_mutator(
                        "restore_confirmed_source_scripts",
                        before_conditional_restore,
                        after_conditional_restore,
                        evidence="confirmed SOP conditional speech after variable binding",
                        metadata={"restored_fields": conditional_patches},
                    )
                    if _mutator_audit_records[-1].get("rolled_back"):
                        integration_issues.append("conditional_script_restoration_rejected")
                    else:
                        main_sop_file.write_text(
                            json.dumps(after_conditional_restore, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
            before_description = json.loads(main_sop_file.read_text(encoding="utf-8"))
            description_source = str(
                context.get("raw_main_sop_text")
                or context.get("source_main_sop_markdown")
                or context.get("main_sop_markdown")
                or context.get("sop")
                or ""
            )
            description_diagnostics: Dict[str, str] = {}
            description_text = await generate_main_journey_description(
                before_description,
                source_text=description_source,
                business_context=str(context.get("business_scenario") or ""),
                business_label=str(context.get("business_desc") or ""),
                primary_language=primary_language,
                llm_agent=(orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get("CoordinatorAgent"))
                if is_question_confirm_quality_path(context) else None,
                diagnostics=description_diagnostics,
            )
            context["main_journey_description_generation"] = description_diagnostics
            _append_log("Main Journey description generation: " + json.dumps(description_diagnostics, ensure_ascii=False))
            after_description = apply_main_journey_description(
                before_description, description=description_text,
            )
            if journey_content_hash(before_description) != journey_content_hash(after_description):
                from ..utils.scenario_variable_binding import journey_binding_quality_regressions

                description_regressions = journey_binding_quality_regressions(
                    before_description,
                    after_description,
                    threshold=int((sys_cfg.get("main_sop_quality_gate") or {}).get("threshold", 85)),
                )
                if description_regressions:
                    integration_issues.extend(description_regressions)
                    _append_log("Main Journey description rejected: " + "; ".join(description_regressions))
                else:
                    _audit_main_journey_mutator(
                        "finalize_main_journey_description",
                        before_description,
                        after_description,
                        evidence="final assembled graph stages and original SOP",
                    )
                    if not _mutator_audit_records[-1].get("rolled_back"):
                        main_sop_file.write_text(
                            json.dumps(after_description, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
                        _context_binding_after = after_description
                        _append_log("Main Journey description finalized after variable binding")

            final_sop_data = json.loads(main_sop_file.read_text(encoding="utf-8"))
            prior_sop_data = (
                _context_binding_after
                if isinstance(_context_binding_before, dict)
                else json.loads(serialized_main_sop)
            )
            if journey_content_hash(prior_sop_data) != journey_content_hash(final_sop_data):
                _audit_main_journey_mutator(
                    "finalize_main_sop_assembly",
                    prior_sop_data,
                    final_sop_data,
                    evidence="final assembled SOP file",
                )
                if _mutator_audit_records[-1].get("rolled_back"):
                    main_sop_file.write_text(
                        json.dumps(final_sop_data, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    integration_issues.append("main_sop_final_assembly_mutation_rejected")
            final_sop_hash = journey_content_hash(final_sop_data)
            write_json(
                {
                    "version": "1.0",
                    "runtime_step": "step8",
                    "owner_stage": "step8_local",
                    "registry": registered_main_journey_mutators(),
                    "executions": _mutator_audit_records,
                    "final_output_hash": final_sop_hash,
                    "validation_issues": validate_mutator_execution_records(
                        _mutator_audit_records
                    ),
                },
                str(_mutator_audit_path),
            )
            _append_log(f"Main SOP final assembly audit sealed: {final_sop_hash}")

        assembly_report_lines = [
            "# Step 7: 配置组装报告",
            "",
            f"- 时间: {datetime.now().isoformat()}",
            f"- 输出目录: `{parlant_root}`",
            f"- Agent: `{agent_name}`",
            f"- 主Journey: `{main_journey_name}`",
            f"- 整合文件数: {len(assembled_files)}",
            f"- 问题数: {len(integration_issues)}",
            "",
            "## 整合来源",
            "",
            f"- Step1目录: `{step1_dir}`",
            f"- Step2(兼容旧目录): `{step2_legacy_dir}`",
            f"- Step3目录: `{step3_dir}`",
            f"- Step4目录: `{step4_dir}`",
            f"- Step5目录: `{step5_dir if step5_dir.exists() else '不存在'}`",
            f"- Step6目录: `{step6_dir if step6_dir.exists() else '不存在'}`",
            "",
            "## Journey链接关系",
            "",
            f"- 主Journey: `{main_journey_name}`",
            f"- 分支Journey数: {sum(len(v) for v in branch_journey_map.values())}",
            f"- 边缘Journey数: {sum(len(v) for v in edge_journey_map.values())}",
            "",
            "## 整合产物",
            "",
        ] + [f"- `{p}`" for p in assembled_files]
        
        if integration_issues:
            assembly_report_lines.extend([
                "",
                "## 整合问题",
                "",
            ] + [f"- {x}" for x in integration_issues])
        
        step7_report = output_dir / "step7_assembly_report.md"
        write_markdown("\n".join(assembly_report_lines) + "\n", str(step7_report))
        
        _append_archive(
            "output_written",
            {
                "assembled_files_count": len(assembled_files),
                "integration_issues_count": len(integration_issues),
                "parlant_root": str(parlant_root),
                "agent_name": agent_name,
                "agent_name_explicit": agent_name_explicit,
                "main_journey_name": main_journey_name,
                "branch_journey_count": sum(len(v) for v in branch_journey_map.values()),
                "edge_journey_count": sum(len(v) for v in edge_journey_map.values()),
            },
        )
        _append_log("Step7 completed")

        # Step8（配置组装）返工门控：
        # - 支持按整合问题数量触发回跳（默认回 Step5）
        gate_cfg = (sys_cfg.get("step8_assembly_gate", {}) or {})
        gate_enabled = bool(gate_cfg.get("enabled", True))
        main_only = bool(gate_cfg.get("rework_on_main_integration_only", True))
        max_issues = int(gate_cfg.get("max_integration_issues", 0))
        configured_rework_restart_step = int(gate_cfg.get("rework_restart_step", 5))
        max_rework_rounds = int(gate_cfg.get("max_rework_rounds", 1))
        rework_integration_issues = _integration_issues_for_rework(
            integration_issues,
            main_only=main_only,
        )
        rework_restart_step = _select_step8_rework_restart_step(
            rework_integration_issues,
            configured_step=configured_rework_restart_step,
        )
        rework_required = bool(
            gate_enabled and len(rework_integration_issues) > max_issues
        )
        journey_rework_defects = [
            str(item).strip()
            for item in rework_integration_issues
            if str(item).strip()
        ][:24] if rework_required else []
        
        return {
            "output_files": [str(step7_report), str(parlant_root)] + assembled_files,
            "parlant_config_package": str(parlant_root),
                "journey_rework_defects": journey_rework_defects,
                "journey_rework_defect_records": _shadow_preflight_records,
                "step7_graph_review": context.get("step7_graph_review") or {},
                "metadata": {
                "step": 8,
                "agent_name": agent_name,
                "agent_name_explicit": agent_name_explicit,
                "main_journey_name": main_journey_name,
                "assembled_files_count": len(assembled_files),
                "integration_issues_count": len(integration_issues),
                "main_integration_issues_count": len(rework_integration_issues),
                "rework_required": rework_required,
                "rework_restart_step": rework_restart_step,
                "max_rework_rounds": max_rework_rounds,
                    "journey_rework_defects": journey_rework_defects,
                    "journey_rework_defect_records": _shadow_preflight_records,
                    "step7_graph_review": context.get("step7_graph_review") or {},
                "main_journey_authority": context.get("main_journey_authority_audit") or {},
                "rework_reason": (
                    f"Step8 main integration issues too many: "
                    f"{len(rework_integration_issues)} > {max_issues}"
                    if rework_required
                    else ""
                ),
            },
        }
    except Exception as e:
        _append_log(f"Step7 failed: {type(e).__name__}: {e}")
        _append_archive(
            "error",
            {"error": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc()},
        )
        raise
