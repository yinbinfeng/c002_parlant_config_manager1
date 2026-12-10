"""Source-authoritative Main Journey compiler used in API3 shadow rollout."""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Sequence

from ..utils.api3_journey_delta import journey_graph_hash


SHADOW_COMPILER_VERSION = "1.1"
SEMANTIC_STATE_MATCH_MIN_SCORE = 0.15


def _requirement_source_refs(requirement: Mapping[str, Any]) -> List[str]:
    refs = [
        str(item).strip()
        for item in (requirement.get("source_refs") or [])
        if str(item).strip()
    ]
    if refs:
        return refs
    requirement_id = str(requirement.get("requirement_id") or "").strip()
    return [f"requirement:{requirement_id}"] if requirement_id else []


def _build_candidate_allocation(
    states: Sequence[Mapping[str, Any]],
    requirement_manifest: Mapping[str, Any] | None,
) -> Dict[str, Any]:
    """Build a source-backed allocation ledger without using domain keywords."""

    by_id = {
        str(state.get("state_id") or ""): state
        for state in states
        if str(state.get("state_id") or "")
    }
    process_types = {
        "branch",
        "sequence",
        "terminal_rule",
        "required_action",
        "action",
        "flow_step",
    }
    constraint_types = {"constraint", "guideline", "prohibition", "retry_limit"}
    candidates: List[Dict[str, Any]] = []
    selection_plan: List[Dict[str, Any]] = []
    mappings: List[Dict[str, Any]] = []
    ledger: List[Dict[str, Any]] = []
    remaining: List[Dict[str, Any]] = []

    for index, raw in enumerate((requirement_manifest or {}).get("requirements") or [], start=1):
        if not isinstance(raw, Mapping):
            continue
        requirement = dict(raw)
        requirement_id = str(requirement.get("requirement_id") or f"req_{index:04d}")
        candidate_id = f"candidate:{requirement_id}"
        kind = str(requirement.get("type") or requirement.get("kind") or "support").strip().lower()
        source_ref = requirement.get("source_ref") if isinstance(requirement.get("source_ref"), Mapping) else {}
        condition = str(
            requirement.get("condition") or requirement.get("expected_condition") or ""
        ).strip()
        action = str(
            requirement.get("action")
            or requirement.get("expected_action")
            or source_ref.get("quote")
            or ""
        ).strip()
        source_refs = _requirement_source_refs(requirement)
        if kind in process_types:
            destination = "journey"
            role_hint = "process_action"
            basis = ["explicit_process_obligation"]
        elif kind in constraint_types:
            destination = "guideline"
            role_hint = "constraint"
            basis = ["persistent_constraint"]
        else:
            destination = "support"
            role_hint = "support"
            basis = []
        candidate = {
            "candidate_id": candidate_id,
            "requirement_ids": [requirement_id],
            "condition": condition,
            "action": action,
            "role_hint": role_hint,
            "source_refs": source_refs,
            "source_type": "direct",
            "temporal_semantics": "persistent" if destination == "guideline" else "once",
        }
        candidates.append(candidate)
        selection_plan.append(
            {
                "candidate_id": candidate_id,
                "planned_destination": destination,
                "requirement_ids": [requirement_id],
                "selection_basis": basis,
                "source_refs": source_refs,
                "reason": f"requirement type `{kind}` is allocated by generic role semantics",
            }
        )

        source_id = str(requirement.get("from_node_id") or "").strip()
        expected_scope = str(requirement.get("expected_scope") or "").strip()
        if not source_id and expected_scope:
            if expected_scope in by_id:
                source_id = expected_scope
            else:
                matches = [
                    state_id
                    for state_id, state in by_id.items()
                    if str(state.get("state_name") or "").strip() == expected_scope
                ]
                if len(matches) == 1:
                    source_id = matches[0]
        target_id = str(requirement.get("expected_target_node_id") or "").strip()
        source_state = by_id.get(source_id)
        matching_edges = [
            edge
            for edge in ((source_state or {}).get("transitions") or [])
            if isinstance(edge, Mapping)
            and (not target_id or str(edge.get("target_state_id") or "") == target_id)
            and (
                bool(target_id)
                or not condition
                or str(edge.get("condition") or "").strip() == condition
            )
        ]
        journey_refs = {
            "state_ids": [item for item in (source_id, target_id) if item in by_id],
            "transition_ids": [
                str(edge.get("transition_id") or "")
                for edge in matching_edges
                if str(edge.get("transition_id") or "")
            ],
        }
        if destination == "journey":
            instruction_text = "".join(
                str((source_state or {}).get("instruction") or "").lower().split()
            )
            action_text = "".join(action.lower().split())
            action_covered = bool(
                source_state
                and action_text
                and (action_text in instruction_text or instruction_text in action_text)
            )
            covered = bool(source_state) and (
                bool(matching_edges)
                or (kind == "terminal_rule" and source_state.get("is_end_state") is True)
                or (kind in {"required_action", "action", "flow_step"} and action_covered)
            )
            decision = "absorbed_by_journey" if covered else "needs_repair"
        elif destination == "guideline":
            covered = False
            decision = "retained_as_guideline"
        else:
            covered = False
            decision = "support_item"
        mappings.append(
            {
                "candidate_id": candidate_id,
                "journey_refs": journey_refs,
                "mapped_behavior": {"condition": condition, "action": action},
                "source_refs": source_refs,
                "verified": covered,
            }
        )
        ledger.append(
            {
                "candidate_id": candidate_id,
                "decision": decision,
                "journey_refs": journey_refs,
                "covered_behavior": candidate if covered else {},
                "residual_behavior": candidate if decision == "retained_as_guideline" else {},
                "reason": "actual Journey mapping verified" if covered else (
                    "constraint remains outside the Journey" if decision == "retained_as_guideline" else
                    "required Journey behavior has no verified executable mapping"
                ),
            }
        )
        if decision == "retained_as_guideline" and condition and action:
            targets = [source_id] if source_id in by_id else []
            if targets:
                remaining.append(
                    {
                        "guideline_id": f"remaining_{index:03d}",
                        "scope": "journey",
                        "condition": condition,
                        "action": action,
                        "description": "Source-backed residual Journey constraint.",
                        "priority": 1,
                        "target_state_ids": targets,
                        "source_candidate_ids": [candidate_id],
                        "source_refs": source_refs,
                    }
                )

    return {
        "candidate_bundle": {
            "schema_version": "1.0",
            "bundle_revision": "manifest-v1",
            "guideline_candidates": candidates,
        },
        "selection_plan": selection_plan,
        "candidate_mappings": mappings,
        "guideline_coverage_ledger": ledger,
        "remaining_guidelines": remaining,
        "needs_repair_candidate_ids": [
            item["candidate_id"] for item in ledger if item["decision"] == "needs_repair"
        ],
    }


def build_journey_guideline_allocation(
    journey: Mapping[str, Any],
    requirement_manifest: Mapping[str, Any] | None,
) -> Dict[str, Any]:
    """Return the generic candidate-to-Journey allocation for an actual graph."""

    return _build_candidate_allocation(_journey_states(journey), requirement_manifest)


def journey_execution_hash(journey: Mapping[str, Any]) -> str:
    """Hash executable topology while excluding provenance-only metadata."""

    states = []
    for state in _journey_states(journey):
        states.append(
            {
                "state_id": str(
                    state.get("state_id") or state.get("node_id") or state.get("id") or ""
                ),
                "is_end_state": state.get("is_end_state") is True,
                "transitions": [
                    {
                        "target_state_id": str(
                            edge.get("target_state_id") or edge.get("to") or ""
                        ),
                        "condition": str(edge.get("condition") or "").strip(),
                    }
                    for edge in (state.get("transitions") or [])
                    if isinstance(edge, Mapping)
                ],
            }
        )
    encoded = json.dumps(
        {"states": states},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _node_id(node: Mapping[str, Any], index: int) -> str:
    return str(node.get("node_id") or node.get("state_id") or node.get("id") or f"state_{index:03d}")


def _normalize_transition(
    edge: Mapping[str, Any], index: int, *, source_state_id: str
) -> Dict[str, Any]:
    return {
        "transition_id": str(
            edge.get("transition_id") or f"{source_state_id}:tr:{index:03d}"
        ),
        "target_state_id": str(
            edge.get("target_state_id")
            or edge.get("target_node_id")
            or edge.get("to")
            or ""
        ).strip(),
        "condition": str(edge.get("condition") or "").strip(),
        "source": str(edge.get("source") or "confirmed_ir"),
    }


def _compile_states(confirmed_ir: Mapping[str, Any]) -> List[Dict[str, Any]]:
    nodes = [item for item in (confirmed_ir.get("nodes") or []) if isinstance(item, dict)]
    units = [item for item in (confirmed_ir.get("source_units") or []) if isinstance(item, dict)]
    unit_by_node = {
        str(item.get("node_id") or ""): item
        for item in units
        if str(item.get("node_id") or "")
    }
    if not nodes:
        nodes = [
            {
                "node_id": f"state_{index:03d}",
                "node_name": unit.get("title") or f"阶段{index}",
                "instruction": unit.get("content") or unit.get("body") or "",
                "node_key_info": unit.get("source_quote") or unit.get("content") or "",
                "source_unit_ids": [unit.get("source_unit_id")],
                "section_path": unit.get("section_path"),
                "level": unit.get("level"),
                "hierarchy_kind": unit.get("kind"),
                "transitions": [],
            }
            for index, unit in enumerate(units, start=1)
        ]
    states: List[Dict[str, Any]] = []
    for index, node in enumerate(nodes, start=1):
        state_id = _node_id(node, index)
        unit = unit_by_node.get(state_id) or {}
        source_unit_ids = [
            str(item).strip()
            for item in (node.get("source_unit_ids") or [])
            if str(item).strip()
        ]
        if not source_unit_ids and unit.get("source_unit_id"):
            source_unit_ids = [str(unit["source_unit_id"])]
        if not source_unit_ids and node.get("source_unit_id"):
            source_unit_ids = [str(node["source_unit_id"])]
        source_quote = str(
            unit.get("source_quote")
            or node.get("source_evidence")
            or node.get("node_key_info")
            or node.get("instruction")
            or ""
        ).strip()
        transitions = [
            _normalize_transition(edge, edge_index, source_state_id=state_id)
            for edge_index, edge in enumerate(node.get("transitions") or [], start=1)
            if isinstance(edge, dict)
        ]
        state = {
            "state_id": state_id,
            "state_name": str(node.get("node_name") or node.get("title") or f"阶段{index}"),
            "state_type": "chat",
            "instruction": str(
                node.get("instruction") or node.get("node_key_info") or source_quote
            ).strip(),
            "exit_condition": str(node.get("exit_condition") or "").strip(),
            "is_end_state": (
                node.get("is_end_state") is True
                or str(node.get("semantic_role") or "") == "terminal"
            ),
            "transitions": transitions,
            "source_unit_ids": source_unit_ids,
            "source_evidence": {
                "quote": source_quote[:500],
                "section_path": str(unit.get("section_path") or node.get("section_path") or ""),
                "level": int(unit.get("level") or node.get("level") or 1),
                "layout_kind": str(unit.get("kind") or node.get("hierarchy_kind") or ""),
            },
        }
        if node.get("fixed_scripts"):
            state["fixed_scripts"] = deepcopy(node.get("fixed_scripts"))
        states.append(state)
    return states


def _append_transition(
    state: Dict[str, Any],
    *,
    target_id: str,
    condition: str,
    source: str,
) -> None:
    transitions = [
        dict(item) for item in (state.get("transitions") or []) if isinstance(item, dict)
    ]
    if any(
        str(item.get("target_state_id") or "") == target_id
        and str(item.get("condition") or "").strip() == condition.strip()
        for item in transitions
    ):
        return
    transitions.append(
        {
            "transition_id": f"{state.get('state_id')}:source:{len(transitions) + 1:03d}",
            "target_state_id": target_id,
            "condition": condition.strip(),
            "source": source,
        }
    )
    state["transitions"] = transitions
    state["is_end_state"] = False


def _materialize_source_topology(
    states: List[Dict[str, Any]],
    confirmed_ir: Mapping[str, Any],
    requirement_manifest: Mapping[str, Any] | None,
) -> None:
    """Expand source-owned outcomes and document order without LLM inference."""

    nodes = [item for item in (confirmed_ir.get("nodes") or []) if isinstance(item, dict)]
    by_id = {str(state.get("state_id") or ""): state for state in states}
    node_by_id = {
        _node_id(node, index): node for index, node in enumerate(nodes, start=1)
    }
    original_ids = [state_id for state_id in node_by_id if state_id in by_id]
    terminal_requirements: Dict[tuple[str, str], Dict[str, Any]] = {}
    for requirement in (requirement_manifest or {}).get("requirements") or []:
        if not isinstance(requirement, dict):
            continue
        source_id = str(requirement.get("from_node_id") or "").strip()
        condition = str(requirement.get("condition") or "").strip()
        terminal_class = str(requirement.get("expected_terminal_class") or "").strip()
        if source_id and condition and terminal_class:
            terminal_requirements[(source_id, condition)] = requirement

    for source_index, source_id in enumerate(original_ids):
        source_state = by_id[source_id]
        node = node_by_id[source_id]
        next_source_id = (
            original_ids[source_index + 1]
            if source_index + 1 < len(original_ids)
            else ""
        )
        outcomes: List[Dict[str, Any]] = [
            dict(item)
            for item in (node.get("branch_outcomes") or [])
            if isinstance(item, dict)
        ]
        outcomes.extend(
            {
                **dict(item),
                "action": str(item.get("evidence") or "").strip(),
                "outcome_type": "terminal",
            }
            for item in (node.get("terminal_branches") or [])
            if isinstance(item, dict)
        )
        seen_conditions: set[str] = set()
        for outcome_index, outcome in enumerate(outcomes, start=1):
            condition = str(outcome.get("condition") or "").strip()
            action = str(
                outcome.get("action") or outcome.get("evidence") or condition
            ).strip()
            condition_key = "".join(condition.split()).removeprefix("若").removeprefix("如果")
            if not condition_key or condition_key in seen_conditions:
                continue
            seen_conditions.add(condition_key)
            if (
                str(outcome.get("outcome_type") or "") == "continue"
                and next_source_id
            ):
                _append_transition(
                    source_state,
                    target_id=next_source_id,
                    condition=condition,
                    source="confirmed_ir_outcome",
                )
                continue
            terminal_requirement = next(
                (
                    requirement
                    for (req_source, req_condition), requirement in terminal_requirements.items()
                    if req_source == source_id
                    and condition_key
                    in "".join(req_condition.split()).removeprefix("若").removeprefix("如果")
                ),
                None,
            )
            terminal = bool(
                terminal_requirement
                or outcome.get("terminal_class")
                or str(outcome.get("outcome_type") or "") == "terminal"
                or (not next_source_id and str(outcome.get("outcome_type") or "") == "stop")
            )
            outcome_id = f"{source_id}__outcome_{outcome_index:02d}"
            outcome_state = {
                "state_id": outcome_id,
                "state_name": action[:80] or condition,
                "state_type": "chat",
                "instruction": action,
                "exit_condition": "",
                "is_end_state": terminal,
                "transitions": [],
                "source_unit_ids": list(source_state.get("source_unit_ids") or []),
                "source_evidence": {
                    "quote": str(outcome.get("evidence") or action)[:500],
                    "section_path": str(node.get("section_path") or ""),
                    "level": int(node.get("level") or 1),
                    "layout_kind": "source_outcome",
                },
                "source_outcome_id": str(outcome.get("outcome_id") or outcome_id),
            }
            states.append(outcome_state)
            by_id[outcome_id] = outcome_state
            _append_transition(
                source_state,
                target_id=outcome_id,
                condition=condition,
                source="confirmed_ir_outcome",
            )
            if not terminal and str(outcome.get("outcome_type") or "") == "stay":
                _append_transition(
                    outcome_state,
                    target_id=source_id,
                    condition="补充或更新信息后重新检查",
                    source="confirmed_ir_outcome",
                )

        has_next_transition = any(
            str(item.get("target_state_id") or "") == next_source_id
            for item in (source_state.get("transitions") or [])
            if isinstance(item, dict)
        )
        if next_source_id and not source_state.get("is_end_state") and not has_next_transition:
            _append_transition(
                source_state,
                target_id=next_source_id,
                condition=f"完成当前阶段后进入{by_id[next_source_id].get('state_name') or next_source_id}",
                source="confirmed_ir_document_order",
            )
        elif not next_source_id and not outcomes and not source_state.get("transitions"):
            source_state["is_end_state"] = True


def _materialize_manifest_topology(
    states: List[Dict[str, Any]],
    requirement_manifest: Mapping[str, Any] | None,
) -> None:
    """Project source-authoritative manifest edges into the shadow graph."""

    by_id = {str(state.get("state_id") or ""): state for state in states}
    for requirement in (requirement_manifest or {}).get("requirements") or []:
        if not isinstance(requirement, dict):
            continue
        if str(requirement.get("type") or "") not in {"branch", "sequence"}:
            continue
        source_id = str(requirement.get("from_node_id") or "").strip()
        target_id = str(requirement.get("expected_target_node_id") or "").strip()
        source = by_id.get(source_id)
        target = by_id.get(target_id)
        if source is None or target is None or source_id == target_id:
            continue
        condition = str(
            requirement.get("condition")
            or requirement.get("expected_condition")
            or f"进入「{target.get('state_name') or target_id}」"
        ).strip()
        transitions = [
            dict(edge)
            for edge in (source.get("transitions") or [])
            if isinstance(edge, dict)
        ]
        if not any(
            str(edge.get("target_state_id") or "") == target_id
            and str(edge.get("condition") or "").strip() == condition
            for edge in transitions
        ):
            transitions.append(
                {
                    "transition_id": f"{source_id}:manifest:{len(transitions) + 1:03d}",
                    "target_state_id": target_id,
                    "condition": condition,
                    "source": "requirement_manifest",
                }
            )
        source["transitions"] = transitions
        source["is_end_state"] = False
        if str(requirement.get("expected_terminal_class") or "").strip():
            target["is_end_state"] = True


def _requirements(manifest: Mapping[str, Any] | None, req_type: str) -> List[Dict[str, Any]]:
    return [
        deepcopy(item)
        for item in ((manifest or {}).get("requirements") or [])
        if isinstance(item, dict) and str(item.get("type") or "") == req_type
    ]


def _preflight_issues(
    bundle: Mapping[str, Any],
    states: Sequence[Mapping[str, Any]],
    requirement_manifest: Mapping[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    reconciliation = bundle.get("reconciliation") or {}
    issues: List[Dict[str, Any]] = []
    for index, source_id in enumerate(
        reconciliation.get("missing_evidence_source_unit_ids") or [], start=1
    ):
        issues.append(
            {
                "issue_id": f"shadow_source_missing_{index:03d}",
                "code": "SOURCE_UNIT_MISSING",
                "severity": "blocking",
                "owner_stage": "step3_local",
                "source_unit_ids": [source_id],
                "allowed_operations": ["add_state", "set_instruction"],
                "acceptance_check": "source unit is represented exactly once",
            }
        )
    for conflict in reconciliation.get("conflicts") or []:
        if isinstance(conflict, dict):
            issues.append(
                {
                    **conflict,
                    "code": "SOURCE_MAPPING_CONFLICT",
                    "severity": "blocking",
                    "owner_stage": "step3_local",
                    "allowed_operations": ["set_instruction"],
                    "acceptance_check": "mapping is unambiguous",
                }
            )
    topology = reconciliation.get("topology") or {}
    for index, edge in enumerate(topology.get("missing_edges") or [], start=1):
        issues.append(
            {
                "issue_id": f"shadow_edge_missing_{index:03d}",
                "code": "EXPLICIT_EDGE_MISSING",
                "severity": "blocking",
                "owner_stage": "step3_local",
                "evidence": deepcopy(edge),
                "allowed_operations": ["add_transition"],
                "acceptance_check": "explicit source edge exists in candidate graph",
            }
        )
    ids = {str(state.get("state_id") or "") for state in states}
    if len(ids) != len(states) or "" in ids:
        issues.append(
            {
                "issue_id": "shadow_state_ids_invalid",
                "code": "INVALID_STATE_IDS",
                "severity": "blocking",
                "owner_stage": "step3_local",
                "acceptance_check": "state IDs are non-empty and unique",
            }
        )
    terminal_count = sum(state.get("is_end_state") is True for state in states)
    if not terminal_count:
        issues.append(
            {
                "issue_id": "shadow_terminal_missing",
                "code": "TERMINAL_MISSING",
                "severity": "blocking",
                "owner_stage": "step3_local",
                "acceptance_check": "at least one terminal state exists",
            }
        )
    for state in states:
        source_id = str(state.get("state_id") or "")
        transitions = [edge for edge in (state.get("transitions") or []) if isinstance(edge, dict)]
        if state.get("is_end_state") is True and transitions:
            issues.append(
                {
                    "issue_id": f"shadow_terminal_outbound_{source_id}",
                    "code": "TERMINAL_OUTBOUND",
                    "severity": "blocking",
                    "owner_stage": "step3_local",
                    "state_id": source_id,
                    "acceptance_check": "terminal state has no outbound transitions",
                }
            )
        if state.get("is_end_state") is not True and not transitions:
            issues.append(
                {
                    "issue_id": f"shadow_nonterminal_dead_end_{source_id}",
                    "code": "NONTERMINAL_DEAD_END",
                    "severity": "blocking",
                    "owner_stage": "step3_local",
                    "state_id": source_id,
                    "acceptance_check": "non-terminal state has an outbound transition",
                }
            )
        for edge in transitions:
            target_id = str(edge.get("target_state_id") or "")
            if target_id not in ids:
                issues.append(
                    {
                        "issue_id": f"shadow_dangling_{len(issues) + 1:03d}",
                        "code": "DANGLING_TRANSITION",
                        "severity": "blocking",
                        "owner_stage": "step3_local",
                        "state_id": source_id,
                        "target_state_id": target_id,
                        "allowed_operations": ["drop_transition"],
                        "acceptance_check": "all transition targets exist",
                    }
                )
            if not str(edge.get("condition") or "").strip():
                issues.append(
                    {
                        "issue_id": f"shadow_condition_empty_{len(issues) + 1:03d}",
                        "code": "EMPTY_TRANSITION_CONDITION",
                        "severity": "blocking",
                        "owner_stage": "step3_local",
                        "state_id": source_id,
                        "target_state_id": target_id,
                        "acceptance_check": "transition condition is observable and non-empty",
                    }
                )

    by_id = {str(state.get("state_id") or ""): state for state in states}
    for requirement in (requirement_manifest or {}).get("requirements") or []:
        if not isinstance(requirement, Mapping):
            continue
        requirement_type = str(requirement.get("type") or "")
        if requirement_type == "required_action":
            expected_scope = str(requirement.get("expected_scope") or "").strip()
            action = str(requirement.get("action") or "").strip()
            scoped_states = [
                state
                for state_id, state in by_id.items()
                if expected_scope in {state_id, str(state.get("state_name") or "").strip()}
            ]
            action_key = "".join(action.lower().split())
            covered = bool(action_key) and any(
                action_key
                in "".join(str(state.get("instruction") or "").lower().split())
                or "".join(str(state.get("instruction") or "").lower().split())
                in action_key
                for state in scoped_states
                if str(state.get("instruction") or "").strip()
            )
            if not covered:
                issues.append(
                    {
                        "issue_id": f"shadow_action_unmapped_{requirement.get('requirement_id') or len(issues) + 1}",
                        "code": "REQUIREMENT_ACTION_NOT_MAPPED",
                        "severity": "blocking",
                        "owner_stage": "step3_local",
                        "state_id": str(scoped_states[0].get("state_id") or "") if len(scoped_states) == 1 else "",
                        "requirement_ids": [str(requirement.get("requirement_id") or "")],
                        "source_refs": _requirement_source_refs(requirement),
                        "allowed_source_unit_ids": _requirement_source_refs(requirement),
                        "expected_action": action,
                        "allowed_operations": ["set_instruction", "add_state", "add_transition"],
                        "acceptance_check": "source-backed required action is executable in the Journey",
                    }
                )
            continue
        if requirement_type not in {"branch", "sequence"}:
            continue
        source_id = str(requirement.get("from_node_id") or "").strip()
        target_id = str(requirement.get("expected_target_node_id") or "").strip()
        condition = str(requirement.get("condition") or requirement.get("expected_condition") or "").strip()
        source = by_id.get(source_id)
        matched = any(
            str(edge.get("target_state_id") or "") == target_id
            for edge in ((source or {}).get("transitions") or [])
            if isinstance(edge, Mapping)
        )
        if source_id and target_id and not matched:
            issues.append(
                {
                    "issue_id": f"shadow_requirement_unmapped_{requirement.get('requirement_id') or len(issues) + 1}",
                    "code": "REQUIREMENT_NOT_MAPPED",
                    "severity": "blocking",
                    "owner_stage": "step3_local",
                    "source_node_id": source_id,
                    "target_node_id": target_id,
                    "expected_condition": condition,
                    "requirement_ids": [str(requirement.get("requirement_id") or "")],
                    "acceptance_check": "source-backed requirement is mapped to an executable edge",
                }
            )
    return issues


def validate_main_journey_candidate(
    sop_input_bundle: Mapping[str, Any],
    journey: Mapping[str, Any],
    requirement_manifest: Mapping[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    """Run the same source and graph gate after generation or targeted repair."""

    return _preflight_issues(
        sop_input_bundle,
        _journey_states(journey),
        requirement_manifest,
    )


def compile_main_journey_shadow(
    sop_input_bundle: Mapping[str, Any],
    *,
    requirement_manifest: Mapping[str, Any] | None = None,
    global_guidelines: Sequence[Mapping[str, Any]] | None = None,
) -> Dict[str, Any]:
    """Compile a frozen candidate without becoming the runtime authority."""

    confirmed_ir = sop_input_bundle.get("confirmed_ir") or {}
    states = _compile_states(confirmed_ir)
    _materialize_source_topology(states, confirmed_ir, requirement_manifest)
    _materialize_manifest_topology(states, requirement_manifest)
    hierarchy_lock: Dict[str, Any] = {"applied": False, "reason": "not_hierarchy"}
    if str(confirmed_ir.get("primary_layout") or "") == "hierarchy":
        from ..utils.main_sop_hierarchy_graph import lock_hierarchy_transitions_onto_states

        states, hierarchy_lock = lock_hierarchy_transitions_onto_states(
            states,
            [item for item in (confirmed_ir.get("nodes") or []) if isinstance(item, dict)],
            structure_mode="hierarchy",
        )
        for state in states:
            state_id = str(state.get("state_id") or "")
            for index, edge in enumerate(state.get("transitions") or [], start=1):
                if isinstance(edge, dict):
                    edge.setdefault("transition_id", f"{state_id}:hierarchy:{index:03d}")
    draft = {
        "sop_id": "main_journey_shadow_v1",
        "sop_type": "main",
        "sop_title": "Main Journey Shadow",
        "sop_states": states,
        "source_layout": str(confirmed_ir.get("primary_layout") or "plain_flat"),
        "source_features": deepcopy(confirmed_ir.get("features") or {}),
        "compiler_version": SHADOW_COMPILER_VERSION,
    }
    issues = _preflight_issues(sop_input_bundle, states, requirement_manifest)
    reconciliation = sop_input_bundle.get("reconciliation") or {}
    fixed_scripts = _requirements(requirement_manifest, "fixed_script")
    variable_candidates = _requirements(requirement_manifest, "variable")
    guideline_seeds = _requirements(requirement_manifest, "branch") + _requirements(
        requirement_manifest, "terminal_rule"
    )
    coverage_ledger = deepcopy(reconciliation.get("mappings") or [])
    allocation = _build_candidate_allocation(states, requirement_manifest)
    graph_hash = journey_graph_hash(draft)
    frozen = not any(item.get("severity") == "blocking" for item in issues)
    draft["frozen"] = frozen
    draft["freeze_hash"] = graph_hash if frozen else ""
    return {
        "schema_version": "1.0",
        "shadow_mode": True,
        "status": "frozen" if frozen else "draft",
        "main_journey_draft": draft,
        "coverage_ledger": coverage_ledger,
        "source_coverage_ledger": coverage_ledger,
        **allocation,
        "variable_candidates": variable_candidates,
        "fixed_script_candidates": fixed_scripts,
        "global_guidelines": deepcopy(list(global_guidelines or [])),
        "journey_guideline_seeds": guideline_seeds,
        "runtime_capability_ledger": {
            "source_layout": confirmed_ir.get("primary_layout"),
            "state_count": len(states),
            "explicit_edge_count": sum(len(state.get("transitions") or []) for state in states),
            "source_coverage": reconciliation.get("coverage", 0.0),
            "topology_checked": bool((reconciliation.get("topology") or {}).get("checked")),
            "hierarchy_lock": hierarchy_lock,
        },
        "preflight_issues": issues,
        "journey_graph_hash": graph_hash,
        "journey_frozen": frozen,
    }


def select_main_journey_authority(
    legacy_journey: Mapping[str, Any],
    shadow_contract: Mapping[str, Any] | None,
    *,
    authority_config: Mapping[str, Any] | None = None,
) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """Select a frozen Shadow graph only when the rollout contract permits it."""

    legacy = deepcopy(dict(legacy_journey or {}))
    config = dict(authority_config or {})
    enabled = bool(config.get("enabled", False))
    requested = str(config.get("producer") or "shadow_compiler").strip()
    selection_mode = str(config.get("selection_mode") or "legacy_compat").strip()
    shadow = dict(shadow_contract or {})
    draft = shadow.get("main_journey_draft") if isinstance(shadow, dict) else None
    reasons: List[str] = []
    if not enabled:
        reasons.append("feature_disabled")
    if requested != "shadow_compiler":
        reasons.append(f"unsupported_producer:{requested}")
    if not isinstance(draft, dict) or not draft:
        reasons.append("shadow_draft_missing")
    else:
        actual_hash = journey_graph_hash(draft)
        declared_hash = str(shadow.get("journey_graph_hash") or "")
        if shadow.get("journey_frozen") is not True or shadow.get("status") != "frozen":
            reasons.append("shadow_not_frozen")
        if declared_hash != actual_hash:
            reasons.append("shadow_hash_mismatch")
        if any(
            str(item.get("severity") or "").lower() in {"blocking", "blocker", "error"}
            for item in (shadow.get("preflight_issues") or [])
            if isinstance(item, dict)
        ):
            reasons.append("shadow_has_blockers")
        if (
            selection_mode == "quality_gate"
            and isinstance(shadow.get("remaining_guidelines"), list)
            and not shadow["remaining_guidelines"]
        ):
            reasons.append("shadow_has_no_scoped_guidelines")
            if shadow.get("needs_repair_candidate_ids"):
                reasons.append("shadow_unresolved_candidates_without_guidelines")
        if selection_mode == "legacy_compat":
            legacy_ids = {
                str(item.get("state_id") or "")
                for item in (legacy.get("sop_states") or [])
                if isinstance(item, dict)
            }
            shadow_ids = {
                str(item.get("state_id") or "")
                for item in (draft.get("sop_states") or [])
                if isinstance(item, dict)
            }
            if legacy_ids != shadow_ids:
                reasons.append("state_id_set_mismatch")
            if bool(config.get("require_graph_equal", True)) and (
                journey_execution_hash(legacy) != journey_execution_hash(draft)
            ):
                reasons.append("graph_not_yet_equivalent")
        elif selection_mode != "quality_gate":
            reasons.append(f"unsupported_selection_mode:{selection_mode}")

    selected = legacy
    producer = "legacy_assembly"
    if not reasons and isinstance(draft, dict):
        selected = deepcopy(legacy)
        selected["sop_states"] = deepcopy(draft.get("sop_states") or [])
        selected["frozen"] = True
        for state in selected["sop_states"]:
            if not isinstance(state, dict):
                continue
            evidence = state.get("source_evidence") or {}
            state.setdefault("node_key_info", str(evidence.get("quote") or ""))
            state.setdefault("child_journeys", [])
            state.setdefault("description", str(state.get("instruction") or ""))
        producer = "shadow_compiler"

    audit = {
        "requested_producer": requested,
        "selection_mode": selection_mode,
        "selected_producer": producer,
        "feature_enabled": enabled,
        "fallback_reasons": reasons,
        "legacy_graph_hash": journey_graph_hash(legacy),
        "shadow_graph_hash": (
            journey_graph_hash(draft) if isinstance(draft, dict) and draft else ""
        ),
        "selected_graph_hash": journey_graph_hash(selected),
        "legacy_execution_hash": journey_execution_hash(legacy),
        "shadow_execution_hash": (
            journey_execution_hash(draft)
            if isinstance(draft, dict) and draft
            else ""
        ),
        "state_count": len(selected.get("sop_states") or []),
        "shadow_quality_passed": not any(
            reason
            for reason in reasons
            if reason not in {"state_id_set_mismatch", "graph_not_yet_equivalent"}
        ),
        "legacy_equivalent": (
            journey_execution_hash(legacy) == journey_execution_hash(draft)
            if isinstance(draft, dict) and draft
            else False
        ),
    }
    return selected, audit


def _journey_states(journey: Mapping[str, Any]) -> List[Dict[str, Any]]:
    return [
        item
        for item in (journey.get("sop_states") or journey.get("states") or [])
        if isinstance(item, dict)
    ]


def _edge_set(states: Iterable[Mapping[str, Any]]) -> set[tuple[str, str]]:
    return {
        (
            str(state.get("state_id") or state.get("node_id") or state.get("id") or ""),
            str(edge.get("target_state_id") or edge.get("to") or ""),
        )
        for state in states
        for edge in (state.get("transitions") or [])
        if isinstance(edge, dict)
    }


def _semantic_ngrams(value: Any) -> set[str]:
    """Return language-agnostic character grams for short SOP labels/conditions."""

    normalized = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(value or "").lower())
    if not normalized:
        return set()
    if len(normalized) < 2:
        return {normalized}
    return {normalized[index : index + 2] for index in range(len(normalized) - 1)}


def _semantic_text_score(left: Any, right: Any) -> float:
    left_grams = _semantic_ngrams(left)
    right_grams = _semantic_ngrams(right)
    if not left_grams or not right_grams:
        return 0.0
    return (2.0 * len(left_grams & right_grams)) / (
        len(left_grams) + len(right_grams)
    )


def _state_semantic_text(state: Mapping[str, Any]) -> str:
    evidence = state.get("source_evidence") or {}
    return " ".join(
        str(value or "")
        for value in (
            state.get("state_name"),
            state.get("instruction"),
            state.get("node_key_info"),
            evidence.get("quote") if isinstance(evidence, Mapping) else "",
        )
        if value
    )


def _semantic_state_mapping(
    shadow_states: Sequence[Mapping[str, Any]],
    authoritative_states: Sequence[Mapping[str, Any]],
) -> tuple[Dict[str, str], List[Dict[str, Any]]]:
    """Map derived states within an already-matched source branch."""

    shadow_by_id = {
        str(state.get("state_id") or state.get("node_id") or state.get("id") or ""): state
        for state in shadow_states
    }
    actual_by_id = {
        str(state.get("state_id") or state.get("node_id") or state.get("id") or ""): state
        for state in authoritative_states
    }
    mapping = {
        state_id: state_id
        for state_id in shadow_by_id
        if state_id and state_id in actual_by_id
    }
    details: List[Dict[str, Any]] = [
        {
            "shadow_state_id": state_id,
            "authoritative_state_id": state_id,
            "method": "exact_id",
            "confidence": 1.0,
        }
        for state_id in mapping
    ]
    used_actual_ids = set(mapping.values())
    candidates: List[tuple[float, str, str, str, str]] = []

    for shadow_source_id, actual_source_id in list(mapping.items()):
        shadow_source = shadow_by_id[shadow_source_id]
        actual_source = actual_by_id[actual_source_id]
        for shadow_edge in shadow_source.get("transitions") or []:
            if not isinstance(shadow_edge, Mapping):
                continue
            shadow_target_id = str(shadow_edge.get("target_state_id") or "")
            if not shadow_target_id or shadow_target_id in mapping:
                continue
            shadow_target = shadow_by_id.get(shadow_target_id)
            if shadow_target is None:
                continue
            for actual_edge in actual_source.get("transitions") or []:
                if not isinstance(actual_edge, Mapping):
                    continue
                actual_target_id = str(actual_edge.get("target_state_id") or "")
                actual_target = actual_by_id.get(actual_target_id)
                if actual_target is None or actual_target_id in used_actual_ids:
                    continue
                if bool(shadow_target.get("is_end_state")) != bool(
                    actual_target.get("is_end_state")
                ):
                    continue
                condition_score = _semantic_text_score(
                    shadow_edge.get("condition"), actual_edge.get("condition")
                )
                target_score = _semantic_text_score(
                    _state_semantic_text(shadow_target),
                    _state_semantic_text(actual_target),
                )
                candidates.append(
                    (
                        0.7 * condition_score + 0.3 * target_score,
                        shadow_target_id,
                        actual_target_id,
                        shadow_source_id,
                        str(shadow_edge.get("condition") or ""),
                    )
                )

    by_source: Dict[str, Dict[tuple[str, str], tuple[float, str]]] = {}
    for score, shadow_id, actual_id, source_id, condition in candidates:
        pair = (shadow_id, actual_id)
        previous = by_source.setdefault(source_id, {}).get(pair)
        if previous is None or score > previous[0]:
            by_source[source_id][pair] = (score, condition)

    for source_id, pair_scores in by_source.items():
        shadow_targets = sorted({pair[0] for pair in pair_scores})
        best_assignment: List[tuple[str, str, float, str]] = []
        best_rank: tuple[int, float] = (0, 0.0)

        if len(shadow_targets) > 8:
            ranked_targets = []
            for shadow_id in shadow_targets:
                options = sorted(
                    (
                        (score, actual_id, condition)
                        for (candidate_shadow, actual_id), (score, condition) in pair_scores.items()
                        if candidate_shadow == shadow_id
                        and score >= SEMANTIC_STATE_MATCH_MIN_SCORE
                    ),
                    reverse=True,
                )
                best = options[0][0] if options else 0.0
                second = options[1][0] if len(options) > 1 else 0.0
                ranked_targets.append((best - second, best, shadow_id, options))
            assigned_actual: set[str] = set()
            for _, _, shadow_id, options in sorted(ranked_targets, reverse=True):
                for score, actual_id, condition in options:
                    if actual_id in assigned_actual:
                        continue
                    assigned_actual.add(actual_id)
                    best_assignment.append(
                        (shadow_id, actual_id, score, condition)
                    )
                    break
        else:

            def assign(
                index: int,
                assigned_actual: set[str],
                selected: List[tuple[str, str, float, str]],
                total_score: float,
            ) -> None:
                nonlocal best_assignment, best_rank
                if index >= len(shadow_targets):
                    rank = (len(selected), total_score)
                    if rank > best_rank:
                        best_rank = rank
                        best_assignment = list(selected)
                    return
                shadow_id = shadow_targets[index]
                assign(index + 1, assigned_actual, selected, total_score)
                for (candidate_shadow, actual_id), (score, condition) in pair_scores.items():
                    if (
                        candidate_shadow != shadow_id
                        or actual_id in assigned_actual
                        or score < SEMANTIC_STATE_MATCH_MIN_SCORE
                    ):
                        continue
                    assigned_actual.add(actual_id)
                    selected.append((shadow_id, actual_id, score, condition))
                    assign(index + 1, assigned_actual, selected, total_score + score)
                    selected.pop()
                    assigned_actual.remove(actual_id)

            assign(0, set(), [], 0.0)
        for shadow_id, actual_id, score, condition in best_assignment:
            if shadow_id in mapping or actual_id in used_actual_ids:
                continue
            mapping[shadow_id] = actual_id
            used_actual_ids.add(actual_id)
            details.append(
                {
                    "shadow_state_id": shadow_id,
                    "authoritative_state_id": actual_id,
                    "method": "source_branch_semantics",
                    "source_state_id": source_id,
                    "source_condition": condition,
                    "confidence": round(score, 4),
                }
            )
    return mapping, details


def _remap_edges(
    edges: Iterable[tuple[str, str]], mapping: Mapping[str, str]
) -> set[tuple[str, str]]:
    return {
        (mapping.get(source, source), mapping.get(target, target))
        for source, target in edges
    }


def _typical_paths(states: Sequence[Mapping[str, Any]], limit: int = 20) -> List[List[str]]:
    by_id = {
        str(state.get("state_id") or state.get("node_id") or state.get("id") or ""): state
        for state in states
    }
    inbound = {
        target
        for state in states
        for _, target in _edge_set([state])
        if target in by_id
    }
    entries = [state_id for state_id in by_id if state_id not in inbound]
    if not entries and by_id:
        entries = [next(iter(by_id))]
    paths: List[List[str]] = []

    def walk(state_id: str, path: List[str]) -> None:
        if len(paths) >= limit or state_id in path:
            return
        state = by_id.get(state_id) or {}
        next_path = path + [state_id]
        targets = sorted(target for _, target in _edge_set([state]) if target in by_id)
        if state.get("is_end_state") is True or not targets:
            paths.append(next_path)
            return
        for target in targets:
            walk(target, next_path)

    for entry in entries:
        walk(entry, [])
    return paths


def compare_shadow_journey(
    shadow_contract: Mapping[str, Any],
    authoritative_journey: Mapping[str, Any],
    *,
    authoritative_canned_responses: Sequence[Mapping[str, Any]] | None = None,
) -> Dict[str, Any]:
    shadow = shadow_contract.get("main_journey_draft") or {}
    shadow_states = _journey_states(shadow)
    actual_states = _journey_states(authoritative_journey)
    shadow_edges = _edge_set(shadow_states)
    actual_edges = _edge_set(actual_states)
    state_mapping, mapping_details = _semantic_state_mapping(
        shadow_states, actual_states
    )
    semantic_shadow_edges = _remap_edges(shadow_edges, state_mapping)
    shadow_ids = {
        str(state.get("state_id") or state.get("node_id") or state.get("id") or "")
        for state in shadow_states
    }
    actual_ids = {
        str(state.get("state_id") or state.get("node_id") or state.get("id") or "")
        for state in actual_states
    }
    unmapped_shadow_ids = sorted(shadow_ids - set(state_mapping))
    unmapped_actual_ids = sorted(actual_ids - set(state_mapping.values()))
    shadow_terminals = sum(state.get("is_end_state") is True for state in shadow_states)
    actual_terminals = sum(state.get("is_end_state") is True for state in actual_states)
    semantic_shadow_terminals = {
        state_mapping.get(
            str(state.get("state_id") or state.get("node_id") or state.get("id") or ""),
            str(state.get("state_id") or state.get("node_id") or state.get("id") or ""),
        )
        for state in shadow_states
        if state.get("is_end_state") is True
    }
    actual_terminal_ids = {
        str(state.get("state_id") or state.get("node_id") or state.get("id") or "")
        for state in actual_states
        if state.get("is_end_state") is True
    }
    shadow_scripts = len(shadow_contract.get("fixed_script_candidates") or [])
    state_scripts = sum(
        len(state.get("fixed_scripts") or state.get("canned_responses") or [])
        for state in actual_states
    )
    canned_bindings = sum(
        bool(
            item.get("fixed_script_source")
            or item.get("source_unit_ids")
            or item.get("bind_guideline_ids")
        )
        for item in (authoritative_canned_responses or [])
        if isinstance(item, Mapping)
    )
    actual_scripts = canned_bindings if authoritative_canned_responses is not None else state_scripts
    shadow_paths = _typical_paths(shadow_states)
    actual_paths = _typical_paths(actual_states)
    shadow_path_set = {tuple(path) for path in shadow_paths}
    actual_path_set = {tuple(path) for path in actual_paths}
    semantic_shadow_path_set = {
        tuple(state_mapping.get(state_id, state_id) for state_id in path)
        for path in shadow_paths
    }
    authoritative_covered = sum(
        bool(
            state.get("source_unit_ids")
            or state.get("source_evidence")
            or state.get("node_key_info")
        )
        for state in actual_states
    )
    semantic_topology_equal = (
        not unmapped_shadow_ids
        and not unmapped_actual_ids
        and semantic_shadow_edges == actual_edges
        and semantic_shadow_terminals == actual_terminal_ids
    )
    return {
        "shadow_mode": True,
        "shadow_graph_hash": str(shadow_contract.get("journey_graph_hash") or ""),
        "authoritative_graph_hash": journey_graph_hash(authoritative_journey),
        "state_count": {
            "shadow": len(shadow_states),
            "authoritative": len(actual_states),
            "delta": len(shadow_states) - len(actual_states),
        },
        "explicit_edges": {
            "shadow": len(shadow_edges),
            "authoritative": len(actual_edges),
            "missing_from_authoritative": sorted(shadow_edges - actual_edges),
            "extra_in_authoritative": sorted(actual_edges - shadow_edges),
        },
        "state_identity": {
            "mapped_count": len(state_mapping),
            "mappings": mapping_details,
            "unmapped_shadow_state_ids": unmapped_shadow_ids,
            "unmapped_authoritative_state_ids": unmapped_actual_ids,
        },
        "semantic_topology": {
            "equal": semantic_topology_equal,
            "missing_from_authoritative": sorted(
                semantic_shadow_edges - actual_edges
            ),
            "extra_in_authoritative": sorted(
                actual_edges - semantic_shadow_edges
            ),
            "terminal_mismatch": sorted(
                semantic_shadow_terminals ^ actual_terminal_ids
            ),
        },
        "terminal_count": {
            "shadow": shadow_terminals,
            "authoritative": actual_terminals,
            "delta": shadow_terminals - actual_terminals,
        },
        "source_coverage": {
            "shadow": (shadow_contract.get("runtime_capability_ledger") or {}).get(
                "source_coverage", 0.0
            ),
            "authoritative": round(
                authoritative_covered / len(actual_states), 4
            ) if actual_states else 0.0,
        },
        "typical_paths": {
            "shadow_count": len(shadow_paths),
            "authoritative_count": len(actual_paths),
            "missing_from_authoritative": [
                list(path) for path in sorted(shadow_path_set - actual_path_set)
            ],
            "extra_in_authoritative": [
                list(path) for path in sorted(actual_path_set - shadow_path_set)
            ],
            "semantic_missing_from_authoritative": [
                list(path)
                for path in sorted(semantic_shadow_path_set - actual_path_set)
            ],
            "semantic_extra_in_authoritative": [
                list(path)
                for path in sorted(actual_path_set - semantic_shadow_path_set)
            ],
        },
        "fixed_script_responsibility": {
            "shadow_candidates": shadow_scripts,
            "authoritative_bindings": actual_scripts,
        },
        "graph_equal": journey_graph_hash(shadow) == journey_graph_hash(authoritative_journey),
        "semantic_topology_equal": semantic_topology_equal,
    }


def load_main_journey_from_package(package_dir: Path) -> Dict[str, Any]:
    if not package_dir.exists():
        return {}
    candidates = sorted(package_dir.glob("agents/*/02_journeys/*/sop.json"))
    for path in candidates:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict) and str(payload.get("sop_type") or "").lower() == "main":
            return payload
    return {}


def load_canned_responses_from_package(package_dir: Path) -> List[Dict[str, Any]]:
    """Load source/binding metadata from the authoritative agent package."""

    if not package_dir.exists():
        return []
    for path in sorted(
        package_dir.glob("agents/*/01_agent_rules/agent_canned_responses.json")
    ):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict):
            for key in ("agent_canned_responses", "canned_responses", "items"):
                items = payload.get(key)
                if isinstance(items, list):
                    return [item for item in items if isinstance(item, dict)]
    return []
