from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict, List
from datetime import datetime
from uuid import uuid4

from src.mining_agents.engine import build_core_engine
from src.mining_agents.utils.model_name_resolver import ensure_dotenv_loaded
from src.mining_agents.utils.logger import logger
from src.mining_agents.utils.language_utils import (
    get_primary_language,
    normalize_language_token,
    parse_supported_languages,
    uses_pipeline_llm_language_rewrite,
)
from src.mining_agents.pipeline.translation import (
    normalize_agent_json_files_language,
    sop_language_rewrite_integrity_issues,
)
from src.mining_agents.steps.step8_validation import (
    _check_payload_language,
    _check_variable_identifiers,
)
from src.mining_agents.utils.business_text_utils import (
    build_api_business_text_bundle,
    dedupe_business_text,
)
from src.mining_agents.utils.text_health import (
    normalize_payload_text_health,
    normalize_text_health,
)
from src.mining_agents.utils.sentence_shape import (
    has_dangling_quote,
    looks_truncated_sentence,
)
from src.mining_agents.utils.canned_reference_integrity import (
    prune_dangling_canned_guideline_references,
)
from src.mining_agents.utils.question_confirm_context import API3_QUALITY_PROFILE
from src.mining_agents.utils.parlant_resume_seed import (
    build_main_sop_backbone_from_markdown,
    build_main_sop_markdown_from_text,
    build_answers_document,
    collapse_unreferenced_flow_groups,
    resolve_step1_main_sop_raw_for_seed,
    write_step1_step2_seed_files,
)
from src.mining_agents.utils.sop_document_parser import (
    classify_sop_structure,
    normalize_sop_line_breaks,
    parse_sop_document,
)
from src.mining_agents.utils.sop_requirement_manifest import (
    build_requirement_manifest,
    extract_requirement_candidates_via_llm,
    merge_llm_requirement_candidates,
    source_sha256,
)
from src.mining_agents.utils.sop_input_bundle import (
    build_sop_input_bundle,
    exclude_clarifications_conflicting_with_source_routes,
)
from src.mining_agents.utils.sop_source_completion import (
    apply_source_completion_answers,
    is_source_completion_question,
)
from src.mining_agents.utils.api3_targeted_repair import (
    TargetedDefinitionRepairError,
    apply_targeted_definition_delta,
)
from src.mining_agents.utils.final_definition_audit import (
    attach_generator_quality_summary,
    audit_final_definition,
)
from src.mining_agents.utils.final_definition_playback import (
    build_requirement_playback_scenarios,
)
from .final_sop_gate import evaluate_production_gate
from .final_definition_projection import (
    FinalDefinitionProjectionError,
    finalize_definition_for_response,
    project_generated_elements_to_definition,
)
from .final_sop_response_shape import trim_grouped_flat_final_sop_for_api
from .config_paths import describe_system_config_resolution, resolve_system_config_path
from .publication_schema import (
    ensure_valid_final_sop_v2,
    project_final_sop_v2,
    snapshot_v2_invariants,
    validate_translation_invariants,
)


def resolve_api3_source_parse_mode(
    original_parse_mode: str,
    *,
    source_mode: str,
    resolved_inline_flow: bool,
) -> str:
    """Keep mixed documents mixed when API3 normalizes its source mode."""

    original = str(original_parse_mode or "").strip().lower()
    if original == "hierarchy_inline_mixed":
        return original
    if source_mode == "hierarchy":
        return "hierarchy_clean"
    return "inline_flow" if resolved_inline_flow else "flat"


def resolve_api3_source_structure_mode(
    confirmed_document: Any,
    evidence_document: Any,
    *,
    requested_mode: str = "auto",
    resolved_inline_flow: bool = False,
) -> str:
    """Keep explicit numbered source structure across a normalized markdown copy."""
    if resolved_inline_flow:
        return "flat"
    mode = classify_sop_structure(
        confirmed_document.nodes, requested_mode=requested_mode
    )
    if str(requested_mode or "auto").strip().lower() != "auto" or mode != "flat":
        return mode
    from src.mining_agents.utils.sop_flat_stage_compiler import has_flat_topology_lock

    if has_flat_topology_lock(confirmed_document.nodes):
        return mode
    if (
        (evidence_document.parse_diagnostics or {}).get("structure_classifier")
        != "numbered_action_blocks_v1"
    ):
        return mode
    source_ids = [
        str(node.get("node_id") or "")
        for node in evidence_document.nodes if isinstance(node, dict)
    ]
    confirmed_ids = [
        str(node.get("node_id") or "")
        for node in confirmed_document.nodes if isinstance(node, dict)
    ]
    return "hierarchy" if source_ids and confirmed_ids == source_ids else mode


def _prefer_numbered_source_over_expanded_markdown(
    confirmed_sop: str, source_sop: str
) -> tuple[str, int, int]:
    """Recover source node boundaries when stale sopMarkdown exploded them."""
    if not confirmed_sop.strip() or not source_sop.strip() or confirmed_sop == source_sop:
        return confirmed_sop, 0, 0
    source_doc = parse_sop_document(source_sop)
    if (source_doc.parse_diagnostics or {}).get("structure_classifier") != "numbered_action_blocks_v1":
        return confirmed_sop, 0, 0
    confirmed_doc = parse_sop_document(confirmed_sop)
    source_count = len(source_doc.nodes)
    confirmed_count = len(confirmed_doc.nodes)
    if not source_count or confirmed_count <= source_count * 2:
        return confirmed_sop, 0, 0
    malformed = any(
        re.search(r"\*\*(?:执行动作|固定话术|处理分支)", str(node.get("node_name") or ""))
        or (
            str(node.get("hierarchy_kind") or "") == "bullet_indent"
            and "→ 节点" in str(node.get("node_key_info") or "")
        )
        for node in confirmed_doc.nodes
    )
    return (source_sop, confirmed_count, source_count) if malformed else (confirmed_sop, 0, 0)


def activate_api3_main_journeys(final_sop: Dict[str, Any]) -> None:
    """在接口 3 返回前激活主 Journey，保留分支的草稿状态。"""

    for journey in final_sop["journeys"]["journeys"]:
        if journey["sop_type"] == "main" and journey["status"] == "draft":
            journey["status"] = "alive"


def apply_api3_main_journey_trigger(final_sop: Dict[str, Any], agent_scenario: str) -> None:
    """Set the published main Journey trigger from the API scenario."""

    triggers = {
        "inbound": "当客户主动发起对话时，则激活本journey的第一个节点的执行。",
        "outbound": "主动激活本journey的第一个节点的执行，不需要任何条件",
    }
    trigger = triggers.get(agent_scenario)
    if trigger is None:
        return
    for journey in final_sop["journeys"]["journeys"]:
        if journey["sop_type"] == "main":
            journey["triggers"] = [trigger]


def sanitize_question_confirm_questions(
    questions: List[Dict[str, str]],
) -> tuple[List[Dict[str, str]], List[Dict[str, Any]]]:
    """Normalize confirmed Q&A without changing or discarding its meaning."""

    cleaned: List[Dict[str, str]] = []
    reports: List[Dict[str, Any]] = []
    for index, item in enumerate(questions or []):
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or "").strip()
        answer = str(item.get("answer") or "").strip()
        row = {"question": question, "answer": answer}
        if answer and (looks_truncated_sentence(answer) or has_dangling_quote(answer)):
            reports.append(
                {
                    "index": index,
                    "question": question[:120],
                    "reason": "confirmed_answer_shape_warning",
                    "preserved": True,
                }
            )
        cleaned.append(row)
    return cleaned, reports


def _api3_language_context(raw_supported_languages: str) -> Dict[str, Any]:
    """Separate API3's canonical generation language from its output language."""
    raw_parts = [
        part.strip()
        for part in str(raw_supported_languages or "").replace("，", ",").split(",")
        if part.strip()
    ]
    requested: List[str] = []
    for part in raw_parts:
        language = normalize_language_token(part) or part
        if language not in requested:
            requested.append(language)
    if not requested:
        requested = parse_supported_languages(raw_supported_languages)
    final_primary = get_primary_language(requested)
    return {
        "context_supported_languages": "zh-CN",
        "supported_languages": ["zh-CN"],
        "primary_language": "zh-CN",
        "final_supported_languages": requested,
        "final_primary_language": final_primary,
        "requested_supported_languages": raw_supported_languages,
    }


def _win_long_path(path: Path) -> str:
    # Windows 默认 MAX_PATH=260，复制深层目录时可能触发 WinError 206。
    # 使用 \\?\ 前缀让底层文件 API 支持长路径。
    p = str(path.resolve())
    if os.name != "nt":
        return p
    if p.startswith("\\\\?\\"):
        return p
    if p.startswith("\\\\"):
        return f"\\\\?\\UNC\\{p[2:]}"
    return f"\\\\?\\{p}"


def _contains_winerror_206(exc: BaseException) -> bool:
    if isinstance(exc, OSError) and getattr(exc, "winerror", None) == 206:
        return True
    if isinstance(exc, shutil.Error):
        details = exc.args[0] if exc.args else []
        if isinstance(details, list):
            for item in details:
                if isinstance(item, tuple) and len(item) >= 3 and "WinError 206" in str(item[2]):
                    return True
    return "WinError 206" in str(exc)


def _build_step3_args(
    *,
    output_dir: str,
    business_desc: str,
    business_scenario: str,
    supported_languages: str,
    agent_name: str,
    step1_main_sop_file: str,
    questions: List[Dict[str, str]],
) -> argparse.Namespace:
    config_path = resolve_system_config_path()
    logger.info(
        "parlantmanager Step3 config resolution: {}",
        describe_system_config_resolution(),
    )
    return argparse.Namespace(
        business_desc=business_desc,
        business_scenario=business_scenario,
        step1_main_sop_file=step1_main_sop_file,
        questions=questions,
        excel_file=None,
        enable_private_data=False,
        output_dir=output_dir,
        config=str(config_path),
        env_file=None,
        execution_mode="pipeline",
        start_step=3,
        end_step=9,
        force_rerun=True,
        clean_output=False,
        max_parallel=1,
        verbose=False,
        debug=False,
        mode="real",
        skip_clarification=False,
        agent_name=agent_name,
        supported_languages=supported_languages,
    )


def _read_json_path(path: Path) -> Any:
    """读取任意 JSON 文件，缺失或损坏返回 None。"""
    if not path.exists() or not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _discover_agent_folder(output_root: Path) -> tuple[Path, str]:
    """定位 Step8 门禁产物中的 agent 文件夹，返回 (folder, package_source)。"""
    package_dir = output_root / "final_parlant_config"
    package_source = "final_parlant_config"
    if not package_dir.exists():
        # Step8 仅在校验通过时生成 final_parlant_config；失败时翻译草稿包。
        fallback = output_root / "parlant_agent_config"
        if fallback.exists():
            package_dir = fallback
            package_source = "parlant_agent_config"
        else:
            raise FileNotFoundError(
                f"final_parlant_config/parlant_agent_config not found under {output_root}"
            )

    agent_root = package_dir / "agents"
    folder = None
    if agent_root.exists():
        subdirs = [p for p in agent_root.iterdir() if p.is_dir()]
        if subdirs:
            folder = subdirs[0]
    if folder is None:
        folder = package_dir
    return folder, package_source


def _read_agent_json(folder: Path, rel: str) -> Any:
    """读取 agent 文件夹下某个 JSON 文件，缺失或损坏返回 None。"""
    return _read_json_path(folder / rel)


def _locate_main_journey_dir(folder: Path) -> Path | None:
    """定位主 journey 目录：优先 sop_type==main，其次目录名含 main，再次首个 journey。"""
    journeys_root = folder / "02_journeys"
    if not journeys_root.exists():
        return None
    sop_files = sorted(journeys_root.rglob("sop.json"))
    fallback: Path | None = None
    for sop_path in sop_files:
        try:
            payload = json.loads(sop_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        if str(payload.get("sop_type") or "").strip().lower() == "main":
            return sop_path.parent
        if fallback is None and "main" in sop_path.parent.name.lower():
            fallback = sop_path.parent
        if fallback is None:
            fallback = sop_path.parent
    return fallback


def _read_main_journey_sop(folder: Path) -> Dict[str, Any]:
    """返回主 journey 的 sop.json（单个对象）。优先 sop_type==main，其次目录名含 main。"""
    journey_dir = _locate_main_journey_dir(folder)
    if journey_dir is None:
        return {}
    payload = _read_json_path(journey_dir / "sop.json")
    return payload if isinstance(payload, dict) else {}


def _read_main_journey_guidelines(folder: Path) -> Dict[str, Any]:
    """返回主 journey 的 sop_guidelines.json（journey 级规则 + 全局引用说明）。"""
    journey_dir = _locate_main_journey_dir(folder)
    if journey_dir is None:
        return {}
    payload = _read_json_path(journey_dir / "sop_guidelines.json")
    return payload if isinstance(payload, dict) else {}


def _aggregate_tools(folder: Path) -> Dict[str, Any]:
    """聚合所有 03_tools/*/tool_meta.json 为单个 {tools, variables, remark}。"""
    tools_root = folder / "03_tools"
    tools: List[Any] = []
    variables: List[Any] = []
    remark = "Step3 context_element_blueprint agent-level tool assembly"
    if tools_root.exists():
        for meta_path in sorted(tools_root.rglob("tool_meta.json")):
            try:
                payload = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            tools.extend(t for t in (payload.get("tools") or []) if isinstance(t, dict))
            variables.extend(v for v in (payload.get("variables") or []) if isinstance(v, dict))
            if isinstance(payload.get("remark"), str) and payload["remark"].strip():
                remark = payload["remark"]
    return {"tools": tools, "variables": variables, "remark": remark}


def _build_grouped_flat_final_sop(
    output_root: Path,
    *,
    agent_folder: Path | None = None,
) -> Dict[str, Any]:
    """按元素类型分组导出扁平 final_sop（原样保留 Step7 落盘字段，不做接口清洗）。"""
    folder = agent_folder
    if folder is None:
        folder, _package_source = _discover_agent_folder(output_root)

    agent_payload = _read_agent_json(folder, "00_agent_base/agent_metadata.json") or {}
    variables_list: List[Any] = []
    if isinstance(agent_payload, dict):
        raw_vars = agent_payload.get("variables")
        if isinstance(raw_vars, list):
            variables_list = [v for v in raw_vars if isinstance(v, dict)]
        # agent 段不重复携带 variables（权威落点 final_sop.variables）
        agent_payload = {k: v for k, v in agent_payload.items() if k != "variables"}
    if not variables_list:
        semantic = _read_agent_json(folder, "00_agent_base/agent_semantic.json") or {}
        if isinstance(semantic, dict) and isinstance(semantic.get("variables"), list):
            variables_list = [v for v in semantic.get("variables") or [] if isinstance(v, dict)]
    # 产物契约：agent / journeys / guidelines / canned_responses / variables；
    # Tools/Glossary/Observation/Retrievers 仍下线。
    # guidelines 统一收敛为单对象，分两类：
    #   agent_guidelines      = 全局规则库（目标 ~20 条，scope=global）
    #   sop_scoped_guidelines = 主 Journey 专属规则（目标 ~5 条，scope=journey，
    #                           与全局互补不重合，内容来自 02_journeys/<main>/sop_guidelines.json）。
    guidelines_payload = _read_agent_json(folder, "01_agent_rules/agent_guidelines.json") or {}
    merged_guidelines: Dict[str, Any] = dict(guidelines_payload) if isinstance(guidelines_payload, dict) else {}
    journey_guidelines_payload = _read_main_journey_guidelines(folder)
    sop_scoped = (
        journey_guidelines_payload.get("sop_scoped_guidelines")
        if isinstance(journey_guidelines_payload, dict)
        else None
    )
    scoped_guidelines = (
        [g for g in sop_scoped if isinstance(g, dict)] if isinstance(sop_scoped, list) else []
    )
    agent_guidelines = [
        g
        for g in merged_guidelines.get("agent_guidelines") or []
        if isinstance(g, dict)
    ]
    canned_path = folder / "01_agent_rules" / "agent_canned_responses.json"
    if canned_path.exists():
        canned_payload = _read_agent_json(
            folder, "01_agent_rules/agent_canned_responses.json"
        ) or {}
    else:
        canned_payload = {"agent_canned_responses": []}
    canned_items = (
        canned_payload.get("agent_canned_responses")
        if isinstance(canned_payload, dict)
        else None
    )
    combined_guidelines, reconciled_canned, reference_notes = (
        prune_dangling_canned_guideline_references(
            [*agent_guidelines, *scoped_guidelines],
            canned_items if isinstance(canned_items, list) else [],
        )
    )
    agent_guideline_count = len(agent_guidelines)
    merged_guidelines["agent_guidelines"] = combined_guidelines[:agent_guideline_count]
    merged_guidelines["sop_scoped_guidelines"] = combined_guidelines[agent_guideline_count:]
    if isinstance(canned_payload, dict) and isinstance(canned_items, list):
        canned_payload = dict(canned_payload)
        canned_payload["agent_canned_responses"] = reconciled_canned
    if reference_notes:
        logger.warning(
            f"question-confirm response pruned dangling canned references: {reference_notes[:20]}"
        )
    return {
        "agent": agent_payload,
        "journeys": _read_main_journey_sop(folder),
        "guidelines": merged_guidelines,
        "canned_responses": canned_payload,
        "variables": {
            "variables": variables_list,
            "remark": "Generated variables for main journey runtime slots",
        },
    }


def _build_untranslated_final_sop_from_available_package(
    output_root: Path,
) -> tuple[Dict[str, Any], Path]:
    """Build an untranslated V2 payload from the selected available package."""

    agent_folder, _package_source = _discover_agent_folder(output_root)
    payload = _build_publication_v2_from_agent(
        output_root,
        agent_folder=agent_folder,
    )
    return payload, agent_folder


def _build_publication_v2_from_agent(
    output_root: Path,
    *,
    agent_folder: Path,
) -> Dict[str, Any]:
    legacy_payload = trim_grouped_flat_final_sop_for_api(
        _build_grouped_flat_final_sop(output_root, agent_folder=agent_folder)
    )
    return ensure_valid_final_sop_v2(project_final_sop_v2(legacy_payload))


def _build_gate_info(output_root: Path, *, context: Dict[str, Any]) -> Dict[str, Any]:
    """汇聚上线门控信号：校验/合规/打包来源 → productionReady 结论 + 原因。"""
    try:
        _folder, package_source = _discover_agent_folder(output_root)
    except FileNotFoundError:
        package_source = ""

    # StepManager's combined Step8 result is authoritative for both resume and
    # release gating. Keep the validation-only file as a legacy compatibility
    # fallback for older persisted runs.
    context_metadata = context.get("metadata")
    if (
        isinstance(context.get("passed"), bool)
        and isinstance(context_metadata, dict)
        and "main_pipeline_failed" in context_metadata
    ):
        report = {"passed": context["passed"], "metadata": context_metadata}
    else:
        report = _read_json_path(output_root / "step7_config_assembly" / "result.json")
        if not isinstance(report, dict):
            report = _read_json_path(output_root / "step8_validation" / "result.json")
    validation_passed = bool(report.get("passed")) if isinstance(report, dict) else False

    compliance_warnings = list(context.get("compliance_warnings") or [])
    compliance_gate_passed = not compliance_warnings
    if compliance_warnings:
        # 合规告警视为不可直接上线：与 validationPassed 一并下压。
        validation_passed = False
    if context.get("rework_budget_exhausted"):
        # 某个质量门明确要求返工但预算已耗尽，不能把后续 HTTP 200 误判为可上线。
        validation_passed = False

    meta = report.get("metadata") if isinstance(report, dict) and isinstance(report.get("metadata"), dict) else {}
    frozen_audit = meta.get("frozen_mutation_audit") or {}
    structural_passed = validation_passed and frozen_audit.get("passed", True) is True
    source_contract_issues = int(meta.get("source_contract_issues") or 0)
    main_backbone_issues = int(meta.get("main_backbone_issues") or 0)
    semantic_passed = bool(
        validation_passed
        and source_contract_issues == 0
        and main_backbone_issues == 0
    )
    runtime_ready = bool(context.get("runtime_ready", False))
    runtime_level = str(
        context.get("runtime_capability_level")
        or ("simulated" if context.get("mock_mode") else "configuration_only")
    )
    evaluation = evaluate_production_gate(
        {
            "validationPassed": validation_passed,
            "packageSource": package_source,
            "complianceGatePassed": compliance_gate_passed,
            "gatePolicyVersion": str(
                context.get("gate_policy_version")
                or os.getenv("API3_GATE_POLICY_VERSION")
                or "api3-gate-v1-compat"
            ),
            "structuralPassed": structural_passed,
            "semanticPassed": semantic_passed,
            "runtimeCapabilityLevel": runtime_level,
            "runtimeReady": runtime_ready,
            "translationPassed": True,
            "projectionPassed": False,
        }
    )

    gate: Dict[str, Any] = {
        key: value for key, value in evaluation.items() if key != "reasons"
    }
    if evaluation["reasons"]:
        gate["productionReadyReasons"] = evaluation["reasons"]
    gate["validationPassed"] = validation_passed
    gate["packageSource"] = package_source
    gate["complianceGatePassed"] = compliance_gate_passed
    gate["requestedOutputLanguage"] = str(
        context.get("final_primary_language") or context.get("primary_language") or ""
    )
    gate["actualOutputLanguage"] = ""
    rework_required = bool(meta.get("rework_required", False))
    assembly_meta = (
        meta.get("assembly_metadata")
        if isinstance(meta.get("assembly_metadata"), dict)
        else {}
    )
    authority_audit = (
        meta.get("main_journey_authority")
        if isinstance(meta.get("main_journey_authority"), dict)
        else assembly_meta.get("main_journey_authority") or {}
    )
    gate["generatorQualitySummary"] = {
        "qualityScore": meta.get("quality_score"),
        "packageQualityScore": meta.get("package_quality_score"),
        "scorePolicyVersion": meta.get("score_policy_version"),
        "variableContractIssueCount": meta.get("variable_contract_issues", 0),
        "reworkRequired": rework_required,
        "reworkRestartStep": (
            meta.get("rework_restart_step") if rework_required else None
        ),
        "frozenPackageUnchanged": frozen_audit.get("passed"),
        "shadowComparison": meta.get("main_journey_shadow_comparison") or {},
        "mainJourneyAuthority": authority_audit,
        "manualInterventionRequired": bool(
            meta.get("manual_intervention_required", False)
        ),
        "manualInterventionDefects": list(
            meta.get("manual_intervention_defects") or []
        )[:20],
    }
    repair_attempt_count = sum(
        int(value or 0) for value in (context.get("rework_counts") or {}).values()
    )
    effective_rework_rounds = sum(
        int(value or 0)
        for value in (context.get("effective_rework_rounds") or {}).values()
    )
    ineffective_rework_attempts = sum(
        int(value or 0)
        for value in (context.get("ineffective_rework_attempts") or {}).values()
    )
    if repair_attempt_count or effective_rework_rounds or ineffective_rework_attempts:
        gate["repairAttemptCount"] = repair_attempt_count
        gate["effectiveReworkRounds"] = effective_rework_rounds
        gate["ineffectiveReworkAttempts"] = ineffective_rework_attempts
        gate["pipelineReworkRounds"] = int(
            context.get("pipeline_rework_rounds", 0) or 0
        )
    if compliance_warnings:
        gate["complianceWarnings"] = compliance_warnings
    if context.get("rework_budget_exhausted"):
        gate["reworkBudgetExhausted"] = True
        gate["reworkExhaustedSteps"] = list(
            context.get("rework_exhausted_steps") or []
        )
        gate["pipelineReworkRounds"] = int(
            context.get("pipeline_rework_rounds", 0) or 0
        )
    if isinstance(report, dict):
        samples = meta.get("issue_samples")
        if isinstance(samples, dict) and samples:
            gate["issueSamples"] = samples
    return gate


def _refresh_gate_decision(gate: Dict[str, Any]) -> Dict[str, Any]:
    """Re-evaluate after translation/projection while retaining diagnostics."""
    evaluation = evaluate_production_gate(gate)
    gate.update({key: value for key, value in evaluation.items() if key != "reasons"})
    if evaluation["reasons"]:
        gate["productionReadyReasons"] = evaluation["reasons"]
    else:
        gate.pop("productionReadyReasons", None)
    return gate


def _apply_final_audit_to_gate(gate: Dict[str, Any], final_audit: Dict[str, Any]) -> None:
    gate["structuralPassed"] = bool(final_audit["structural_passed"])
    gate["semanticPassed"] = bool(
        gate.get("semanticPassed", False) and final_audit["semantic_passed"]
    )
    gate["runtimeReady"] = bool(final_audit["runtime_ready"])
    gate["runtime_ready"] = gate["runtimeReady"]
    gate["finalAudit"] = {
        "openIssueIds": list(final_audit.get("open_issue_ids") or []),
        "runtimeBlockerCount": len(final_audit.get("runtime_blockers") or []),
        "playback": list(final_audit.get("playback") or []),
        "variableIssues": [
            str(item.get("evidence") or item.get("problem") or "")
            for item in (final_audit.get("issues") or [])
            if isinstance(item, dict)
            and str(item.get("issue_id") or "").startswith("scenario_variable_")
        ],
    }
    gate["variableIssues"] = list(dict.fromkeys([
        *[str(issue) for issue in (gate.get("variableIssues") or []) if str(issue)],
        *gate["finalAudit"]["variableIssues"],
    ]))
    if not (final_audit["structural_passed"] and final_audit["semantic_passed"]):
        gate["validationPassed"] = False
        summary = gate.setdefault("generatorQualitySummary", {})
        summary["reworkRequired"] = True
        if summary.get("reworkRestartStep") is None:
            summary["reworkRestartStep"] = 3
    _refresh_gate_decision(gate)


def _attach_failed_gate_diagnostics(
    *,
    gate: Dict[str, Any],
    output_root: Path,
    task_id: str,
    run_id: str,
    persist_artifacts: bool,
) -> Dict[str, Any]:
    """Attach diagnostics for a non-production-ready package without blocking the response."""

    if gate.get("productionReady", False) or persist_artifacts:
        return gate
    diagnostics_path = _persist_failed_diagnostics(
        output_root,
        task_id=task_id,
        run_id=run_id,
        gate=gate,
    )
    gate["diagnosticsPath"] = diagnostics_path
    return gate


def _persist_pipeline_output(
    output_root: Path,
) -> None:
    """best-effort 将临时管线产物复制到持久目录；失败仅记录日志，不影响主结果返回。"""
    project_root = Path(__file__).resolve().parents[1]
    base = (project_root / "output" / "parlantmanager_api_runs").resolve()
    run_key = uuid4().hex
    persist_dir = base / f"question_confirm_{run_key}"
    # 预判 Windows 长路径：以实际最长落盘文件路径为基准，必要时改用更短目录避免 WinError 206。
    try:
        longest_rel = max(
            (str(p.relative_to(output_root)) for p in output_root.rglob("*") if p.is_file()),
            key=len,
            default="",
        )
    except Exception:
        longest_rel = ""
    projected_deep_path = persist_dir / "pipeline_output" / longest_rel
    if os.name == "nt" and len(str(projected_deep_path.resolve())) >= 240:
        persist_dir = (project_root / "output" / "_q" / run_key[:10]).resolve()
    persist_dir.mkdir(parents=True, exist_ok=False)
    pipeline_out = persist_dir / "pipeline_output"
    try:
        shutil.copytree(_win_long_path(output_root), _win_long_path(pipeline_out), dirs_exist_ok=True)
    except Exception as e:
        import logging

        if _contains_winerror_206(e):
            fallback_dir = (project_root / "output" / "_short" / f"qc_{run_key}").resolve()
            try:
                fallback_dir.mkdir(parents=True, exist_ok=False)
                shutil.copytree(
                    _win_long_path(output_root),
                    _win_long_path(fallback_dir / "pipeline_output"),
                    dirs_exist_ok=True,
                )
            except Exception as fallback_err:
                logging.getLogger(__name__).warning(
                    "persist_artifacts failed after WinError 206 fallback: %s: %s",
                    type(fallback_err).__name__,
                    fallback_err,
                )
        else:
            logging.getLogger(__name__).warning(
                "persist_artifacts failed: %s: %s", type(e).__name__, e
            )


def _persist_failed_diagnostics(
    output_root: Path,
    *,
    task_id: str,
    run_id: str,
    gate: Dict[str, Any],
) -> str:
    """Keep a small failed-run bundle after TemporaryDirectory cleanup."""

    project_root = Path(__file__).resolve().parents[1]
    digest = hashlib.sha1(f"{task_id}:{run_id}".encode("utf-8")).hexdigest()[:10]
    diagnostic_dir = project_root / "output" / "api3_diagnostics" / f"run_{digest}"
    diagnostic_dir.mkdir(parents=True, exist_ok=True)

    candidates = [
        output_root / "step7_config_assembly" / "result.json",
        output_root / "step7_config_assembly" / "package_manifest.json",
        output_root / "step8_validation" / "result.json",
        output_root / "step8_validation" / "step8_compliance_certificate.json",
        output_root / "step8_validation" / "step8_validation_report.md",
        output_root / "step7_config_assembly" / "main_sop_repair_audit.json",
        output_root / "step7_config_assembly" / "main_sop_mutator_audit.json",
        output_root / "step7_config_assembly" / "scenario_variable_binding_report.json",
        output_root / "step7_config_assembly" / "step7_assembly_report.md",
    ]
    candidates.extend((output_root / "logs").glob("step8/*"))
    candidates.extend((output_root / "logs").glob("step9/*"))
    candidates.extend(output_root.glob("parlant_agent_config/agents/**/*.json"))
    candidates.extend(
        output_root.glob("translated_final_sop_config/agents/**/*.json")
    )
    copied: List[str] = []
    seen_sources: set[Path] = set()
    for source in candidates:
        if not source.is_file():
            continue
        source_key = source.resolve()
        if source_key in seen_sources:
            continue
        seen_sources.add(source_key)
        relative = source.relative_to(output_root)
        target = diagnostic_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied.append(str(relative))

    summary = {
        "generated_at": datetime.now().isoformat(),
        "task_id": task_id,
        "run_id": run_id,
        "gate": gate,
        "copied_files": copied,
    }
    (diagnostic_dir / "diagnostic_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return str(diagnostic_dir)


def _persist_success_diagnostics(
    final_sop: Dict[str, Any],
    gate: Dict[str, Any],
    *,
    task_id: str,
    run_id: str,
    diagnostic_root: Path | None = None,
    output_root: Path | None = None,
) -> str:
    """Keep a compact comparable record for successful API3 runs."""
    root = diagnostic_root or Path(__file__).resolve().parents[1] / "output" / "api3_diagnostics"
    digest = hashlib.sha1(f"{task_id}:{run_id}".encode("utf-8")).hexdigest()[:10]
    diagnostic_dir = root / f"run_{digest}"
    diagnostic_dir.mkdir(parents=True, exist_ok=True)
    references: Dict[str, List[str]] = {}
    reference_pattern = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")

    def collect(value: Any, location: str) -> None:
        for variable_id in reference_pattern.findall(str(value or "")):
            locations = references.setdefault(variable_id, [])
            if location not in locations:
                locations.append(location)

    journey_section = final_sop.get("journeys") or {}
    journeys = journey_section.get("journeys") or [] if isinstance(journey_section, dict) else []
    transitions = []
    for journey in journeys:
        if not isinstance(journey, dict):
            continue
        journey_id = str(journey.get("id") or "")
        for state in journey.get("states") or []:
            if not isinstance(state, dict):
                continue
            state_id = str(state.get("id") or "")
            collect(state.get("chat_state"), f"journey:{journey_id}:{state_id}:chat_state")
            transitions.extend(item for item in state.get("transitions") or [] if isinstance(item, dict))
    guideline_section = final_sop.get("guidelines") or {}
    for guideline in guideline_section.get("guidelines") or [] if isinstance(guideline_section, dict) else []:
        if not isinstance(guideline, dict):
            continue
        guideline_id = str(guideline.get("id") or "")
        for field in ("condition", "action"):
            collect(guideline.get(field), f"guideline:{guideline_id}:{field}")
    canned_section = final_sop.get("canned_responses") or {}
    for response in canned_section.get("responses") or [] if isinstance(canned_section, dict) else []:
        if isinstance(response, dict):
            collect(response.get("template"), f"canned:{response.get('id') or ''}:template")
    variable_section = final_sop.get("variables") or {}
    variables = variable_section.get("variables") or [] if isinstance(variable_section, dict) else []
    binding_report = _read_json_path(
        output_root / "step7_config_assembly" / "scenario_variable_binding_report.json"
    ) if output_root is not None else {}
    graph_bytes = json.dumps(journeys, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    summary = {
        "generated_at": datetime.now().isoformat(),
        "task_id": task_id,
        "run_id": run_id,
        "agent_name": str((final_sop.get("agent") or {}).get("name") or ""),
        "gate": {
            "productionReady": gate.get("productionReady"),
            "validationPassed": gate.get("validationPassed"),
            "generatorQualitySummary": gate.get("generatorQualitySummary") or {},
        },
        "variable_summary": [
            {
                "id": str(item.get("id") or item.get("name") or ""),
                "value_source": str((item.get("metadata") or {}).get("value_source") or ""),
                "availability": str((item.get("metadata") or {}).get("availability") or ""),
                "references": references.get(str(item.get("id") or item.get("name") or ""), []),
            }
            for item in variables if isinstance(item, dict)
        ],
        "candidate_summary": {
            "candidate_count": binding_report.get("candidate_count", 0),
            "retained_count": binding_report.get("retained_count", 0),
            "candidate_ids": [
                str(item.get("id") or "")
                for item in binding_report.get("candidate_decisions") or []
                if isinstance(item, dict) and item.get("id")
            ],
            "rejected_ids": binding_report.get("rejected_ids") or [],
            "duplicate_aliases": binding_report.get("duplicate_aliases") or [],
            "issues": binding_report.get("issues") or [],
        },
        "journey_summary": {
            "journey_count": len(journeys),
            "descriptions": [
                {"id": str(item.get("id") or ""), "description": str(item.get("description") or "")}
                for item in journeys if isinstance(item, dict)
            ],
            "transition_count": len(transitions),
            "transition_variable_binding_count": sum(
                bool(reference_pattern.search(str(item.get("condition") or "")) or item.get("variable_conditions"))
                for item in transitions
            ),
            "graph_sha256": hashlib.sha256(graph_bytes).hexdigest(),
        },
    }
    (diagnostic_dir / "diagnostic_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return str(diagnostic_dir)


def _first_agent_folder(package_dir: Path) -> Path:
    agents_dir = package_dir / "agents"
    if agents_dir.exists():
        agent_dirs = sorted(path for path in agents_dir.iterdir() if path.is_dir())
        if agent_dirs:
            return agent_dirs[0]
    return package_dir


def _set_translated_package_language_metadata(
    agent_folder: Path,
    *,
    primary_language: str,
    supported_languages: List[str],
) -> None:
    metadata_path = agent_folder / "00_agent_base" / "agent_metadata.json"
    metadata = _read_json_path(metadata_path)
    if not isinstance(metadata, dict):
        return
    metadata["default_language"] = primary_language
    metadata["supported_languages"] = supported_languages
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


async def _translate_generated_elements_after_step9(
    output_root: Path,
    *,
    context: Dict[str, Any],
    orchestrator: Any,
    validate_translation: bool = True,
) -> tuple[Dict[str, Any], List[str], Path]:
    """Build the Step9 target-language copy of the selected canonical package."""
    source_agent, package_source = _discover_agent_folder(output_root)
    source_publication = _build_publication_v2_from_agent(
        output_root,
        agent_folder=source_agent,
    )
    source_invariants = snapshot_v2_invariants(source_publication)
    target_language = str(
        context.get("final_primary_language")
        or context.get("primary_language")
        or "zh-CN"
    )
    target_languages = list(
        context.get("final_supported_languages") or [target_language]
    )
    if not uses_pipeline_llm_language_rewrite(target_language):
        return source_publication, [], source_agent

    source_package = output_root / package_source
    translated_package = output_root / "translated_final_sop_config"
    if translated_package.exists():
        shutil.rmtree(translated_package, ignore_errors=True)
    shutil.copytree(source_package, translated_package)
    translated_agent = _first_agent_folder(translated_package)

    original_sop = _read_main_journey_sop(source_agent) if validate_translation else None
    await normalize_agent_json_files_language(
        translated_agent,
        target_language,
        orchestrator=orchestrator,
        allow_llm_rewrite=not bool(context.get("mock_mode")),
    )
    _set_translated_package_language_metadata(
        translated_agent,
        primary_language=target_language,
        supported_languages=target_languages,
    )

    issues: List[str] = []
    if validate_translation:
        translated_sop = _read_main_journey_sop(translated_agent)
        if isinstance(original_sop, dict) and isinstance(translated_sop, dict):
            issues.extend(
                sop_language_rewrite_integrity_issues(
                    translated_sop,
                    original_sop,
                    primary_language=target_language,
                )
            )
        else:
            issues.append("translated main Journey is missing or invalid")

    payload = _build_publication_v2_from_agent(
        output_root,
        agent_folder=translated_agent,
    )
    invariant_issues = validate_translation_invariants(
        source_invariants,
        snapshot_v2_invariants(payload),
    )
    if invariant_issues:
        raise RuntimeError("; ".join(invariant_issues))
    if validate_translation:
        issues.extend(
            _check_payload_language(
                payload,
                file_path=translated_package,
                primary_language=target_language,
            )
        )
        variables_section = payload.get("variables")
        variables = (
            variables_section.get("variables", [])
            if isinstance(variables_section, dict)
            else []
        )
        issues.extend(_check_variable_identifiers(variables, translated_package))
    return payload, list(dict.fromkeys(issues)), translated_agent


async def run_step3_to_step9_and_get_final_sop(
    *,
    business_desc: str,
    business_scenario: str,
    supported_languages: str,
    agent_name: str,
    agent_id: str,
    agent_scenario: str = "",
    confirmed_variables: List[Dict[str, Any]] | None = None,
    step1_main_sop_file: str,
    questions: List[Dict[str, str]],
    source_sop_text: str = "",
    task_id: str = "",
    persist_artifacts: bool = False,
    industry: str = "",
    industry_desc: str = "",
    use_case: str = "",
    use_case_desc: str = "",
    region: str = "",
    sop_structure_mode: str = "auto",
) -> tuple[Dict[str, Any], Dict[str, Any]]:
    ensure_dotenv_loaded()

    text_payload, text_health_reports = normalize_payload_text_health(
        {
            "business_desc": business_desc,
            "business_scenario": business_scenario,
            "industry": industry,
            "industry_desc": industry_desc,
            "use_case": use_case,
            "use_case_desc": use_case_desc,
            "region": region,
            "questions": questions,
        },
        path="question_confirm",
    )
    business_desc = text_payload["business_desc"]
    business_scenario = text_payload["business_scenario"]
    industry = text_payload["industry"]
    industry_desc = text_payload["industry_desc"]
    use_case = text_payload["use_case"]
    use_case_desc = text_payload["use_case_desc"]
    region = text_payload["region"]
    questions = text_payload["questions"]
    questions, question_health_reports = sanitize_question_confirm_questions(questions)
    if question_health_reports:
        text_health_reports.extend(
            {**item, "path": f"question_confirm.questions[{item.get('index')}].answer"}
            for item in question_health_reports
        )
    if text_health_reports:
        logger.warning(
            "API3 text health normalized input fields: {}",
            [item.get("path") for item in text_health_reports[:20]],
        )

    api_texts = build_api_business_text_bundle(
        industry=industry,
        industry_desc=industry_desc,
        use_case=use_case,
        use_case_desc=use_case_desc,
    )
    if not (business_desc or "").strip():
        business_desc = api_texts["business_desc"]
    if not (business_scenario or "").strip():
        business_scenario = api_texts["business_scenario"]

    resolved_raw_sop = resolve_step1_main_sop_raw_for_seed(step1_main_sop_file)
    resolved_raw_sop, raw_sop_health_report = normalize_text_health(resolved_raw_sop)
    if raw_sop_health_report.get("changed"):
        text_health_reports.append(
            {**raw_sop_health_report, "path": "question_confirm.step1_main_sop"}
        )
    raw_sop = normalize_sop_line_breaks(resolved_raw_sop)
    resolved_evidence_sop = resolve_step1_main_sop_raw_for_seed(
        source_sop_text or step1_main_sop_file
    )
    resolved_evidence_sop, evidence_sop_health_report = normalize_text_health(
        resolved_evidence_sop
    )
    if evidence_sop_health_report.get("changed"):
        text_health_reports.append(
            {**evidence_sop_health_report, "path": "question_confirm.source_sop"}
        )
    if text_health_reports:
        logger.warning(
            "API3 text health normalization reports: {}",
            [
                {
                    "path": item.get("path"),
                    "repair": item.get("repair"),
                }
                for item in text_health_reports[:20]
            ],
        )
    evidence_sop = normalize_sop_line_breaks(resolved_evidence_sop)
    raw_sop, source_completion_audit = apply_source_completion_answers(
        raw_sop,
        questions,
    )
    evidence_sop, evidence_completion_audit = apply_source_completion_answers(
        evidence_sop,
        questions,
    )
    raw_sop, expanded_count, source_count = _prefer_numbered_source_over_expanded_markdown(
        raw_sop, evidence_sop
    )
    if expanded_count:
        source_completion_audit = evidence_completion_audit
        logger.warning(
            "API3 rejected expanded sopMarkdown in favor of numbered source SOP: "
            "nodes={} source_nodes={}",
            expanded_count,
            source_count,
        )
    if source_completion_audit.get("issues") or evidence_completion_audit.get("issues"):
        logger.warning(
            "API3 source-completion warnings: {}",
            json.dumps(
                source_completion_audit.get("issues")
                or evidence_completion_audit.get("issues"),
                ensure_ascii=False,
            ),
        )
    if source_completion_audit.get("applied"):
        logger.info(
            "API3 applied confirmed source-completion definitions: count={}",
            source_completion_audit.get("applied"),
        )
    if raw_sop != resolved_raw_sop:
        escaped_line_break_count = resolved_raw_sop.count("\\n") + resolved_raw_sop.count("\\r")
        logger.info(
            f"Step3 normalized escaped SOP line breaks "
            f"escaped_count={escaped_line_break_count} "
            f"actual_newlines={raw_sop.count(chr(10))}"
        )
    source_main_sop_markdown = build_main_sop_markdown_from_text(
        raw_sop, title="# Step1 主SOP（业务确认续跑）"
    )
    if not source_main_sop_markdown:
        raise ValueError("step1_main_sop_file must not be empty")
    source_document = parse_sop_document(
        raw_sop, title="# Step1 主SOP（业务确认续跑）"
    )
    evidence_document = parse_sop_document(
        evidence_sop, title="# Step1 主SOP（原始证据）"
    )
    questions, conflicting_answers = exclude_clarifications_conflicting_with_source_routes(
        questions, evidence_document.nodes
    )
    if conflicting_answers:
        logger.warning(
            "API3 ignored clarification answers that would fork explicit SOP routes: {}",
            conflicting_answers,
        )
    resolved_inline_flow = (
        evidence_document.parse_mode == "inline_flow"
        or source_document.parse_mode == "inline_flow"
        or any(
            str(node.get("hierarchy_kind") or "").strip().lower().startswith(
                "inline_flow"
            )
            for node in source_document.nodes
            if isinstance(node, dict)
        )
    )
    inline_flow_replan_required = False
    if evidence_document.parse_mode == "inline_flow":
        from src.mining_agents.utils.sop_inline_flow import (
            inline_flow_topology_status,
            source_unit_coverage,
        )

        evidence_ir = (evidence_document.parse_diagnostics or {}).get(
            "inline_flow_ir"
        ) or {}
        confirmed_coverage = source_unit_coverage(source_document.nodes, evidence_ir)
        confirmed_topology = inline_flow_topology_status(source_document.nodes)
        inline_flow_replan_required = not (
            confirmed_coverage.get("passed") and confirmed_topology.get("passed")
        )
        source_document.parse_diagnostics = {
            **(source_document.parse_diagnostics or {}),
            "inline_flow_confirmed_coverage": confirmed_coverage,
            "inline_flow_confirmed_topology": confirmed_topology,
            "inline_flow_replan_required": inline_flow_replan_required,
        }
        if inline_flow_replan_required:
            logger.warning(
                "Step3 inline_flow confirmed markdown is incomplete; replan from immutable SOP "
                "coverage={} reachable={}",
                confirmed_coverage.get("coverage"),
                confirmed_topology.get("reachable_ratio"),
            )
    source_mode = resolve_api3_source_structure_mode(
        source_document,
        evidence_document,
        requested_mode=sop_structure_mode,
        resolved_inline_flow=resolved_inline_flow,
    )
    source_document.hierarchy_detected = source_mode == "hierarchy"
    source_document.parse_mode = resolve_api3_source_parse_mode(
        source_document.parse_mode,
        source_mode=source_mode,
        resolved_inline_flow=resolved_inline_flow,
    )
    source_document.parse_diagnostics = {
        **(source_document.parse_diagnostics or {}),
        "excluded_constraint_nodes": (
            (source_document.parse_diagnostics or {}).get(
                "excluded_constraint_nodes", []
            )
            + (
                (evidence_document.parse_diagnostics or {}).get(
                    "excluded_constraint_nodes", []
                )
                if evidence_sop != raw_sop
                else []
            )
        ),
        "evidence_source_separate": bool(source_sop_text and evidence_sop != raw_sop),
        "structure_classifier": "explicit_source_structure_v2",
        "requested_structure_mode": str(sop_structure_mode or "auto").strip().lower(),
        "resolved_structure_mode": source_mode,
    }
    sop_input_bundle = build_sop_input_bundle(
        raw_sop,
        evidence_sop,
        questions,
        confirmed_document=source_document,
        evidence_document=evidence_document,
    )
    logger.info(
        "API3 SOP input reconciliation shadow status={} coverage={} confirmed_layout={} evidence_layout={}",
        (sop_input_bundle.get("reconciliation") or {}).get("status"),
        (sop_input_bundle.get("reconciliation") or {}).get("coverage"),
        (sop_input_bundle.get("confirmed_ir") or {}).get("primary_layout"),
        (sop_input_bundle.get("evidence_ir") or {}).get("primary_layout"),
    )
    source_backbone = build_main_sop_backbone_from_markdown(
        source_main_sop_markdown,
        sop_id="main_sop_source_backbone_from_confirmed_business",
    )
    if source_mode == "hierarchy":
        source_backbone = collapse_unreferenced_flow_groups(source_backbone)
        group_ids = source_backbone.get("structural_group_node_ids") or []
        if group_ids:
            confirmed_ir = sop_input_bundle.get("confirmed_ir") or {}
            confirmed_ir["nodes"] = [
                dict(node) for node in source_backbone["main_sop_nodes"]
            ]
            confirmed_ir["node_count"] = len(confirmed_ir["nodes"])
            confirmed_ir["structural_group_node_ids"] = list(group_ids)
    requirement_manifest = build_requirement_manifest(
        evidence_sop,
        source_mode=source_mode,
        nodes=(
            evidence_document.nodes
            if resolved_inline_flow
            else source_backbone.get("main_sop_nodes") or []
        ),
        parse_diagnostics=(
            evidence_document.parse_diagnostics
            if resolved_inline_flow
            else source_document.parse_diagnostics
        ),
    )
    main_sop_markdown = (
        evidence_document.normalized_markdown
        if inline_flow_replan_required
        and evidence_document.parse_mode == "inline_flow"
        else source_main_sop_markdown
    )
    planned_main_sop_markdown = ""
    planned_doc = None
    answers_document = build_answers_document(questions, business_desc)
    confirmed_answer_source = ""
    answer_requirements: list[Dict[str, Any]] = []
    business_desc_merged = dedupe_business_text(business_desc, business_scenario)

    with TemporaryDirectory(prefix="parlant_step3_") as tmp:
        output_root = Path(tmp)
        args = _build_step3_args(
            output_dir=str(output_root),
            business_desc=business_desc,
            business_scenario=business_scenario,
            supported_languages=supported_languages,
            agent_name=agent_name,
            step1_main_sop_file=step1_main_sop_file,
            questions=questions,
        )
        step_manager, orchestrator = build_core_engine(
            config_path=str(Path(args.config)),
            output_dir=str(args.output_dir),
            mode=str(args.mode),
            max_parallel=int(args.max_parallel),
            debug_mode=bool(args.debug),
        )
        api3_model_config = step_manager.config.get("api3_model") or {}
        reasoning_effort = str(api3_model_config.get("reasoning_effort") or "").strip().lower()
        if reasoning_effort:
            if reasoning_effort not in {"none", "low", "medium", "high", "xhigh"}:
                raise ValueError(f"Invalid api3_model.reasoning_effort: {reasoning_effort}")
            orchestrator.config["api3_reasoning_effort"] = reasoning_effort
        # 无层级格式 Procedure：先 LLM 规划骨架，再落盘 seed（与接口2一致）
        if args.mode != "mock":
            try:
                from src.mining_agents.utils.sop_llm_skeleton import (
                    maybe_plan_flat_sop_markdown,
                    should_plan_sop_skeleton_via_llm,
                )

                llm_agent = orchestrator.agents.get("GlobalRulesAgent")
                if llm_agent is None:
                    try:
                        llm_agent = await orchestrator.initialize_agent(
                            agent_type="GlobalRulesAgent",
                            agent_name="GlobalRulesAgent",
                        )
                    except Exception:
                        llm_agent = None
                if llm_agent is not None and not (
                    resolved_inline_flow and not inline_flow_replan_required
                ):
                    _planning_source = (
                        evidence_sop if inline_flow_replan_required else raw_sop
                    )
                    _plan_call = maybe_plan_flat_sop_markdown(
                        _planning_source,
                        agent=llm_agent,
                        title="# Step1 主SOP（业务确认续跑）",
                        business_desc=business_desc_merged,
                        business_scenario=str(business_scenario or ""),
                        context={"mock_mode": False},
                        mock_mode=False,
                        lock_text=evidence_sop,
                    )
                    _orch_cfg = getattr(orchestrator, "config", {}) or {}
                    _source_gate_cfg = (
                        (_orch_cfg.get("system_config") or {}).get("source_contract_gate") or {}
                        if isinstance(_orch_cfg, dict)
                        else {}
                    )
                    _parallel_contract = bool(
                        _source_gate_cfg.get("parallel_extract_for_flat", True)
                    )
                    _named_flat_early = False
                    if source_mode == "flat" and not resolved_inline_flow:
                        try:
                            from src.mining_agents.utils.sop_flat_stage_compiler import (
                                extract_explicit_flat_stages,
                            )

                            _named_flat_early = len(
                                extract_explicit_flat_stages(evidence_sop or raw_sop)
                            ) >= 3
                        except Exception:
                            _named_flat_early = False
                    if (
                        _parallel_contract
                        and source_mode == "flat"
                        and not resolved_inline_flow
                        and should_plan_sop_skeleton_via_llm(source_document)
                        and not _named_flat_early
                    ):
                        (_plan_result, _llm_requirements) = await asyncio.gather(
                            _plan_call,
                            extract_requirement_candidates_via_llm(
                                evidence_sop,
                                agent=llm_agent,
                                context={"mock_mode": False},
                            ),
                        )
                        requirement_manifest = merge_llm_requirement_candidates(
                            requirement_manifest,
                            evidence_sop,
                            _llm_requirements,
                        )
                        logger.info(
                            "Step3 Flat SOP 独立需求契约抽取完成: candidates={} accepted={}",
                            len(_llm_requirements),
                            (requirement_manifest.get("metrics") or {}).get(
                                "llm_candidates_accepted", 0
                            ),
                        )
                    else:
                        _plan_result = await _plan_call
                    planned_md, planned_doc, used_llm = _plan_result
                    _diag = (planned_doc.parse_diagnostics or {}) if planned_doc else {}
                    _topology_lock = bool(
                        _diag.get("named_flat_lock")
                        or _diag.get("flat_compiler_lock")
                        or _diag.get("flat_source_lock")
                    )
                    if (used_llm or _topology_lock) and planned_md:
                        main_sop_markdown = planned_md
                        planned_main_sop_markdown = planned_md
                        if _topology_lock:
                            logger.info(
                                "Step3 topology lock: using explicit stages without LLM skeleton"
                            )
                    elif (
                        inline_flow_replan_required
                        and planned_doc.parse_mode == "inline_flow"
                        and planned_md
                    ):
                        main_sop_markdown = planned_md
                        logger.warning(
                            "Step3 inline_flow topology planner did not produce a valid graph; "
                            "keep lossless source units instead of legacy confirmed markdown"
                        )
                elif resolved_inline_flow and not inline_flow_replan_required:
                    logger.info(
                        "Step3 inline_flow confirmed markdown passed coverage/topology checks; "
                        "reuse confirmed source graph without another planner call"
                    )
            except Exception as e:
                logger.warning("Step3 LLM SOP 骨架规划异常，使用确定性解析结果: {}", e)

            if llm_agent is not None and questions:
                confirmed_answer_source = "\n\n".join(
                    "\n".join(
                        (
                            f"## Confirmed clarification {index}",
                            f"Question: {str(item.get('question') or '').strip()}",
                            f"Confirmed answer: {str(item.get('answer') or '').strip()}",
                        )
                    )
                    for index, item in enumerate(questions, start=1)
                    if isinstance(item, dict)
                    and str(item.get("question") or "").strip()
                    and str(item.get("answer") or "").strip()
                    and not is_source_completion_question(item.get("question"))
                )
                if confirmed_answer_source.strip():
                    try:
                        answer_requirements = await extract_requirement_candidates_via_llm(
                            confirmed_answer_source,
                            agent=llm_agent,
                            context={
                                "mock_mode": False,
                                "source_type": "confirmed_clarification_answers",
                            },
                        )
                        requirement_manifest = merge_llm_requirement_candidates(
                            requirement_manifest,
                            confirmed_answer_source,
                            answer_requirements,
                            clarification_answers=True,
                        )
                        requirement_manifest["confirmed_answer_source_sha256"] = source_sha256(
                            confirmed_answer_source
                        )
                        logger.info(
                            "Step3 confirmed-answer requirements merged: candidates={} accepted_total={}",
                            len(answer_requirements),
                            (requirement_manifest.get("metrics") or {}).get(
                                "llm_candidates_accepted", 0
                            ),
                        )
                    except Exception as answer_requirement_error:
                        logger.warning(
                            "Step3 confirmed-answer requirement extraction failed: {}",
                            answer_requirement_error,
                        )

        main_sop_backbone = build_main_sop_backbone_from_markdown(
            main_sop_markdown, sop_id="main_sop_backbone_from_confirmed_business"
        )
        if source_mode == "hierarchy":
            main_sop_backbone = collapse_unreferenced_flow_groups(main_sop_backbone)
            if main_sop_backbone.get("structural_group_node_ids"):
                logger.info(
                    "Step3 kept non-executable SOP groups outside runtime graph: {}",
                    main_sop_backbone["structural_group_node_ids"],
                )
        main_sop_nodes = main_sop_backbone.get("main_sop_nodes") or []
        _lock_diag = (planned_doc.parse_diagnostics or {}) if planned_doc is not None else {}
        if planned_doc is not None and (
            _lock_diag.get("named_flat_lock")
            or _lock_diag.get("flat_compiler_lock")
            or _lock_diag.get("flat_source_lock")
        ):
            locked_nodes = [
                node for node in (planned_doc.nodes or []) if isinstance(node, dict)
            ]
            if locked_nodes:
                main_sop_backbone["main_sop_nodes"] = locked_nodes
                main_sop_nodes = locked_nodes
                evidence_nodes = [
                    node for node in evidence_document.nodes if isinstance(node, dict)
                ]
                use_bracketed_evidence = (
                    evidence_document.parse_mode == "bracketed_nodes"
                    and [str(node.get("node_id") or "") for node in evidence_nodes]
                    == [str(node.get("node_id") or "") for node in locked_nodes]
                )
                requirement_manifest = build_requirement_manifest(
                    evidence_sop,
                    source_mode="flat",
                    nodes=evidence_nodes if use_bracketed_evidence else locked_nodes,
                    parse_diagnostics=(
                        evidence_document.parse_diagnostics
                        if use_bracketed_evidence else planned_doc.parse_diagnostics
                    ),
                )
                if use_bracketed_evidence:
                    logger.info(
                        "Step3 bracketed source manifest kept explicit routes for {} nodes",
                        len(evidence_nodes),
                    )
                logger.info(
                    "Step3 named_flat lock: seed backbone nodes={}",
                    len(locked_nodes),
                )
        if confirmed_answer_source.strip() and answer_requirements:
            requirement_manifest = merge_llm_requirement_candidates(
                requirement_manifest,
                confirmed_answer_source,
                answer_requirements,
                clarification_answers=True,
            )
            requirement_manifest["confirmed_answer_source_sha256"] = source_sha256(
                confirmed_answer_source
            )
        if not main_sop_nodes:
            raise ValueError("step1_main_sop_file could not be parsed into SOP nodes")
        marker_candidates = int(
            (source_document.parse_diagnostics or {}).get("marker_candidates") or 0
        )
        if (
            source_mode == "hierarchy"
            and marker_candidates >= 10
            and len(main_sop_nodes) * 2 < marker_candidates
        ):
            logger.error(
                f"Step3 SOP hierarchy parse coverage too low "
                f"nodes={len(main_sop_nodes)} marker_candidates={marker_candidates}"
            )
            raise ValueError(
                "step1_main_sop_file hierarchy parse coverage too low; check escaped line breaks"
            )

        write_step1_step2_seed_files(
            output_root=output_root,
            main_sop_markdown=main_sop_markdown,
            main_sop_backbone=main_sop_backbone,
            answers_document=answers_document,
            business_desc=business_desc,
            business_scenario=business_scenario,
            source_main_sop_text=evidence_sop,
            source_main_sop_markdown=source_main_sop_markdown,
            planned_main_sop_markdown=planned_main_sop_markdown,
            source_mode=source_mode,
            requirement_manifest=requirement_manifest,
        )
        shadow_artifact = (
            output_root
            / "step1_objective_alignment_main_sop"
            / "sop_input_bundle.shadow.json"
        )
        shadow_artifact.parent.mkdir(parents=True, exist_ok=True)
        shadow_artifact.write_text(
            json.dumps(sop_input_bundle, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        language_context = _api3_language_context(
            getattr(args, "supported_languages", None)
        )
        context: Dict[str, Any] = {
            "agent_scenario": agent_scenario,
            "confirmed_scenario_variables": confirmed_variables,
            "business_desc": business_desc_merged,
            "business_scenario": args.business_scenario or "",
            "industry": api_texts["industry"],
            "industry_desc": api_texts["industry_desc"],
            "use_case": api_texts["use_case"],
            "use_case_desc": api_texts["use_case_desc"],
            "region": str(region or "").strip(),
            "clarification_low_signal": bool(answers_document.get("clarification_low_signal", True)),
            "step1_main_sop_file": args.step1_main_sop_file,
            "mock_mode": args.mode == "mock",
            "debug_mode": bool(args.debug),
            "force_rerun": bool(args.force_rerun),
            # API question-confirm 是人工确认后的续跑入口；即便编号映射异常触发到澄清步骤，也不应阻塞等待终端输入。
            "skip_clarification": True,
            "ui_mode": True,
            # Explicit profile owns API3 quality behavior. The legacy boolean
            # combination remains populated for persisted-run compatibility.
            "execution_profile": API3_QUALITY_PROFILE,
            "main_only_package": True,
            "agent_display_name": args.agent_name,
            "agent_package_name": args.agent_name,
            **language_context,
            "output_base_dir": str(output_root),
            "main_sop_backbone": main_sop_backbone,
            "main_sop_markdown": main_sop_markdown,
            "raw_main_sop_text": evidence_sop,
            "source_main_sop_markdown": source_main_sop_markdown,
            "planned_main_sop_markdown": planned_main_sop_markdown,
            "main_sop_source_sha256": source_sha256(evidence_sop),
            "main_sop_source_mode": source_mode,
            "main_sop_parse_mode": source_document.parse_mode,
            "main_sop_parse_diagnostics": source_document.parse_diagnostics,
            "sop_requirement_manifest": requirement_manifest,
            "sop_input_bundle_shadow": sop_input_bundle,
            "sop_reconciliation_shadow": sop_input_bundle.get("reconciliation") or {},
            "clarification_facts": sop_input_bundle.get("clarification_facts") or [],
            "text_health_normalization": text_health_reports,
            "source_contract_expected": True,
            "questions": [dict(item) for item in questions if isinstance(item, dict)],
            "clarification_answers": answers_document,
            "use_clarification": True,
            "task_id": str(task_id or ""),
            "run_id": output_root.name,
            # API3 performs at most two progress-making canonical-pipeline
            # restarts. The StepManager stops earlier when the defect
            # fingerprint does not change. Step9 is
            # translation-only and never claims this budget.
            "max_pipeline_rework_rounds": 2,
        }
        try:
            run_logger = logger.bind(
                task_id=str(task_id or "-"),
                run_id=output_root.name,
            )
            with logger.contextualize(
                task_id=str(task_id or "-"),
                run_id=output_root.name,
            ):
                logger.info("API3 Step3-Step8 pipeline started")
                await step_manager.run_steps(start_step=3, end_step=8, context=context)
                gate = _build_gate_info(output_root, context=context)
                if agent_scenario in {"inbound", "outbound"}:
                    variable_issues = list(
                        context.get("scenario_variable_binding_issues") or []
                    )
                    gate["variableIssues"] = variable_issues
                    if variable_issues:
                        gate["validationPassed"] = False
                        _refresh_gate_decision(gate)

                async def _step9_translation_callback(
                    callback_context: Dict[str, Any], callback_orchestrator: Any
                ) -> Dict[str, Any]:
                    run_logger.info(
                        "API3 Step9 translation started target={}",
                        language_context["final_primary_language"],
                    )
                    try:
                        translated_sop, translation_issues, translated_agent = (
                            await _translate_generated_elements_after_step9(
                                output_root,
                                context=callback_context,
                                orchestrator=callback_orchestrator,
                                validate_translation=True,
                            )
                        )
                        metadata: Dict[str, Any] = {
                            "translation_only": True,
                            "target_language": language_context[
                                "final_primary_language"
                            ],
                        }
                        callback_context["step9_actual_output_language"] = str(
                            language_context["final_primary_language"]
                        )
                        if translation_issues:
                            callback_context["step9_translation_warnings"] = [
                                {
                                    "type": "TranslationValidationIssue",
                                    "message": str(issue),
                                    "fallback": "none",
                                }
                                for issue in translation_issues
                                if str(issue).strip()
                            ]
                    except Exception as translation_error:
                        translated_sop, translated_agent = (
                            _build_untranslated_final_sop_from_available_package(
                                output_root
                            )
                        )
                        callback_context["step9_translation_warnings"] = [
                            {
                                "type": type(translation_error).__name__,
                                "message": str(translation_error),
                                "fallback": "untranslated_available_package",
                            }
                        ]
                        callback_context["step9_actual_output_language"] = "zh-CN"
                        metadata = {
                            "translation_only": True,
                            "target_language": language_context[
                                "final_primary_language"
                            ],
                            "translation_failed": True,
                            "fallback": "untranslated_available_package",
                        }
                        run_logger.warning(
                            "API3 Step9 translation failed; returning available package: {}: {}",
                            type(translation_error).__name__,
                            translation_error,
                        )
                    run_logger.info(
                        "API3 Step9 translation completed target={}",
                        language_context["final_primary_language"],
                    )
                    return {
                        "final_sop": translated_sop,
                        "output_files": [str(translated_agent)],
                        "metadata": metadata,
                    }

                context["step9_translation_callback"] = _step9_translation_callback
                logger.info("API3 Step9 translation started")
                await step_manager.run_steps(start_step=9, end_step=9, context=context)
                # Step8 owns the gate. Step9 returns the translated payload without
                # changing that decision or requesting rework.
                generated_payload = context.get("final_sop")
                if not isinstance(generated_payload, dict):
                    raise RuntimeError("Step9 did not return a translated final_sop payload")
                actual_output_language = str(
                    context.get("step9_actual_output_language")
                    or language_context["final_primary_language"]
                )
                gate["actualOutputLanguage"] = actual_output_language
                try:
                    final_sop = project_generated_elements_to_definition(
                        generated_payload,
                        agent_id=agent_id,
                        display_name=agent_name,
                        default_language=actual_output_language,
                    )
                    gate["projectionPassed"] = True
                except FinalDefinitionProjectionError as projection_error:
                    # Keep the best available Step8 source package, but never
                    # claim that the requested translated projection passed.
                    fallback_payload, _fallback_agent = (
                        _build_untranslated_final_sop_from_available_package(output_root)
                    )
                    actual_output_language = "zh-CN"
                    gate["actualOutputLanguage"] = actual_output_language
                    gate["projectionPassed"] = False
                    gate["projectionWarnings"] = [
                        {
                            "type": type(projection_error).__name__,
                            "message": str(projection_error),
                            "fallback": "untranslated_available_package",
                        }
                    ]
                    final_sop = project_generated_elements_to_definition(
                        fallback_payload,
                        agent_id=agent_id,
                        display_name=agent_name,
                        default_language=actual_output_language,
                    )
                translation_warnings = context.get("step9_translation_warnings")
                if isinstance(translation_warnings, list) and translation_warnings:
                    gate["translationWarnings"] = [
                        item for item in translation_warnings if isinstance(item, dict)
                    ]
                    gate["translationPassed"] = False

                definition_delta = context.get("step8_definition_delta")
                if isinstance(definition_delta, dict):
                    allowed_resources = {
                        str(item)
                        for item in (
                            context.get("step8_definition_delta_allowed_resources") or []
                        )
                        if str(item)
                    }
                    if not allowed_resources:
                        gate["definitionRepairPassed"] = False
                        gate["validationPassed"] = False
                        gate["definitionRepairWarnings"] = [
                            {
                                "type": "DefinitionDeltaAuthorizationError",
                                "message": "DefinitionDelta has no caller-owned resource allowlist",
                            }
                        ]
                    else:
                        try:
                            final_sop, definition_repair_audit = (
                                apply_targeted_definition_delta(
                                    final_sop,
                                    definition_delta,
                                    allowed_resources=allowed_resources,
                                    scenarios=(
                                        context.get("final_definition_playback_scenarios")
                                        or []
                                    ),
                                )
                            )
                            gate["definitionRepairPassed"] = True
                            gate["definitionRepairAudit"] = {
                                "deltaId": definition_repair_audit.get("delta_id"),
                                "changedResources": definition_repair_audit.get(
                                    "changed_resources"
                                )
                                or [],
                                "closedIssueIds": definition_repair_audit.get(
                                    "closed_issue_ids"
                                )
                                or [],
                            }
                        except TargetedDefinitionRepairError as repair_error:
                            gate["definitionRepairPassed"] = False
                            gate["validationPassed"] = False
                            gate["definitionRepairWarnings"] = [
                                {
                                    "type": type(repair_error).__name__,
                                    "message": str(repair_error),
                                }
                            ]

                apply_api3_main_journey_trigger(final_sop, agent_scenario)

                playback_scenarios = list(
                    context.get("final_definition_playback_scenarios") or []
                )
                if not playback_scenarios:
                    playback_scenarios = build_requirement_playback_scenarios(
                        final_sop,
                        (
                            context.get("sop_requirement_manifest")
                            if isinstance(context.get("sop_requirement_manifest"), dict)
                            else {}
                        ),
                        source_nodes=source_backbone.get("main_sop_nodes") or [],
                    )
                    context["final_definition_playback_scenarios"] = playback_scenarios
                final_audit = audit_final_definition(
                    final_sop,
                    scenarios=playback_scenarios,
                    require_playback=True,
                    agent_scenario=agent_scenario,
                    runtime_capability_level=str(
                        gate.get("runtimeCapabilityLevel")
                        or context.get("runtime_capability_level")
                        or ""
                    ),
                )
                final_sop = attach_generator_quality_summary(final_sop, final_audit)
                _apply_final_audit_to_gate(gate, final_audit)
                try:
                    _attach_failed_gate_diagnostics(
                        gate=gate,
                        output_root=output_root,
                        task_id=str(task_id or ""),
                        run_id=output_root.name,
                        persist_artifacts=bool(persist_artifacts),
                    )
                except Exception as diagnostic_error:
                    run_logger.warning(
                        "API3 failed-run diagnostics persistence failed: {}: {}",
                        type(diagnostic_error).__name__,
                        diagnostic_error,
                    )
                run_logger.info(
                    "API3 Step3-Step9 pipeline completed productionReady={} "
                    "validationPassed={} pipelineReworkRounds={} budgetExhausted={}",
                    gate.get("productionReady"),
                    gate.get("validationPassed"),
                    context.get("pipeline_rework_rounds", 0),
                    bool(context.get("rework_budget_exhausted")),
                )
            if persist_artifacts:
                _persist_pipeline_output(output_root)
            activate_api3_main_journeys(final_sop)
            if gate.get("productionReady"):
                try:
                    gate["diagnosticsPath"] = _persist_success_diagnostics(
                        final_sop, gate,
                        task_id=str(task_id or ""), run_id=output_root.name,
                        output_root=output_root,
                    )
                except Exception as diagnostic_error:
                    run_logger.warning(
                        "API3 success diagnostics persistence failed: {}: {}",
                        type(diagnostic_error).__name__, diagnostic_error,
                    )
            return finalize_definition_for_response(final_sop), gate
        finally:
            try:
                await orchestrator.cleanup()
            except Exception:
                pass
def _summarize_llm_call_ledger(context: Dict[str, Any] | None) -> Dict[str, Any]:
    """Return stable request-level LLM usage counters from the shared ledger."""

    ledger = (context or {}).get("llm_call_ledger") or []
    entries = [item for item in ledger if isinstance(item, dict)]
    by_purpose: Dict[str, int] = {}
    for item in entries:
        purpose = str(item.get("call_purpose") or "").strip()
        if purpose:
            by_purpose[purpose] = by_purpose.get(purpose, 0) + 1
    return {
        "logicalCalls": len(entries),
        "providerAttempts": sum(
            int(item.get("provider_attempts") or 0) for item in entries
        ),
        "byPurpose": by_purpose,
    }
