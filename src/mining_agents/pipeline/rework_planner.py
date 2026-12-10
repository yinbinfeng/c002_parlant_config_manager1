"""Merge stage-local rework signals into one pipeline decision."""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from .contracts import (
    PipelineDefect,
    PipelineStage,
    ReworkDecision,
    Step3RepairRequest,
)


_STEP_STAGE = {
    3: PipelineStage.GENERATION,
    5: PipelineStage.BRANCH_GENERATION,
    6: PipelineStage.EDGE_GENERATION,
    7: PipelineStage.CANNED_EXTRACTION,
    8: PipelineStage.CANONICALIZATION,
    9: PipelineStage.TRANSLATION,
}

_LOCAL_ASSEMBLY_CONTRACT_CODES = (
    "[BRANCH_MISSING]",
    "[BRANCH_TARGET_MISMATCH]",
    "[BRANCH_CONDITION_MISMATCH]",
    "[SEQUENCE_EDGE_MISSING]",
    "[TERMINAL_CLASS_MISMATCH]",
    "[FIXED_SCRIPT_MISSING]",
    "[FIXED_SCRIPT_SCOPE_MISMATCH]",
)

_LOCAL_VALIDATION_SOURCE_CODES = frozenset(
    {
        "UNRESOLVED_STAGE_REFERENCE",
        "BRANCH_MISSING",
        "BRANCH_CONDITION_WEAK_MATCH",
    }
)

_GENERATION_OWNED_SOURCE_CODES = frozenset(
    {
        "SOURCE_TEXT_MISSING",
        "SOURCE_MANIFEST_MISSING",
        "SOURCE_MANIFEST_INVALID",
        "SOURCE_MANIFEST_PARSE_ERROR",
        "SOURCE_CONTRACT_DEGRADED",
    }
)

_STEP3_REWORK_CODES = frozenset(
    {
        "MISSING_BUSINESS_STAGE",
        "WRONG_STATE_BOUNDARY",
        "MERGED_EXCLUSIVE_BRANCHES",
        "MISSING_TERMINAL_OUTCOME",
        "WRONG_MAIN_SEQUENCE",
        "SOURCE_EVIDENCE_MISALIGNED",
        "UNREPRESENTABLE_WITH_FROZEN_NODES",
        "JOURNEY_TRIGGER_SEMANTIC_ERROR",
        "REQUIREMENT_ACTION_NOT_MAPPED",
        "REQUIREMENT_NOT_MAPPED",
        *_GENERATION_OWNED_SOURCE_CODES,
    }
)

_STEP8_LOCAL_BACKBONE_MARKERS = (
    "completeness:",
    "[STATE_DESCRIPTION_",
    "[EXIT_CONDITION_",
)


def _issue_policy(code: str, owner: PipelineStage) -> Tuple[str, List[str], str]:
    normalized = str(code or "").upper()
    if normalized in _STEP3_REWORK_CODES or owner == PipelineStage.GENERATION:
        return (
            "step3_rework",
            ["add_state", "drop_state", "set_instruction", "set_condition", "add_edge", "drop_edge", "mark_terminal", "unmark_terminal"],
            "sop_coverage" if "SOURCE" in normalized or "STAGE" in normalized else "structural",
        )
    if "CANNED" in normalized or "FIXED_SCRIPT" in normalized:
        return "step8_local", ["set_canned_binding", "drop_canned_binding"], "canned"
    if "VARIABLE" in normalized:
        return "step8_local", ["bind_variable", "drop_unused_variable"], "variable"
    if "GUIDELINE" in normalized:
        return "step8_local", ["set_guideline", "drop_guideline"], "guideline"
    return "step8_local", ["set_condition", "add_edge", "drop_edge", "mark_terminal", "unmark_terminal"], "structural"


def _severity(value: str) -> str:
    normalized = str(value or "").strip().lower()
    if normalized in {"blocking", "blocker", "error"}:
        return "blocker"
    if normalized in {"warning", "major"}:
        return "major"
    return "minor"


def select_assembly_rework_restart_step(
    issues: Iterable[str],
    *,
    configured_step: int,
) -> int:
    """Route assembly defects to generation or local canonicalization."""

    normalized = [str(item or "") for item in issues]

    def is_local_contract_issue(item: str) -> bool:
        return item.startswith("main_sop_source:contract_blocker:") and any(
            code in item for code in _LOCAL_ASSEMBLY_CONTRACT_CODES
        )

    source_owned = any(
        (item.startswith("main_sop_source:") and not is_local_contract_issue(item))
        or item.startswith("main_sop_graph:")
        or item.startswith("connectivity:")
        or "来源拓扑" in item
        or "主SOP主干" in item
        for item in normalized
    )
    if source_owned:
        return int(configured_step)
    if any(
        is_local_contract_issue(item) or item.startswith("main_sop_validation:")
        for item in normalized
    ):
        return 8
    return int(configured_step)


def _contract_issue_code(issue: str) -> str:
    match = re.match(r"^\[(?P<code>[^\]]+)\]", str(issue or ""))
    return str(match.group("code") or "").strip().upper() if match else ""


def select_validation_rework_restart_step(
    *,
    default_step: int,
    backbone_issues: List[str],
    source_contract_issues: List[str],
    conflict_issues: List[str],
    json_parse_errors: List[str],
    missing_paths: List[str],
    schema_errors: List[str],
    journey_schema_errors: List[str],
    state_machine_issues: List[str],
    main_contract_issues: List[str],
    edge_case_issues: List[str],
) -> int:
    """Route validation failures to the earliest owning pipeline stage."""

    if backbone_issues:
        if all(
            any(marker in str(issue) for marker in _STEP8_LOCAL_BACKBONE_MARKERS)
            for issue in backbone_issues
        ):
            return 8
        return 3
    source_contract_codes = {
        _contract_issue_code(issue)
        for issue in source_contract_issues
        if str(issue or "").strip()
    }
    if source_contract_codes & _GENERATION_OWNED_SOURCE_CODES:
        return 3
    if source_contract_codes & _LOCAL_VALIDATION_SOURCE_CODES:
        return max(int(default_step), 5)
    if source_contract_issues:
        return int(default_step)
    if any("global guideline count" in issue for issue in conflict_issues):
        return 3
    if any("journey guideline count" in issue for issue in conflict_issues):
        return 8
    if conflict_issues:
        return 7
    if any("dead-end state" in str(issue).lower() for issue in state_machine_issues):
        return 3
    if (
        json_parse_errors
        or missing_paths
        or schema_errors
        or journey_schema_errors
        or state_machine_issues
        or main_contract_issues
        or edge_case_issues
    ):
        return 8
    return int(default_step)


def _metadata(result: Any) -> Dict[str, Any]:
    if not isinstance(result, Mapping):
        return {}
    value = result.get("metadata")
    return dict(value) if isinstance(value, Mapping) else {}


def _defect_code(message: str) -> str:
    bracketed = re.match(r"^\[([^\]]+)\]", message)
    if bracketed:
        return bracketed.group(1).strip().upper()
    prefix = message.split(":", 1)[0].strip()
    normalized = re.sub(r"[^A-Za-z0-9]+", "_", prefix).strip("_").upper()
    return normalized or "PIPELINE_REWORK_REQUIRED"


def _defects(
    metadata: Mapping[str, Any],
    *,
    source: str,
    owner: PipelineStage,
) -> List[PipelineDefect]:
    raw = (
        metadata.get("journey_rework_defect_records")
        or metadata.get("journey_rework_defects")
        or []
    )
    if isinstance(raw, str):
        raw = [raw]
    defects: List[PipelineDefect] = []
    seen: set[Tuple[str, str]] = set()
    for item in raw if isinstance(raw, list) else []:
        record = item if isinstance(item, Mapping) else {}
        message = str(
            (
                record.get("message")
                or record.get("problem")
                or record.get("description")
                or record.get("detail")
            )
            if record
            else item or ""
        ).strip()
        if not message:
            continue
        code = str(record.get("code") or _defect_code(message)).strip().upper()
        key = (code, message)
        if key in seen:
            continue
        seen.add(key)
        try:
            defect_owner = PipelineStage(str(record.get("owner") or owner.value))
        except ValueError:
            defect_owner = owner
        repair_owner, allowed_operations, category = _issue_policy(code, defect_owner)
        source_node_id = str(
            record.get("source_node_id")
            or record.get("from_state_id")
            or record.get("node_id")
            or ""
        ).strip()
        expected_target_id = str(
            record.get("expected_target_id")
            or record.get("to_state_id")
            or record.get("target_node_id")
            or ""
        ).strip()
        affected_ids = list(
            dict.fromkeys(
                value
                for value in (source_node_id, expected_target_id)
                if value
            )
        )
        defects.append(
            PipelineDefect(
                code=code,
                owner=defect_owner,
                message=message,
                severity=_severity(str(record.get("severity") or "blocking")),
                artifact=str(record.get("artifact") or ""),
                source=source,
                source_node_id=source_node_id,
                expected_target_id=expected_target_id,
                expected_condition=str(record.get("expected_condition") or ""),
                expected_action=str(record.get("expected_action") or ""),
                evidence=str(record.get("evidence") or ""),
                requirement_id=str(record.get("requirement_id") or ""),
                repairability=str(record.get("repairability") or "manual"),
                issue_id=str(record.get("issue_id") or f"iss_{len(defects) + 1:03d}"),
                category=str(record.get("category") or category),
                repair_owner=str(record.get("repair_owner") or repair_owner),
                affected_ids=[str(item) for item in (record.get("affected_ids") or affected_ids)],
                allowed_ids=[str(item) for item in (record.get("allowed_ids") or affected_ids)],
                allowed_source_unit_ids=[
                    str(item) for item in (record.get("allowed_source_unit_ids") or [])
                ],
                allowed_operations=[
                    str(item) for item in (record.get("allowed_operations") or allowed_operations)
                ],
                must_not_change=[str(item) for item in (record.get("must_not_change") or [])],
                problem=str(record.get("problem") or message),
                expected_fix=str(
                    record.get("expected_fix")
                    or "仅在允许范围内修复该缺陷并保持其他元素不变。"
                ),
                acceptance_check=str(
                    record.get("acceptance_check")
                    or "缺陷不再出现，来源覆盖与图健康不回退。"
                ),
            )
        )
    return defects


def _normalize_restart_step(
    step: int,
    *,
    main_only_package: bool,
    disabled_steps: Iterable[int],
) -> int:
    disabled = set(disabled_steps)
    if main_only_package and step in (5, 6) and step in disabled:
        return 8
    return step


def _candidate(
    result: Any,
    *,
    source: str,
    owner: PipelineStage,
    main_only_package: bool,
    disabled_steps: Iterable[int],
) -> Optional[Dict[str, Any]]:
    metadata = _metadata(result)
    if not bool(metadata.get("rework_required")):
        return None
    raw_step = int(metadata.get("rework_restart_step") or 8)
    restart_step = _normalize_restart_step(
        raw_step,
        main_only_package=main_only_package,
        disabled_steps=disabled_steps,
    )
    defects = [
        defect.to_dict()
        for defect in _defects(metadata, source=source, owner=owner)
    ]
    manual_unresolved_only = bool(defects) and all(
        str(defect.get("repairability") or "manual") == "manual"
        and "UNRESOLVED_STAGE_REFERENCE" in (
            f"{defect.get('code') or ''} {defect.get('message') or ''}"
        )
        and not (
            defect.get("source_node_id")
            or defect.get("expected_target_id")
            or defect.get("affected_ids")
            or defect.get("allowed_ids")
        )
        for defect in defects
    )
    return {
        "source": source,
        "owner": owner.value,
        "restart_step": restart_step,
        "original_restart_step": raw_step,
        "reason": str(metadata.get("rework_reason") or "").strip(),
        "max_rework_rounds": int(metadata.get("max_rework_rounds") or 1),
        "defects": defects,
        "auto_repairable": not manual_unresolved_only,
    }


def merge_stage_rework_metadata(
    assembly_result: Any,
    validation_result: Any,
    *,
    main_only_package: bool = False,
    disabled_steps: Iterable[int] = (),
) -> Dict[str, Any]:
    """Return validation metadata plus one lossless, legacy-compatible decision."""

    assembly_metadata = _metadata(assembly_result)
    validation_metadata = _metadata(validation_result)
    raw_candidates = [
        item
        for item in (
            _candidate(
                assembly_result,
                source="assembly",
                owner=PipelineStage.ASSEMBLY,
                main_only_package=main_only_package,
                disabled_steps=disabled_steps,
            ),
            _candidate(
                validation_result,
                source="validation",
                owner=PipelineStage.VALIDATION,
                main_only_package=main_only_package,
                disabled_steps=disabled_steps,
            ),
        )
        if item is not None
    ]

    manual_candidates = [
        item for item in raw_candidates if not bool(item.get("auto_repairable", True))
    ]
    candidates = [
        item for item in raw_candidates if bool(item.get("auto_repairable", True))
    ]
    metadata = dict(validation_metadata)
    metadata["assembly_metadata"] = assembly_metadata
    metadata["validation_metadata"] = validation_metadata
    if manual_candidates:
        metadata["manual_intervention_required"] = True
        metadata["manual_intervention_defects"] = [
            defect
            for item in manual_candidates
            for defect in (item.get("defects") or [])
        ]

    if not candidates:
        decision = ReworkDecision(required=False)
        metadata["rework_required"] = False
        metadata["rework_decision"] = decision.to_dict()
        return metadata

    restart_step = min(int(item["restart_step"]) for item in candidates)
    reasons = list(
        dict.fromkeys(
            str(item.get("reason") or "")
            for item in candidates
            if item.get("reason")
        )
    )
    defect_dicts = [
        defect
        for item in candidates
        for defect in item.get("defects", [])
        if isinstance(defect, dict)
    ]
    defects = [
        PipelineDefect(
            code=str(item.get("code") or "PIPELINE_REWORK_REQUIRED"),
            owner=PipelineStage(
                str(item.get("owner") or PipelineStage.VALIDATION.value)
            ),
            message=str(item.get("message") or ""),
            severity=str(item.get("severity") or "blocking"),
            artifact=str(item.get("artifact") or ""),
            source=str(item.get("source") or ""),
            source_node_id=str(item.get("source_node_id") or ""),
            expected_target_id=str(item.get("expected_target_id") or ""),
            expected_condition=str(item.get("expected_condition") or ""),
            expected_action=str(item.get("expected_action") or ""),
            evidence=str(item.get("evidence") or ""),
            requirement_id=str(item.get("requirement_id") or ""),
            repairability=str(item.get("repairability") or "manual"),
            issue_id=str(item.get("issue_id") or ""),
            category=str(item.get("category") or "semantic"),
            repair_owner=str(item.get("repair_owner") or ""),
            affected_ids=[str(value) for value in (item.get("affected_ids") or [])],
            allowed_ids=[str(value) for value in (item.get("allowed_ids") or [])],
            allowed_source_unit_ids=[
                str(value) for value in (item.get("allowed_source_unit_ids") or [])
            ],
            allowed_operations=[
                str(value) for value in (item.get("allowed_operations") or [])
            ],
            must_not_change=[
                str(value) for value in (item.get("must_not_change") or [])
            ],
            problem=str(item.get("problem") or item.get("message") or ""),
            expected_fix=str(item.get("expected_fix") or ""),
            acceptance_check=str(item.get("acceptance_check") or ""),
        )
        for item in defect_dicts
    ]
    decision = ReworkDecision(
        required=True,
        restart_stage=_STEP_STAGE.get(restart_step, PipelineStage.CANONICALIZATION),
        restart_step=restart_step,
        reason="; ".join(reasons),
        defects=defects,
        candidates=candidates,
    )

    metadata.update(
        {
            "rework_required": True,
            "rework_restart_step": restart_step,
            "rework_reason": decision.reason,
            "max_rework_rounds": min(
                int(item["max_rework_rounds"]) for item in candidates
            ),
            "journey_rework_defects": list(
                dict.fromkeys(defect.message for defect in defects if defect.message)
            ),
            "rework_decision": decision.to_dict(),
        }
    )
    return metadata


def build_step3_repair_request(
    metadata: Mapping[str, Any],
    *,
    base_graph_hash: str,
    repair_round: int,
    all_state_ids: Iterable[str] = (),
    state_adjacency: Optional[Mapping[str, Iterable[str]]] = None,
) -> Dict[str, Any]:
    """Build the explicit allowlist consumed by Step3 repair mode."""

    decision = metadata.get("rework_decision") or {}
    raw_issues = decision.get("defects") or []
    issues = [dict(item) for item in raw_issues if isinstance(item, Mapping)]
    all_ids = {str(item) for item in all_state_ids if str(item)}
    allowed_set = {
        str(state_id)
        for issue in issues
        for state_id in (
            list(issue.get("allowed_ids") or [])
            + list(issue.get("affected_ids") or [])
            + [
                issue.get("source_node_id"),
                issue.get("expected_target_id"),
                issue.get("from_state_id"),
                issue.get("to_state_id"),
                issue.get("node_id"),
                issue.get("target_node_id"),
            ]
        )
        if str(state_id or "").strip()
    }
    adjacency = {
        str(source): {str(target) for target in (targets or []) if str(target)}
        for source, targets in (state_adjacency or {}).items()
        if str(source)
    }
    if adjacency and allowed_set:
        reverse: Dict[str, set[str]] = {}
        for source, targets in adjacency.items():
            for target in targets:
                reverse.setdefault(target, set()).add(source)
        closure = set(allowed_set)
        for state_id in list(allowed_set):
            closure.update(adjacency.get(state_id, set()))
            closure.update(reverse.get(state_id, set()))
        allowed_set = closure
    if all_ids:
        allowed_set &= all_ids
    allowed = sorted(allowed_set)
    invalidations = {"source_audit"}
    operations = {
        str(op)
        for issue in issues
        for op in (issue.get("allowed_operations") or [])
    }
    operation_aliases = {
        "set_condition": "set_transition_condition",
        "add_edge": "add_transition",
        "drop_edge": "drop_transition",
    }
    for issue in issues:
        issue["allowed_operations"] = sorted(
            {
                operation_aliases.get(str(op), str(op))
                for op in (issue.get("allowed_operations") or [])
                if str(op)
            }
        )
    if operations & {"add_state", "drop_state"}:
        invalidations.update(
            {"journey_local_guidelines", "canned_bindings", "variable_bindings", "path_playback"}
        )
    elif operations & {"add_edge", "drop_edge", "set_condition", "mark_terminal", "unmark_terminal"}:
        invalidations.update({"journey_local_guidelines", "path_playback"})
    elif "set_instruction" in operations:
        invalidations.update({"canned_bindings", "fixed_script_audit"})
    request = Step3RepairRequest(
        base_graph_hash=str(base_graph_hash or ""),
        repair_round=max(1, int(repair_round or 1)),
        issues=issues,
        affected_source_sections=sorted(
            {
                str(section)
                for issue in issues
                for section in (issue.get("affected_source_sections") or [])
                if str(section)
            }
        ),
        allowed_state_ids=allowed,
        preserve_state_ids=sorted(all_ids - set(allowed)),
        invalidate_downstream=sorted(invalidations),
    )
    return request.to_dict()


def build_deterministic_step3_journey_delta(
    repair_request: Mapping[str, Any],
    journey: Mapping[str, Any],
) -> Optional[Dict[str, Any]]:
    """Build only repairs whose target and expected result are explicit."""

    states = [
        state
        for state in (journey.get("sop_states") or journey.get("states") or [])
        if isinstance(state, Mapping)
    ]
    by_id = {
        str(state.get("state_id") or state.get("node_id") or state.get("id") or ""): state
        for state in states
    }
    allowed_ids = {
        str(item) for item in (repair_request.get("allowed_state_ids") or []) if str(item)
    }
    request_allowed_sources = {
        str(source_id)
        for issue in (repair_request.get("issues") or [])
        if isinstance(issue, Mapping)
        for source_id in (issue.get("allowed_source_unit_ids") or [])
        if str(source_id)
    }
    operations: List[Dict[str, Any]] = []
    handled_issue_ids: List[str] = []

    def edge_target(edge: Mapping[str, Any]) -> str:
        return str(edge.get("target_state_id") or edge.get("to") or "").strip()

    for issue in repair_request.get("issues") or []:
        if not isinstance(issue, Mapping):
            continue
        issue_id = str(issue.get("issue_id") or "").strip()
        if not issue_id:
            continue
        code = str(issue.get("code") or "").strip().upper()
        source_id = str(
            issue.get("source_node_id")
            or issue.get("from_state_id")
            or issue.get("state_id")
            or issue.get("node_id")
            or ""
        ).strip()
        target_id = str(
            issue.get("expected_target_id")
            or issue.get("to_state_id")
            or issue.get("target_node_id")
            or ""
        ).strip()
        expected_condition = str(issue.get("expected_condition") or "").strip()
        allowed_operations = {
            str(item) for item in (issue.get("allowed_operations") or []) if str(item)
        }
        state = by_id.get(source_id)
        if state is None or (allowed_ids and source_id not in allowed_ids):
            continue
        transitions = [
            edge for edge in (state.get("transitions") or []) if isinstance(edge, Mapping)
        ]
        matching = [
            (index, edge)
            for index, edge in enumerate(transitions)
            if target_id and edge_target(edge) == target_id
        ]
        issue_operations: List[Dict[str, Any]] = []
        issue_source_refs = [
            str(item)
            for item in (issue.get("allowed_source_unit_ids") or [])
            if str(item)
        ]
        source_refs = (
            issue_source_refs
            if request_allowed_sources
            else [
                str(item)
                for item in (state.get("source_unit_ids") or [])
                if str(item)
            ]
        )

        if (
            code == "REQUIREMENT_ACTION_NOT_MAPPED"
            and "set_instruction" in allowed_operations
            and state is not None
            and str(issue.get("expected_action") or "").strip()
        ):
            expected_action = str(issue.get("expected_action") or "").strip()
            current_instruction = str(state.get("instruction") or "").strip()
            if expected_action not in current_instruction:
                issue_operations.append(
                    {
                        "op": "set_instruction",
                        "target_id": source_id,
                        "value": (
                            f"{current_instruction}\n{expected_action}"
                            if current_instruction
                            else expected_action
                        ),
                        "source_refs": source_refs,
                    }
                )
        elif (
            "add_transition" in allowed_operations
            and source_id
            and target_id in by_id
            and not matching
            and expected_condition
            and (not request_allowed_sources or bool(source_refs))
        ):
            issue_operations.append(
                {
                    "op": "add_transition",
                    "target_id": source_id,
                    "value": {
                        "transition_id": f"{source_id}:repair:{len(transitions) + 1:03d}",
                        "target_state_id": target_id,
                        "condition": expected_condition,
                    },
                    "source_refs": source_refs,
                }
            )
        elif (
            "set_transition_condition" in allowed_operations
            and matching
            and expected_condition
            and str(matching[0][1].get("condition") or "").strip() != expected_condition
        ):
            index, edge = matching[0]
            issue_operations.append(
                {
                    "op": "set_transition_condition",
                    "target_id": source_id,
                    "transition_id": str(
                        edge.get("transition_id") or edge.get("id") or index + 1
                    ),
                    "value": expected_condition,
                    "source_refs": source_refs,
                }
            )
        elif code == "DANGLING_TRANSITION" and "drop_transition" in allowed_operations:
            dangling = [
                (index, edge)
                for index, edge in enumerate(transitions)
                if edge_target(edge) not in by_id
                and (not target_id or edge_target(edge) == target_id)
            ]
            for index, edge in reversed(dangling):
                issue_operations.append(
                    {
                        "op": "drop_transition",
                        "target_id": source_id,
                        "transition_id": str(
                            edge.get("transition_id") or edge.get("id") or index + 1
                        ),
                        "source_refs": source_refs,
                    }
                )
        elif code == "TERMINAL_OUTBOUND" and "drop_transition" in allowed_operations:
            for index, edge in reversed(list(enumerate(transitions))):
                issue_operations.append(
                    {
                        "op": "drop_transition",
                        "target_id": source_id,
                        "transition_id": str(
                            edge.get("transition_id") or edge.get("id") or index + 1
                        ),
                        "source_refs": source_refs,
                    }
                )

        if issue_operations:
            handled_issue_ids.append(issue_id)
            operations.extend(issue_operations)

    if not operations:
        return None
    for index, operation in enumerate(operations, start=1):
        operation["operation_id"] = f"step3_repair_op_{index:03d}"
    return {
        "schema_version": "1.0",
        "delta_id": (
            f"step3_repair_round_{int(repair_request.get('repair_round') or 1):02d}"
        ),
        "base_graph_hash": str(repair_request.get("base_graph_hash") or ""),
        "issue_ids": handled_issue_ids,
        "operations": operations,
        "invalidates": list(repair_request.get("invalidate_downstream") or []),
    }
