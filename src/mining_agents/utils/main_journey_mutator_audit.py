"""Registry and execution audit for post-freeze Main Journey mutators."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from copy import deepcopy
from typing import Any, Dict, Mapping, Sequence

from .api3_journey_delta import journey_graph_hash, journey_state_hashes


MAIN_JOURNEY_MUTATOR_REGISTRY: Dict[str, Dict[str, Any]] = {
    "materialize_source_backed_work_order_condition": {
        "owner_stage": "step8_local",
        "allowed_operations": ["add_edge"],
        "evidence_requirement": "confirmed work-order condition and unique existing target",
        "retained": True,
    },
    "drop_misrouted_entry_conditions": {
        "owner_stage": "step8_local",
        "allowed_operations": ["drop_edge"],
        "evidence_requirement": "source entry condition and existing consent/reject exits",
        "retained": True,
    },
    "bind_scenario_variables": {
        "owner_stage": "step8_local",
        "allowed_operations": ["update_state_fields", "set_condition"],
        "evidence_requirement": "SOP-grounded variable binding report",
        "retained": True,
    },
    "finalize_main_journey_description": {
        "owner_stage": "step8_local",
        "allowed_operations": [],
        "evidence_requirement": "assembled Journey stages and original SOP",
        "retained": True,
    },
    "sanitize_main_sop_state_fields": {
        "owner_stage": "step8_local",
        "allowed_operations": ["update_state_fields", "drop_edge"],
        "evidence_requirement": "runtime schema and field whitelist",
        "retained": True,
    },
    "restore_confirmed_source_scripts": {
        "owner_stage": "step8_local",
        "allowed_operations": ["update_state_fields"],
        "evidence_requirement": "confirmed sopMarkdown fixed scripts",
        "retained": True,
    },
    "ensure_pre_terminal_safety_transition": {
        "owner_stage": "step8_local",
        "allowed_operations": ["add_edge"],
        "evidence_requirement": "configured_safety_policy",
        "retained": True,
    },
    "apply_observable_exit_conditions": {
        "owner_stage": "step8_local",
        "allowed_operations": ["update_state_fields"],
        "evidence_requirement": "observable transition contract",
        "retained": True,
    },
    "drop_dangling_transitions": {
        "owner_stage": "step8_local",
        "allowed_operations": ["drop_edge"],
        "evidence_requirement": "target state does not exist",
        "retained": True,
    },
    "apply_source_contract_branch_edges": {
        "owner_stage": "step8_local",
        "allowed_operations": ["add_edge", "drop_edge", "set_condition"],
        "evidence_requirement": "source_contract",
        "retained": True,
    },
    "restore_source_backed_customer_exits": {
        "owner_stage": "step8_local",
        "allowed_operations": ["add_edge", "drop_edge", "set_condition"],
        "evidence_requirement": "exact SOP customer branch and unique existing target",
        "retained": True,
    },
    "remove_ungrounded_opening_seconds": {
        "owner_stage": "step8_local",
        "allowed_operations": ["update_state_fields"],
        "evidence_requirement": "original SOP and confirmed answers lack the generated opening duration",
        "retained": True,
    },
    "align_semantic_terminal_routes": {
        "owner_stage": "step8_local",
        "allowed_operations": ["add_edge", "drop_edge", "set_condition"],
        "evidence_requirement": "source terminal semantics",
        "retained": True,
    },
    "repair_exclusive_exits_and_continue_edges": {
        "owner_stage": "step8_local",
        "allowed_operations": ["add_edge", "drop_edge", "set_condition"],
        "evidence_requirement": "source branch polarity",
        "retained": True,
    },
    "repair_unreachable_states": {
        "owner_stage": "step8_local",
        "allowed_operations": ["add_edge"],
        "evidence_requirement": "source_contract or source_hierarchy",
        "retained": True,
    },
    "lock_hierarchy_transitions": {
        "owner_stage": "step8_local",
        "allowed_operations": ["add_edge", "drop_edge", "set_condition"],
        "evidence_requirement": "source_hierarchy",
        "retained": True,
    },
    "lock_inline_flow_transitions": {
        "owner_stage": "step8_local",
        "allowed_operations": [
            "add_edge",
            "drop_edge",
            "set_condition",
            "unmark_terminal",
        ],
        "evidence_requirement": "confirmed inline-flow IR",
        "retained": True,
    },
    "restore_numbered_child_edges": {
        "owner_stage": "step8_local",
        "allowed_operations": ["add_edge"],
        "evidence_requirement": "source_hierarchy",
        "retained": True,
    },
    "prune_orphan_source_contract_terminals": {
        "owner_stage": "step8_local",
        "allowed_operations": ["drop_edge"],
        "evidence_requirement": "unreachable synthetic terminal without source path",
        "retained": True,
    },
    "build_main_state_descriptions": {
        "owner_stage": "step8_local",
        "allowed_operations": ["update_state_fields"],
        "evidence_requirement": "assembled state and transition semantics",
        "retained": True,
    },
    "review_assembled_journey_graph": {
        "owner_stage": "step8_local",
        "allowed_operations": ["update_state_fields", "add_edge", "drop_edge", "set_condition"],
        "evidence_requirement": "immutable SOP evidence and transactional regression checks",
        "retained": True,
    },
    "enforce_terminal_no_outbound": {
        "owner_stage": "step8_local",
        "allowed_operations": ["drop_edge"],
        "evidence_requirement": "terminal invariant",
        "retained": True,
    },
    "post_polish_second_repair": {
        "owner_stage": "step8_local",
        "allowed_operations": ["add_edge", "drop_edge", "set_condition"],
        "evidence_requirement": "source-backed graph regression transaction",
        "retained": True,
    },
    "infer_connectivity_edges": {
        "owner_stage": "step3_rework",
        "allowed_operations": [],
        "evidence_requirement": "not authorized after freeze; emit repair request",
        "retained": False,
    },
    "repair_transition_semantics": {
        "owner_stage": "step8_local",
        "allowed_operations": ["set_condition"],
        "evidence_requirement": "existing edge and source-backed state semantics",
        "retained": True,
    },
    "repair_response_trigger_exits": {
        "owner_stage": "step8_local",
        "allowed_operations": ["set_condition", "update_state_fields"],
        "evidence_requirement": "conditional response trigger and observable resolution",
        "retained": True,
    },
    "repair_generic_close_exits": {
        "owner_stage": "step8_local",
        "allowed_operations": ["set_condition", "update_state_fields"],
        "evidence_requirement": "generated close edge and observable customer completion",
        "retained": True,
    },
    "complete_source_choice_to_end": {
        "owner_stage": "step8_local",
        "allowed_operations": ["add_edge", "set_condition", "update_state_fields"],
        "evidence_requirement": "source-backed handoff or link fulfillment choice",
        "retained": True,
    },
    "repair_low_signal_transition_conditions": {
        "owner_stage": "step8_local",
        "allowed_operations": ["set_condition"],
        "evidence_requirement": "existing target state semantics",
        "retained": True,
    },
    "repair_answer_routing_transitions": {
        "owner_stage": "step8_local",
        "allowed_operations": ["set_condition"],
        "evidence_requirement": "confirmed answer routing semantics",
        "retained": True,
    },
    "repair_duplicate_transition_conditions": {
        "owner_stage": "step8_local",
        "allowed_operations": ["set_condition"],
        "evidence_requirement": "existing target state semantics",
        "retained": True,
    },
    "prune_redundant_same_target_transitions": {
        "owner_stage": "step8_local",
        "allowed_operations": ["drop_edge"],
        "evidence_requirement": "same source and target with redundant sequence edge",
        "retained": True,
    },
    "sanitize_payload_for_primary_language": {
        "owner_stage": "step9_translation",
        "allowed_operations": ["update_state_fields", "set_condition"],
        "evidence_requirement": "requested output language",
        "retained": True,
    },
    "fill_missing_instruction_points_from_source": {
        "owner_stage": "step8_local",
        "allowed_operations": ["update_state_fields"],
        "evidence_requirement": "immutable SOP source point",
        "retained": True,
    },
    "complete_defective_instructions": {
        "owner_stage": "step8_local",
        "allowed_operations": ["update_state_fields"],
        "evidence_requirement": "immutable SOP evidence; no state or edge changes",
        "retained": True,
    },
    "select_main_journey_authority": {
        "owner_stage": "step8_assembly",
        "allowed_operations": ["update_state_fields", "add_edge", "drop_edge", "set_condition"],
        "evidence_requirement": "frozen shadow rollout gate",
        "retained": True,
    },
    "apply_context_element_bindings": {
        "owner_stage": "step8_assembly",
        "allowed_operations": ["update_state_fields"],
        "evidence_requirement": "context element blueprint and tool registry",
        "retained": True,
    },
    "finalize_main_sop_assembly": {
        "owner_stage": "step8_assembly",
        "allowed_operations": ["update_state_fields"],
        "evidence_requirement": "final assembled SOP file",
        "retained": True,
    },
    "mark_source_success_terminal": {
        "owner_stage": "step8_local",
        "allowed_operations": ["mark_terminal"],
        "evidence_requirement": "unique success leaf in confirmed SOP",
        "retained": True,
    },
}


def _stable_hash(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def journey_content_hash(journey: Mapping[str, Any]) -> str:
    return _stable_hash(journey)


def registered_main_journey_mutators() -> list[Dict[str, Any]]:
    return [
        {"function_name": name, **deepcopy(spec)}
        for name, spec in MAIN_JOURNEY_MUTATOR_REGISTRY.items()
    ]


def _state_map(journey: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    return {
        str(state.get("state_id") or state.get("node_id") or state.get("id") or ""): state
        for state in (journey.get("sop_states") or journey.get("states") or [])
        if isinstance(state, Mapping)
        and str(state.get("state_id") or state.get("node_id") or state.get("id") or "")
    }


def _transition_conditions(state: Mapping[str, Any]) -> Dict[str, Counter[str]]:
    grouped: Dict[str, Counter[str]] = {}
    for edge in state.get("transitions") or []:
        if not isinstance(edge, Mapping):
            continue
        target = str(edge.get("target_state_id") or edge.get("to") or "").strip()
        if not target:
            continue
        grouped.setdefault(target, Counter())[str(edge.get("condition") or "").strip()] += 1
    return grouped


def observed_mutator_operations(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> list[str]:
    """Classify the effective mutation using the Step8 Patch operation vocabulary."""

    operations: set[str] = set()
    before_states = _state_map(before)
    after_states = _state_map(after)
    before_ids = set(before_states)
    after_ids = set(after_states)
    if after_ids - before_ids:
        operations.add("add_state")
    if before_ids - after_ids:
        operations.add("drop_state")

    for state_id in before_ids & after_ids:
        old = before_states[state_id]
        new = after_states[state_id]
        old_terminal = old.get("is_end_state") is True
        new_terminal = new.get("is_end_state") is True
        if old_terminal != new_terminal:
            operations.add("mark_terminal" if new_terminal else "unmark_terminal")

        old_edges = _transition_conditions(old)
        new_edges = _transition_conditions(new)
        for target in set(old_edges) | set(new_edges):
            old_conditions = old_edges.get(target, Counter())
            new_conditions = new_edges.get(target, Counter())
            old_count = sum(old_conditions.values())
            new_count = sum(new_conditions.values())
            if new_count > old_count:
                operations.add("add_edge")
            elif new_count < old_count:
                operations.add("drop_edge")
            elif old_count and old_conditions != new_conditions:
                operations.add("set_condition")

        old_fields = {
            key: value
            for key, value in old.items()
            if key not in {"transitions", "is_end_state"}
        }
        new_fields = {
            key: value
            for key, value in new.items()
            if key not in {"transitions", "is_end_state"}
        }
        if old_fields != new_fields:
            operations.add("update_state_fields")
    return sorted(operations)


def mutator_authorization_issues(record: Mapping[str, Any]) -> list[str]:
    name = str(record.get("function_name") or "")
    spec = MAIN_JOURNEY_MUTATOR_REGISTRY.get(name)
    if spec is None:
        return [f"unregistered mutator `{name}`"]
    issues: list[str] = []
    if record.get("added_state_ids") or record.get("dropped_state_ids"):
        issues.append(f"frozen state set changed by `{name}`")
    if record.get("changed") and not bool(spec.get("retained")):
        issues.append(f"disabled mutator `{name}` changed the journey")
    allowed = set(spec.get("allowed_operations") or [])
    observed = set(record.get("observed_operations") or [])
    unauthorized = sorted(observed - allowed - {"add_state", "drop_state"})
    if unauthorized:
        issues.append(
            f"mutator `{name}` used unauthorized operations: {','.join(unauthorized)}"
        )
    return issues


def mark_mutator_record_rolled_back(
    record: Mapping[str, Any],
    *,
    rollback_journey: Mapping[str, Any],
    authorization_issues: Sequence[str],
) -> Dict[str, Any]:
    rolled_back = deepcopy(dict(record))
    rolled_back["attempted_output_hash"] = rolled_back.get("output_hash")
    rolled_back["attempted_output_graph_hash"] = rolled_back.get("output_graph_hash")
    rolled_back["attempted_operations"] = list(
        rolled_back.get("observed_operations") or []
    )
    rolled_back["attempted_changed_state_ids"] = list(
        rolled_back.get("changed_state_ids") or []
    )
    rolled_back["attempted_added_state_ids"] = list(
        rolled_back.get("added_state_ids") or []
    )
    rolled_back["attempted_dropped_state_ids"] = list(
        rolled_back.get("dropped_state_ids") or []
    )
    rolled_back["output_hash"] = journey_content_hash(rollback_journey)
    rolled_back["output_graph_hash"] = journey_graph_hash(rollback_journey)
    rolled_back["changed"] = False
    rolled_back["observed_operations"] = []
    rolled_back["changed_state_ids"] = []
    rolled_back["added_state_ids"] = []
    rolled_back["dropped_state_ids"] = []
    rolled_back["committed"] = False
    rolled_back["rolled_back"] = True
    rolled_back["authorization_issues"] = list(authorization_issues)
    return rolled_back


def build_mutator_execution_record(
    function_name: str,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    evidence: str,
    metadata: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Build an immutable audit record and reject undeclared mutators."""

    if function_name not in MAIN_JOURNEY_MUTATOR_REGISTRY:
        raise ValueError(f"unregistered main journey mutator: {function_name}")
    spec = MAIN_JOURNEY_MUTATOR_REGISTRY[function_name]
    before_hashes = journey_state_hashes(before)
    after_hashes = journey_state_hashes(after)
    before_ids = set(before_hashes)
    after_ids = set(after_hashes)
    changed_ids = sorted(
        state_id
        for state_id in before_ids & after_ids
        if before_hashes[state_id] != after_hashes[state_id]
    )
    input_hash = _stable_hash(before)
    output_hash = _stable_hash(after)
    return {
        "function_name": function_name,
        **deepcopy(spec),
        "evidence": evidence,
        "input_hash": input_hash,
        "output_hash": output_hash,
        "input_graph_hash": journey_graph_hash(before),
        "output_graph_hash": journey_graph_hash(after),
        "changed": input_hash != output_hash,
        "observed_operations": observed_mutator_operations(before, after),
        "changed_state_ids": changed_ids,
        "added_state_ids": sorted(after_ids - before_ids),
        "dropped_state_ids": sorted(before_ids - after_ids),
        "metadata": deepcopy(dict(metadata or {})),
    }


def validate_mutator_execution_records(records: list[Mapping[str, Any]]) -> list[str]:
    issues: list[str] = []
    for index, record in enumerate(records):
        name = str(record.get("function_name") or "")
        spec = MAIN_JOURNEY_MUTATOR_REGISTRY.get(name)
        if spec is None:
            issues.append(f"records[{index}]: unregistered mutator `{name}`")
            continue
        if not record.get("rolled_back"):
            issues.extend(
                f"records[{index}]: {issue}"
                for issue in mutator_authorization_issues(record)
            )
        if not str(record.get("input_hash") or "").startswith("sha256:"):
            issues.append(f"records[{index}]: input_hash missing")
        if not str(record.get("output_hash") or "").startswith("sha256:"):
            issues.append(f"records[{index}]: output_hash missing")
        if not str(record.get("evidence") or "").strip():
            issues.append(f"records[{index}]: evidence missing")
        if index > 0:
            previous_output = str(records[index - 1].get("output_hash") or "")
            current_input = str(record.get("input_hash") or "")
            if previous_output and current_input and previous_output != current_input:
                issues.append(
                    f"records[{index}]: untracked mutation before `{name}`"
                )
    return issues
