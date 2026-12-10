"""Deterministic, transactional JourneyDelta primitives for API3."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any, Dict, Iterable, List, Mapping, Sequence


JOURNEY_DELTA_SCHEMA_VERSION = "1.0"
DEFAULT_JOURNEY_OPERATIONS = frozenset(
    {
        "set_instruction",
        "set_transition_condition",
        "add_transition",
        "drop_transition",
        "add_state",
        "drop_state",
        "mark_terminal",
        "unmark_terminal",
    }
)


class JourneyDeltaError(ValueError):
    """The complete delta was rejected and no mutation was committed."""


def _stable_hash(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _states(journey: Mapping[str, Any]) -> List[Dict[str, Any]]:
    raw = journey.get("sop_states")
    if not isinstance(raw, list):
        raw = journey.get("states")
    return [item for item in (raw or []) if isinstance(item, dict)]


def _state_id(state: Mapping[str, Any]) -> str:
    return str(state.get("state_id") or state.get("id") or state.get("node_id") or "").strip()


def journey_graph_projection(journey: Mapping[str, Any]) -> Dict[str, Any]:
    """Return the stable execution graph, excluding mutable presentation text."""

    projected = []
    for state in _states(journey):
        transitions = [
            {
                "target_state_id": str(
                    edge.get("target_state_id")
                    or edge.get("target_node_id")
                    or edge.get("to")
                    or ""
                ).strip(),
                "condition": str(edge.get("condition") or "").strip(),
            }
            for edge in (state.get("transitions") or [])
            if isinstance(edge, dict)
        ]
        projected.append(
            {
                "state_id": _state_id(state),
                "is_end_state": state.get("is_end_state") is True,
                "source_unit_ids": sorted(
                    str(item).strip()
                    for item in (state.get("source_unit_ids") or [])
                    if str(item).strip()
                ),
                "transitions": transitions,
            }
        )
    return {"states": projected}


def journey_graph_hash(journey: Mapping[str, Any]) -> str:
    return _stable_hash(journey_graph_projection(journey))


def journey_state_hashes(journey: Mapping[str, Any]) -> Dict[str, str]:
    return {_state_id(state): _stable_hash(state) for state in _states(journey) if _state_id(state)}


def _validate_graph(journey: Mapping[str, Any]) -> None:
    states = _states(journey)
    ids = [_state_id(state) for state in states]
    if not ids or any(not state_id for state_id in ids):
        raise JourneyDeltaError("journey must contain states with non-empty IDs")
    if len(ids) != len(set(ids)):
        raise JourneyDeltaError("journey contains duplicate state IDs")
    valid_ids = set(ids)
    for state in states:
        source_id = _state_id(state)
        transitions = [edge for edge in (state.get("transitions") or []) if isinstance(edge, dict)]
        if state.get("is_end_state") is True and transitions:
            raise JourneyDeltaError(f"terminal state `{source_id}` has outbound transitions")
        for edge in transitions:
            target_id = str(edge.get("target_state_id") or edge.get("to") or "").strip()
            if target_id not in valid_ids:
                raise JourneyDeltaError(f"transition `{source_id}` -> `{target_id}` is dangling")


def _source_unit_coverage(journey: Mapping[str, Any]) -> set[str]:
    return {
        str(source_id)
        for state in _states(journey)
        for source_id in (state.get("source_unit_ids") or [])
        if str(source_id)
    }


def _reachable_state_ids(journey: Mapping[str, Any]) -> set[str]:
    states = _states(journey)
    by_id = {_state_id(state): state for state in states if _state_id(state)}
    if not by_id:
        return set()
    entry = str(journey.get("entry_node") or journey.get("entry_state_id") or "").strip()
    if entry not in by_id:
        entry = next(iter(by_id))
    reachable: set[str] = set()
    pending = [entry]
    while pending:
        current = pending.pop()
        if current in reachable or current not in by_id:
            continue
        reachable.add(current)
        pending.extend(
            str(edge.get("target_state_id") or edge.get("to") or "").strip()
            for edge in (by_id[current].get("transitions") or [])
            if isinstance(edge, dict)
        )
    return reachable


def _issue_acceptance(journey: Mapping[str, Any], issue: Mapping[str, Any]) -> tuple[bool, str]:
    code = str(issue.get("code") or "").strip().upper()
    states = _states(journey)
    by_id = {_state_id(state): state for state in states if _state_id(state)}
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

    if code == "SOURCE_UNIT_MISSING":
        source_units = {
            str(item) for item in (issue.get("source_unit_ids") or []) if str(item)
        }
        counts = {
            source_unit: sum(
                source_unit in {str(item) for item in (state.get("source_unit_ids") or [])}
                for state in states
            )
            for source_unit in source_units
        }
        passed = bool(counts) and all(count == 1 for count in counts.values())
        return passed, f"source_unit_counts={counts}"

    if code == "EXPLICIT_EDGE_MISSING":
        evidence = issue.get("evidence") if isinstance(issue.get("evidence"), Mapping) else {}
        from_unit = str(evidence.get("from_source_unit_id") or "")
        to_unit = str(evidence.get("to_source_unit_id") or "")
        source_states = [
            state for state in states if from_unit in {str(v) for v in (state.get("source_unit_ids") or [])}
        ]
        target_states = {
            _state_id(state)
            for state in states
            if to_unit in {str(v) for v in (state.get("source_unit_ids") or [])}
        }
        passed = bool(source_states and target_states) and any(
            str(edge.get("target_state_id") or edge.get("to") or "") in target_states
            for state in source_states
            for edge in (state.get("transitions") or [])
            if isinstance(edge, dict)
        )
        return passed, f"explicit_edge={from_unit}->{to_unit}"

    if code in {"DANGLING_TRANSITION", "TERMINAL_OUTBOUND"}:
        try:
            _validate_graph(journey)
        except JourneyDeltaError as error:
            return False, str(error)
        return True, "graph invariant passed"

    state = by_id.get(source_id)
    if code in {"MISSING_INSTRUCTION", "INSTRUCTION_INCOMPLETE"} and state is not None:
        passed = bool(str(state.get("instruction") or "").strip())
        return passed, "instruction is non-empty" if passed else "instruction is empty"

    if code == "REQUIREMENT_ACTION_NOT_MAPPED" and state is not None:
        expected_action = "".join(
            str(issue.get("expected_action") or "").lower().split()
        )
        instruction = "".join(str(state.get("instruction") or "").lower().split())
        passed = bool(expected_action and expected_action in instruction)
        return passed, f"required_action_present={passed}"

    if source_id and target_id and state is not None:
        edges = [
            edge
            for edge in (state.get("transitions") or [])
            if isinstance(edge, dict)
            and str(edge.get("target_state_id") or edge.get("to") or "") == target_id
        ]
        expected_condition = str(issue.get("expected_condition") or "").strip()
        if code in {
            "POLARITY_MISMATCH",
            "DUPLICATE_CONDITION",
            "BLACKBOX_CONDITION",
        } and not expected_condition:
            return False, "semantic condition issue has no expected_condition"
        passed = bool(edges) and (
            not expected_condition
            or any(str(edge.get("condition") or "").strip() == expected_condition for edge in edges)
        )
        return passed, f"edge={source_id}->{target_id}"

    return False, "acceptance check has no deterministic evaluator"


def apply_journey_delta(
    journey: Mapping[str, Any],
    delta: Mapping[str, Any],
    *,
    allowed_operations: Iterable[str] = DEFAULT_JOURNEY_OPERATIONS,
    allowed_source_unit_ids: Iterable[str] = (),
    allowed_state_ids: Iterable[str] = (),
    issue_contracts: Sequence[Mapping[str, Any]] = (),
    new_id_prefix: str = "state_repair_",
    max_new_elements: int = 0,
) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """Apply a JourneyDelta atomically and return the committed copy plus audit."""

    if str(delta.get("schema_version") or "") != JOURNEY_DELTA_SCHEMA_VERSION:
        raise JourneyDeltaError("unsupported JourneyDelta schema_version")
    delta_id = str(delta.get("delta_id") or "").strip()
    if not delta_id:
        raise JourneyDeltaError("delta_id is required")
    current = deepcopy(dict(journey))
    audit_meta = current.setdefault("repair_metadata", {})
    applied_ids = audit_meta.setdefault("applied_delta_ids", [])
    if delta_id in applied_ids:
        return current, {
            "delta_id": delta_id,
            "applied": False,
            "idempotent_replay": True,
            "changed_ids": [],
            "field_diffs": [],
        }
    expected_hash = str(delta.get("base_graph_hash") or "").strip()
    actual_hash = journey_graph_hash(current)
    if expected_hash != actual_hash:
        raise JourneyDeltaError(
            f"base_graph_hash mismatch: expected `{expected_hash}`, actual `{actual_hash}`"
        )
    operations = [item for item in (delta.get("operations") or []) if isinstance(item, dict)]
    operation_ids = [str(item.get("operation_id") or "").strip() for item in operations]
    if any(not item for item in operation_ids) or len(operation_ids) != len(set(operation_ids)):
        raise JourneyDeltaError("operation_id must be non-empty and unique")
    allowed_ops = {str(item) for item in allowed_operations}
    allowed_sources = {str(item) for item in allowed_source_unit_ids if str(item)}
    allowed_states = {str(item) for item in allowed_state_ids if str(item)}
    states = _states(current)
    state_key = "sop_states" if isinstance(current.get("sop_states"), list) else "states"
    by_id = {_state_id(state): state for state in states}
    before_hashes = journey_state_hashes(current)
    before_source_units = _source_unit_coverage(current)
    before_reachable = _reachable_state_ids(current)
    changed_ids: set[str] = set()
    field_diffs: List[Dict[str, Any]] = []
    added_count = 0

    def record(target_id: str, path: str, before: Any, after: Any) -> None:
        changed_ids.add(target_id)
        field_diffs.append(
            {"target_id": target_id, "path": path, "before": before, "after": after}
        )

    for operation_index, operation in enumerate(operations):
        op = str(operation.get("op") or "").strip()
        target_id = str(operation.get("target_id") or "").strip()
        if op not in allowed_ops:
            raise JourneyDeltaError(f"operation `{op}` is not authorized")
        if op != "add_state" and allowed_states and target_id not in allowed_states:
            raise JourneyDeltaError(f"target state `{target_id}` is not allowlisted")
        source_refs = {str(item) for item in (operation.get("source_refs") or []) if str(item)}
        if allowed_sources and not source_refs <= allowed_sources:
            raise JourneyDeltaError(
                f"operation `{operation_ids[operation_index]}` has unauthorized source_refs"
            )
        if op in {"add_state", "add_transition"} and allowed_sources and not source_refs:
            raise JourneyDeltaError(f"operation `{operation_ids[operation_index]}` requires source_refs")
        if op == "add_state":
            value = deepcopy(operation.get("value"))
            if not isinstance(value, dict):
                raise JourneyDeltaError("add_state value must be an object")
            new_id = _state_id(value)
            if not new_id.startswith(new_id_prefix) or new_id in by_id:
                raise JourneyDeltaError("add_state ID violates prefix or uniqueness constraint")
            added_count += 1
            if added_count > max_new_elements:
                raise JourneyDeltaError("max_new_elements exceeded")
            value.setdefault("source_unit_ids", sorted(source_refs))
            states.append(value)
            by_id[new_id] = value
            record(new_id, "/states", None, value)
            continue
        state = by_id.get(target_id)
        transition_target_id = str(operation.get("transition_id") or "").strip()
        if state is None and op in {"set_transition_condition", "drop_transition"}:
            for candidate in states:
                for edge in candidate.get("transitions") or []:
                    if isinstance(edge, dict) and str(edge.get("transition_id") or "") == target_id:
                        state = candidate
                        transition_target_id = target_id
                        break
                if state is not None:
                    break
        if state is None:
            raise JourneyDeltaError(f"target state `{target_id}` does not exist")
        if op == "set_instruction":
            before = state.get("instruction")
            state["instruction"] = str(operation.get("value") or "").strip()
            record(target_id, "/instruction", before, state["instruction"])
        elif op in {"set_transition_condition", "drop_transition"}:
            transition_id = str(
                transition_target_id or operation.get("path") or ""
            ).strip()
            transitions = [edge for edge in (state.get("transitions") or []) if isinstance(edge, dict)]
            selected = None
            for index, edge in enumerate(transitions):
                edge_id = str(edge.get("transition_id") or f"{target_id}:tr:{index + 1}")
                if transition_id in {edge_id, str(index), str(index + 1)}:
                    selected = (index, edge)
                    break
            if selected is None:
                raise JourneyDeltaError(f"transition `{transition_id}` does not exist")
            index, edge = selected
            if op == "drop_transition":
                transitions.pop(index)
                state["transitions"] = transitions
                record(_state_id(state), f"/transitions/{index}", edge, None)
            else:
                before = edge.get("condition")
                edge["condition"] = str(operation.get("value") or "").strip()
                state["transitions"] = transitions
                record(
                    _state_id(state),
                    f"/transitions/{index}/condition",
                    before,
                    edge["condition"],
                )
        elif op == "add_transition":
            value = deepcopy(operation.get("value"))
            if not isinstance(value, dict):
                raise JourneyDeltaError("add_transition value must be an object")
            transitions = [edge for edge in (state.get("transitions") or []) if isinstance(edge, dict)]
            transitions.append(value)
            state["transitions"] = transitions
            record(target_id, "/transitions/-", None, value)
        elif op in {"mark_terminal", "unmark_terminal"}:
            before = state.get("is_end_state") is True
            after = op == "mark_terminal"
            if after and state.get("transitions"):
                raise JourneyDeltaError(
                    f"mark_terminal `{target_id}` requires outbound transitions to be removed first"
                )
            state["is_end_state"] = after
            record(target_id, "/is_end_state", before, after)
        elif op == "drop_state":
            inbound = [
                _state_id(candidate)
                for candidate in states
                for edge in (candidate.get("transitions") or [])
                if isinstance(edge, dict)
                and str(edge.get("target_state_id") or edge.get("to") or "") == target_id
            ]
            if inbound and not operation.get("cascade"):
                raise JourneyDeltaError(f"drop_state `{target_id}` requires cascade declaration")
            if inbound:
                for candidate in states:
                    candidate["transitions"] = [
                        edge
                        for edge in (candidate.get("transitions") or [])
                        if not isinstance(edge, dict)
                        or str(edge.get("target_state_id") or edge.get("to") or "") != target_id
                    ]
            states.remove(state)
            by_id.pop(target_id, None)
            record(target_id, "/states", state, None)
    current[state_key] = states
    expected_unchanged = delta.get("expected_unchanged_hashes") or {}
    after_hashes = journey_state_hashes(current)
    for state_id, expected in expected_unchanged.items() if isinstance(expected_unchanged, dict) else []:
        if state_id in changed_ids or before_hashes.get(state_id) != expected or after_hashes.get(state_id) != expected:
            raise JourneyDeltaError(f"immutable state hash changed for `{state_id}`")
    _validate_graph(current)
    if not _source_unit_coverage(current) >= before_source_units:
        raise JourneyDeltaError("source unit coverage regressed")
    if len(_reachable_state_ids(current)) < len(before_reachable):
        raise JourneyDeltaError("reachable state count regressed")

    requested_issue_ids = {
        str(item) for item in (delta.get("issue_ids") or []) if str(item)
    }
    contracts_by_id = {
        str(issue.get("issue_id") or ""): issue
        for issue in issue_contracts
        if isinstance(issue, Mapping) and str(issue.get("issue_id") or "")
    }
    acceptance_results: List[Dict[str, Any]] = []
    closed_issue_ids: List[str] = []
    open_issue_ids: List[str] = []
    for issue_id in sorted(requested_issue_ids):
        contract = contracts_by_id.get(issue_id)
        if contract is None:
            passed, evidence = False, "issue contract was not supplied"
        else:
            passed, evidence = _issue_acceptance(current, contract)
        acceptance_results.append(
            {"issue_id": issue_id, "passed": passed, "evidence": evidence}
        )
        (closed_issue_ids if passed else open_issue_ids).append(issue_id)
    applied_ids.append(delta_id)
    audit = {
        "delta_id": delta_id,
        "applied": True,
        "idempotent_replay": False,
        "base_graph_hash": actual_hash,
        "result_graph_hash": journey_graph_hash(current),
        "changed_ids": sorted(changed_ids),
        "field_diffs": field_diffs,
        "closed_issue_ids": closed_issue_ids,
        "open_issue_ids": open_issue_ids,
        "acceptance_results": acceptance_results,
        "invalidated_artifacts": list(delta.get("invalidates") or []),
    }
    return current, audit
