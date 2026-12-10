"""Schema, reference, and translation-invariant checks for API3 V2."""

from __future__ import annotations

import re
from typing import Any, Iterable

from .v2_models import (
    PublicationDefect,
    PublicationInvariantSnapshot,
    PublicationSchemaError,
)
from .v2_projection import PUBLICATION_SCHEMA_VERSION


def _items(section: Any, key: str) -> list[dict[str, Any]]:
    if not isinstance(section, dict) or not isinstance(section.get(key), list):
        return []
    return [item for item in section[key] if isinstance(item, dict)]


def _ids(
    items: Iterable[dict[str, Any]],
    *,
    path: str,
    defects: list[PublicationDefect],
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    values: list[str] = []
    by_id: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(items):
        item_id = str(item.get("id") or "").strip()
        if not item_id:
            defects.append(PublicationDefect("MISSING_ID", f"{path}[{index}].id", "id must be a non-empty string"))
            continue
        if item_id in by_id:
            defects.append(PublicationDefect("DUPLICATE_ID", f"{path}[{index}].id", f"duplicate id `{item_id}`"))
            continue
        values.append(item_id)
        by_id[item_id] = item
    return values, by_id


def _require_object(payload: dict[str, Any], key: str, defects: list[PublicationDefect]) -> dict[str, Any]:
    value = payload.get(key)
    if not isinstance(value, dict):
        defects.append(PublicationDefect("INVALID_TYPE", key, "must be an object"))
        return {}
    return value


def _require_string_list(value: Any, path: str, defects: list[PublicationDefect]) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        defects.append(PublicationDefect("INVALID_TYPE", path, "must be list[string]"))
        return []
    return value


def validate_final_sop_v2(payload: Any) -> list[PublicationDefect]:
    defects: list[PublicationDefect] = []
    if not isinstance(payload, dict):
        return [PublicationDefect("INVALID_TYPE", "final_sop", "must be an object")]
    if payload.get("schemaVersion") != PUBLICATION_SCHEMA_VERSION:
        defects.append(PublicationDefect("INVALID_SCHEMA_VERSION", "schemaVersion", f"must equal `{PUBLICATION_SCHEMA_VERSION}`"))

    agent = _require_object(payload, "agent", defects)
    if not isinstance(agent.get("id"), str) or not agent.get("id", "").strip():
        defects.append(PublicationDefect("MISSING_ID", "agent.id", "must be a non-empty string"))

    variables_section = _require_object(payload, "variables", defects)
    variable_items = _items(variables_section, "variables")
    if "variables" not in variables_section or not isinstance(variables_section.get("variables"), list):
        defects.append(PublicationDefect("INVALID_TYPE", "variables.variables", "must be an array"))
    _ids(variable_items, path="variables.variables", defects=defects)
    for index, variable in enumerate(variable_items):
        if "default_value" in variable:
            default_value = variable.get("default_value")
            if isinstance(default_value, list):
                # Legacy V2 used this field for allowed values.
                _require_string_list(default_value, f"variables.variables[{index}].default_value", defects)
            elif default_value is not None and not isinstance(default_value, (str, bool, int, float)):
                defects.append(PublicationDefect("INVALID_TYPE", f"variables.variables[{index}].default_value", "must be a scalar value"))

    canned_section = _require_object(payload, "canned_responses", defects)
    canned_items = _items(canned_section, "agent_canned_responses")
    if "agent_canned_responses" not in canned_section or not isinstance(canned_section.get("agent_canned_responses"), list):
        defects.append(PublicationDefect("INVALID_TYPE", "canned_responses.agent_canned_responses", "must be an array"))
    canned_ids, canned_by_id = _ids(canned_items, path="canned_responses.agent_canned_responses", defects=defects)

    guidelines_section = _require_object(payload, "guidelines", defects)
    guideline_items: list[dict[str, Any]] = []
    for list_key in ("agent_guidelines", "sop_scoped_guidelines"):
        if list_key not in guidelines_section or not isinstance(guidelines_section.get(list_key), list):
            defects.append(PublicationDefect("INVALID_TYPE", f"guidelines.{list_key}", "must be an array"))
        guideline_items.extend(_items(guidelines_section, list_key))
    guideline_ids, guideline_by_id = _ids(guideline_items, path="guidelines", defects=defects)

    journey = _require_object(payload, "journeys", defects)
    if not isinstance(journey.get("id"), str) or not journey.get("id", "").strip():
        defects.append(PublicationDefect("MISSING_ID", "journeys.id", "must be a non-empty string"))
    triggers = journey.get("triggers")
    _require_string_list(triggers, "journeys.triggers", defects)
    states_raw = journey.get("states")
    if not isinstance(states_raw, list):
        defects.append(PublicationDefect("INVALID_TYPE", "journeys.states", "must be an array"))
        states: list[dict[str, Any]] = []
    else:
        states = [state for state in states_raw if isinstance(state, dict)]
        if len(states) != len(states_raw):
            defects.append(PublicationDefect("INVALID_TYPE", "journeys.states", "every state must be an object"))
    state_ids, _state_by_id = _ids(states, path="journeys.states", defects=defects)

    state_id_set = set(state_ids)
    canned_id_set = set(canned_ids)
    guideline_id_set = set(guideline_ids)
    for state_index, state in enumerate(states):
        transitions = state.get("transitions", [])
        if not isinstance(transitions, list):
            defects.append(PublicationDefect("INVALID_TYPE", f"journeys.states[{state_index}].transitions", "must be an array"))
            continue
        for transition_index, transition in enumerate(transitions):
            path = f"journeys.states[{state_index}].transitions[{transition_index}]"
            if not isinstance(transition, dict):
                defects.append(PublicationDefect("INVALID_TYPE", path, "must be an object"))
                continue
            target = str(transition.get("to") or "").strip()
            if not target or target not in state_id_set:
                defects.append(PublicationDefect("DANGLING_STATE_REFERENCE", f"{path}.to", f"unknown state id `{target}`"))

    for index, guideline in enumerate(guideline_items):
        gid = str(guideline.get("id") or "").strip()
        if "canned_responses" in guideline:
            refs = _require_string_list(guideline.get("canned_responses"), f"guidelines[{index}].canned_responses", defects)
            for ref in refs:
                if ref not in canned_id_set:
                    defects.append(PublicationDefect("DANGLING_CANNED_REFERENCE", f"guidelines[{index}].canned_responses", f"guideline `{gid}` references unknown canned response `{ref}`"))
        if "node_ids" in guideline:
            refs = _require_string_list(guideline.get("node_ids"), f"guidelines[{index}].node_ids", defects)
            for ref in refs:
                if ref not in state_id_set:
                    defects.append(PublicationDefect("DANGLING_STATE_REFERENCE", f"guidelines[{index}].node_ids", f"guideline `{gid}` references unknown state `{ref}`"))

    for index, canned in enumerate(canned_items):
        cid = str(canned.get("id") or "").strip()
        refs = _require_string_list(canned.get("bind_guideline_ids", []), f"canned_responses.agent_canned_responses[{index}].bind_guideline_ids", defects)
        for ref in refs:
            if ref not in guideline_id_set:
                defects.append(PublicationDefect("DANGLING_GUIDELINE_REFERENCE", f"canned_responses.agent_canned_responses[{index}].bind_guideline_ids", f"canned response `{cid}` references unknown guideline `{ref}`"))

    for gid, guideline in guideline_by_id.items():
        for cid in guideline.get("canned_responses") or []:
            canned = canned_by_id.get(str(cid))
            if canned is not None and gid not in (canned.get("bind_guideline_ids") or []):
                defects.append(PublicationDefect("ASYMMETRIC_CANNED_BINDING", f"guideline[{gid}].canned_responses", f"canned response `{cid}` does not bind back to guideline `{gid}`"))
    for cid, canned in canned_by_id.items():
        for gid in canned.get("bind_guideline_ids") or []:
            guideline = guideline_by_id.get(str(gid))
            if guideline is not None and cid not in (guideline.get("canned_responses") or []):
                defects.append(PublicationDefect("ASYMMETRIC_CANNED_BINDING", f"canned_response[{cid}].bind_guideline_ids", f"guideline `{gid}` does not bind back to canned response `{cid}`"))

    return defects


def ensure_valid_final_sop_v2(payload: Any) -> dict[str, Any]:
    defects = validate_final_sop_v2(payload)
    if defects:
        raise PublicationSchemaError(defects)
    return payload


def _structure(value: Any) -> Any:
    if isinstance(value, dict):
        return tuple((key, _structure(item)) for key, item in sorted(value.items()))
    if isinstance(value, list):
        return ("list", len(value), tuple(_structure(item) for item in value))
    if value is None:
        return "null"
    if isinstance(value, (bool, int, float)):
        return (type(value).__name__, value)
    return type(value).__name__


_RUNTIME_PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z][A-Za-z0-9_]*)\s*\}\}")


def _runtime_placeholders(value: Any, path: str = "final_sop") -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if isinstance(value, dict):
        for key, item in value.items():
            found.extend(_runtime_placeholders(item, f"{path}.{key}"))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(_runtime_placeholders(item, f"{path}[{index}]"))
    elif isinstance(value, str):
        found.extend((path, match.group(1)) for match in _RUNTIME_PLACEHOLDER_RE.finditer(value))
    return found


def snapshot_v2_invariants(payload: dict[str, Any]) -> PublicationInvariantSnapshot:
    agent = payload.get("agent") if isinstance(payload.get("agent"), dict) else {}
    variable_items = _items(payload.get("variables"), "variables")
    canned_items = _items(payload.get("canned_responses"), "agent_canned_responses")
    guidelines_section = payload.get("guidelines")
    guideline_items = _items(guidelines_section, "agent_guidelines") + _items(guidelines_section, "sop_scoped_guidelines")
    journey = payload.get("journeys") if isinstance(payload.get("journeys"), dict) else {}
    states = [item for item in journey.get("states") or [] if isinstance(item, dict)]

    transitions: list[tuple[str, str]] = []
    for state in states:
        source = str(state.get("id") or "")
        for transition in state.get("transitions") or []:
            if isinstance(transition, dict):
                transitions.append((source, str(transition.get("to") or "")))

    return PublicationInvariantSnapshot(
        structure=_structure(payload),
        agent_id=str(agent.get("id") or ""),
        variable_ids=tuple(str(item.get("id") or "") for item in variable_items),
        variable_scopes=tuple(
            (str(item.get("id") or ""), str(item.get("scope") or ""))
            for item in variable_items
        ),
        canned_response_ids=tuple(str(item.get("id") or "") for item in canned_items),
        guideline_ids=tuple(str(item.get("id") or "") for item in guideline_items),
        guideline_modes=tuple(
            (
                str(item.get("id") or ""),
                str(item.get("scope") or ""),
                str(item.get("composition_mode") or ""),
            )
            for item in guideline_items
        ),
        journey_type=str(journey.get("sop_type") or ""),
        state_ids=tuple(str(item.get("id") or "") for item in states),
        state_types=tuple(
            (str(item.get("id") or ""), str(item.get("type") or ""))
            for item in states
        ),
        terminal_states=tuple(
            (str(item.get("id") or ""), bool(item.get("is_end_state")))
            for item in states
        ),
        transitions=tuple(transitions),
        guideline_canned_references=tuple(
            (str(item.get("id") or ""), str(ref))
            for item in guideline_items
            for ref in item.get("canned_responses") or []
        ),
        guideline_node_references=tuple(
            (str(item.get("id") or ""), str(ref))
            for item in guideline_items
            for ref in item.get("node_ids") or []
        ),
        canned_guideline_references=tuple(
            (str(item.get("id") or ""), str(ref))
            for item in canned_items
            for ref in item.get("bind_guideline_ids") or []
        ),
        runtime_placeholders=tuple(_runtime_placeholders(payload)),
    )


def validate_translation_invariants(
    before: PublicationInvariantSnapshot,
    after: PublicationInvariantSnapshot,
) -> list[str]:
    issues: list[str] = []
    for field in (
        "structure",
        "agent_id",
        "variable_ids",
        "variable_scopes",
        "canned_response_ids",
        "guideline_ids",
        "guideline_modes",
        "journey_type",
        "state_ids",
        "state_types",
        "terminal_states",
        "transitions",
        "guideline_canned_references",
        "guideline_node_references",
        "canned_guideline_references",
        "runtime_placeholders",
    ):
        if getattr(before, field) != getattr(after, field):
            issues.append(f"publication translation changed `{field}`")
    return issues
