"""Deterministic projection from the API3 canonical payload to schema V2."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from .v2_models import PublicationSchemaConflictError


PUBLICATION_SCHEMA_VERSION = "2.0"

_AGENT_FIELDS = {
    "agent_id": "id",
    "agent_name": "name",
    "agent_description": "description",
}
_VARIABLE_FIELDS = {"values": "default_value"}
_CANNED_RESPONSE_FIELDS = {
    "canned_response_id": "id",
    "content": "template",
}
_GUIDELINE_FIELDS = {
    "guideline_id": "id",
    "bind_canned_response_ids": "canned_responses",
    "target_state_ids": "node_ids",
}
_JOURNEY_FIELDS = {
    "sop_id": "id",
    "sop_title": "title",
    "sop_description": "description",
    "trigger_conditions": "triggers",
    "sop_states": "states",
}
_STATE_FIELDS = {
    "state_id": "id",
    "state_name": "title",
    "state_type": "type",
    "instruction": "chat_state",
}
_TRANSITION_FIELDS = {"target_state_id": "to"}


def _project_object(
    value: Any,
    mapping: Mapping[str, str],
    *,
    path: str,
) -> Any:
    if not isinstance(value, dict):
        return deepcopy(value)

    for old_key, new_key in mapping.items():
        if old_key != new_key and old_key in value and new_key in value:
            raise PublicationSchemaConflictError(
                f"{path}: both `{old_key}` and `{new_key}` are present"
            )

    projected: dict[str, Any] = {}
    for key, item in value.items():
        target_key = mapping.get(key, key)
        if target_key in projected:
            raise PublicationSchemaConflictError(
                f"{path}: multiple fields project to `{target_key}`"
            )
        projected[target_key] = deepcopy(item)
    return projected


def flatten_triggers(value: Any) -> list[str]:
    """Flatten trigger plus examples with stable first-occurrence deduplication."""

    if not isinstance(value, list):
        return []
    flattened: list[str] = []
    seen: set[str] = set()

    def append(raw: Any) -> None:
        text = str(raw or "").strip()
        if text and text not in seen:
            seen.add(text)
            flattened.append(text)

    for item in value:
        if isinstance(item, dict):
            append(item.get("trigger"))
            examples = item.get("trigger_examples")
            if isinstance(examples, list):
                for example in examples:
                    append(example)
        else:
            append(item)
    return flattened


def project_agent(value: Any, *, path: str = "agent") -> Any:
    return _project_object(value, _AGENT_FIELDS, path=path)


def project_variable(value: Any, *, path: str) -> Any:
    if isinstance(value, dict) and "default_value" in value and "values" in value:
        value = deepcopy(value)
        if "allowed_values" not in value:
            value["allowed_values"] = value["values"]
        value.pop("values")
    return _project_object(value, _VARIABLE_FIELDS, path=path)


def project_canned_response(value: Any, *, path: str) -> Any:
    return _project_object(value, _CANNED_RESPONSE_FIELDS, path=path)


def project_guideline(value: Any, *, path: str) -> Any:
    return _project_object(value, _GUIDELINE_FIELDS, path=path)


def project_transition(value: Any, *, path: str) -> Any:
    return _project_object(value, _TRANSITION_FIELDS, path=path)


def project_state(value: Any, *, path: str) -> Any:
    projected = _project_object(value, _STATE_FIELDS, path=path)
    if not isinstance(projected, dict):
        return projected
    transitions = projected.get("transitions")
    if isinstance(transitions, list):
        projected["transitions"] = [
            project_transition(item, path=f"{path}.transitions[{index}]")
            for index, item in enumerate(transitions)
        ]
    return projected


def project_journey(value: Any, *, path: str = "journeys") -> Any:
    projected = _project_object(value, _JOURNEY_FIELDS, path=path)
    if not isinstance(projected, dict):
        return projected
    projected.setdefault("priority", 1)
    if isinstance(value, dict) and "trigger_conditions" in value:
        projected["triggers"] = flatten_triggers(value.get("trigger_conditions"))
    elif "triggers" not in projected:
        projected["triggers"] = []
    states = projected.get("states")
    if isinstance(states, list):
        projected["states"] = [
            project_state(item, path=f"{path}.states[{index}]")
            for index, item in enumerate(states)
        ]
    return projected


def _project_wrapped_list(
    section: Any,
    list_key: str,
    projector: Any,
    *,
    path: str,
) -> Any:
    projected = deepcopy(section)
    if not isinstance(projected, dict):
        return projected
    items = projected.get(list_key)
    if isinstance(items, list):
        projected[list_key] = [
            projector(item, path=f"{path}.{list_key}[{index}]")
            for index, item in enumerate(items)
        ]
    return projected


def project_final_sop_v2(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise TypeError("API3 publication payload must be an object")
    if "schemaVersion" in payload and payload.get("schemaVersion") != PUBLICATION_SCHEMA_VERSION:
        raise PublicationSchemaConflictError(
            "final_sop: existing `schemaVersion` is not compatible with V2"
        )

    projected = deepcopy(payload)
    projected["schemaVersion"] = PUBLICATION_SCHEMA_VERSION

    if "agent" in projected:
        projected["agent"] = project_agent(projected.get("agent"))

    if "variables" in projected:
        projected["variables"] = _project_wrapped_list(
            projected.get("variables"),
            "variables",
            project_variable,
            path="variables",
        )

    if "canned_responses" in projected:
        projected["canned_responses"] = _project_wrapped_list(
            projected.get("canned_responses"),
            "agent_canned_responses",
            project_canned_response,
            path="canned_responses",
        )

    guidelines = projected.get("guidelines")
    if isinstance(guidelines, dict):
        guidelines = deepcopy(guidelines)
        for list_key in ("agent_guidelines", "sop_scoped_guidelines"):
            items = guidelines.get(list_key)
            if isinstance(items, list):
                guidelines[list_key] = [
                    project_guideline(
                        item,
                        path=f"guidelines.{list_key}[{index}]",
                    )
                    for index, item in enumerate(items)
                ]
        used_ids = {
            str(item.get("id") or "").strip()
            for list_key in ("agent_guidelines", "sop_scoped_guidelines")
            for item in (guidelines.get(list_key) if isinstance(guidelines.get(list_key), list) else [])
            if isinstance(item, dict) and str(item.get("id") or "").strip()
        }
        next_id = 1
        for list_key in ("agent_guidelines", "sop_scoped_guidelines"):
            for item in (guidelines.get(list_key) if isinstance(guidelines.get(list_key), list) else []):
                if not isinstance(item, dict) or str(item.get("id") or "").strip():
                    continue
                while f"gl_{next_id:03d}" in used_ids:
                    next_id += 1
                item["id"] = f"gl_{next_id:03d}"
                used_ids.add(item["id"])
                next_id += 1
        projected["guidelines"] = guidelines

    journeys = projected.get("journeys")
    if isinstance(journeys, list):
        projected["journeys"] = [
            project_journey(item, path=f"journeys[{index}]")
            for index, item in enumerate(journeys)
        ]
    elif "journeys" in projected:
        projected["journeys"] = project_journey(journeys)

    return projected
