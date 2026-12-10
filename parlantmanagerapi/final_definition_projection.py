"""将 API3 生成产物确定性投影为最终五区块 Definition。"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

from .chat_state_response import strip_chat_state_labels_for_response
from .state_description_response import rewrite_state_descriptions_for_response


FINAL_DEFINITION_KEYS = frozenset(
    {"agent", "variables", "canned_responses", "guidelines", "journeys"}
)
_COMPOSITION_MODES = {"fluid", "composited", "strict"}
_STATE_TYPES = {"chat", "tool", "terminal", "fork"}
_QUALITY_KEYS = {
    "exit_condition",
    "is_end_state",
    "node_key_info",
    "source_structure",
}
_SOURCE_STRUCTURE_KEYS = {"section_path", "level", "hierarchy_kind"}


class FinalDefinitionProjectionError(ValueError):
    """生成产物无法无损、安全地转换为最终 Definition。"""


def project_generated_elements_to_definition(
    payload: dict[str, Any],
    *,
    agent_id: str,
    display_name: str,
    default_language: str,
) -> dict[str, Any]:
    """把 Step9 后的旧/V2 混合产物转换并校验为严格五区块 JSON。"""

    if not isinstance(payload, dict):
        raise FinalDefinitionProjectionError("final_sop 必须是对象")
    agent_id = _required_string(agent_id, "taskId")
    display_name = _required_string(display_name, "agentName")
    default_language = _required_string(default_language, "supportedLanguages")
    journeys = _project_journeys(payload.get("journeys"), default_language=default_language)
    journey_ids = [item["id"] for item in journeys]
    scoped_journey_id = journey_ids[0] if journey_ids else ""
    variables = _project_variables(payload.get("variables"), schema_version=payload.get("schemaVersion"))
    canned, canned_backlinks = _project_canned(payload.get("canned_responses"))
    guidelines = _project_guidelines(
        payload.get("guidelines"), scoped_journey_id=scoped_journey_id
    )
    _compact_canned_response_ids(
        canned,
        canned_backlinks=canned_backlinks,
        guidelines=guidelines,
        journeys=journeys,
    )
    _compact_guideline_ids(
        guidelines,
        canned_backlinks=canned_backlinks,
        journeys=journeys,
    )
    _compact_journey_ids(journeys, guidelines=guidelines)
    definition = {
        "agent": _project_agent(
            payload.get("agent"),
            agent_id=agent_id,
            display_name=display_name,
            default_language=default_language,
        ),
        "variables": {"variables": variables},
        "canned_responses": {"responses": canned},
        "guidelines": {"guidelines": guidelines},
        "journeys": {"journeys": journeys},
    }
    _validate_projection(definition, canned_backlinks=canned_backlinks)
    return definition


def merge_same_target_transitions_for_response(definition: dict[str, Any]) -> dict[str, Any]:
    """仅在返回 JSON 时合并行为一致的同目标边，不修改已完成审计的 Definition。"""

    result = deepcopy(definition)
    for journey in result["journeys"]["journeys"]:
        for state in journey["states"]:
            transitions = state["transitions"]
            by_target: dict[str, list[tuple[int, dict[str, Any]]]] = {}
            for index, transition in enumerate(transitions):
                if transition["to"]:
                    by_target.setdefault(transition["to"], []).append((index, transition))

            removed: set[int] = set()
            for members in by_target.values():
                if len(members) < 2:
                    continue
                conditions = [edge["condition"].strip() for _, edge in members]
                first_edge = members[0][1]
                behavior = {
                    key: value
                    for key, value in first_edge.items()
                    if key not in {"transition_id", "condition"}
                }
                if (
                    not all(conditions)
                    or len(set(conditions)) != len(conditions)
                    or any(
                        {
                            key: value
                            for key, value in edge.items()
                            if key not in {"transition_id", "condition"}
                        } != behavior
                        for _, edge in members[1:]
                    )
                ):
                    continue
                first_edge["condition"] = " OR ".join(f"({condition})" for condition in conditions)
                removed.update(index for index, _ in members[1:])

            state["transitions"] = [
                edge for index, edge in enumerate(transitions) if index not in removed
            ]
            used_ids: set[str] = set()
            for index, edge in enumerate(state["transitions"], start=1):
                base_id = edge["transition_id"] or edge["to"] or edge["journey"] or f"{state['id']}:transition:{index}"
                edge_id = base_id
                suffix = 2
                while edge_id in used_ids:
                    edge_id = f"{base_id}:{suffix}"
                    suffix += 1
                edge["transition_id"] = edge_id
                used_ids.add(edge_id)
    return result


def finalize_definition_for_response(definition: dict[str, Any]) -> dict[str, Any]:
    """在审计完成后整理返回副本，按 Canned 绑定确定 Guideline 的组合模式。"""

    result = merge_same_target_transitions_for_response(definition)
    for guideline in result["guidelines"]["guidelines"]:
        guideline["composition_mode"] = (
            "strict" if guideline["canned_responses"] else "fluid"
        )
    result = rewrite_state_descriptions_for_response(result, route_source=definition)
    return strip_chat_state_labels_for_response(result)


def _project_agent(
    value: Any, *, agent_id: str, display_name: str, default_language: str
) -> dict[str, Any]:
    source = _object(value, "agent")
    _reject_unavailable_refs(source.get("tags"), "agent.tags", "Tag")
    return {
        "id": agent_id,
        "name": display_name,
        "description": str(source.get("description") or source.get("agent_description") or ""),
        "default_language": default_language,
        "composition_mode": _composition_mode(source.get("composition_mode"), "agent.composition_mode"),
        "tags": [],
        "version": str(source.get("version") or "1.0.0"),
        "boundary": deepcopy(source.get("boundary")) if isinstance(source.get("boundary"), dict) else {},
        "preamble": _string_list(source.get("preamble"), "agent.preamble"),
        "utterances": deepcopy(source.get("utterances")) if isinstance(source.get("utterances"), dict) else {},
        "metadata": deepcopy(source.get("metadata")) if isinstance(source.get("metadata"), dict) else {},
    }


def _project_variables(value: Any, *, schema_version: Any) -> list[dict[str, Any]]:
    items = _wrapped_items(value, ("variables",), "variables")
    projected: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        path = f"variables.variables[{index}]"
        variable_id = _required_string(item.get("id") or item.get("variable_id"), f"{path}.id")
        allowed_values = item.get("allowed_values")
        if allowed_values is None:
            allowed_values = item.get("values")
        default_value = item.get("default_value")
        if str(schema_version or "") == "2.0" and isinstance(default_value, list):
            if allowed_values is None:
                allowed_values = default_value
            default_value = None
        if allowed_values is None:
            allowed_values = []
        if not isinstance(allowed_values, list):
            raise FinalDefinitionProjectionError(f"{path}.allowed_values 必须是数组")
        tool = str(item.get("tool") or item.get("tool_id") or "").strip()
        if tool:
            raise FinalDefinitionProjectionError(f"{path}.tool 引用了未返回的 Tool `{tool}`")
        _reject_unavailable_refs(item.get("tags"), f"{path}.tags", "Tag")
        projected.append(
            {
                "id": variable_id,
                "name": _required_string(item.get("name") or variable_id, f"{path}.name"),
                "description": str(item.get("description") or ""),
                "tool": "",
                "freshness_rules": item.get("freshness_rules"),
                "tags": [],
                "bound_to": str(item.get("bound_to") or ""),
                "type": str(item.get("type") or item.get("data_type") or "string"),
                "allowed_values": deepcopy(allowed_values),
                "default_value": deepcopy(default_value),
                "metadata": deepcopy(item.get("metadata")) if isinstance(item.get("metadata"), dict) else {},
            }
        )
    return projected


def _project_canned(value: Any) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    items = _wrapped_items(value, ("responses", "agent_canned_responses"), "canned_responses")
    projected: list[dict[str, Any]] = []
    backlinks: dict[str, list[str]] = {}
    for index, item in enumerate(items):
        path = f"canned_responses.responses[{index}]"
        item_id = _required_string(
            item.get("id") or item.get("canned_response_id"), f"{path}.id"
        )
        template = _required_string(item.get("template") or item.get("content"), f"{path}.template")
        if "bind_guideline_ids" in item:
            backlinks[item_id] = _string_list(
                item.get("bind_guideline_ids"), f"{path}.bind_guideline_ids"
            )
        _reject_unavailable_refs(item.get("tags"), f"{path}.tags", "Tag")
        projected.append(
            {
                "id": item_id,
                "title": _required_string(item.get("title") or item.get("name") or item_id, f"{path}.title"),
                "description": str(item.get("description") or ""),
                "template": template,
                "bound_to": str(item.get("bound_to") or ""),
                "usage_context": str(item.get("usage_context") or ""),
                "signals": _string_list(item.get("signals"), f"{path}.signals"),
                "field_dependencies": _string_list(
                    item.get("field_dependencies"), f"{path}.field_dependencies"
                ),
                "tags": [],
                "metadata": deepcopy(item.get("metadata")) if isinstance(item.get("metadata"), dict) else {},
            }
        )
    return projected, backlinks


def _project_guidelines(value: Any, *, scoped_journey_id: str) -> list[dict[str, Any]]:
    section = _object(value, "guidelines")
    if isinstance(section.get("guidelines"), list):
        legacy_keys = {
            key
            for key in ("agent_guidelines", "sop_scoped_guidelines")
            if key in section
        }
        if legacy_keys:
            raise FinalDefinitionProjectionError(
                f"guidelines 同时包含新旧包装字段：{sorted(legacy_keys | {'guidelines'})}"
            )
        groups = [("guidelines", section["guidelines"], None)]
    else:
        groups = [
            ("agent_guidelines", section.get("agent_guidelines", []), "global"),
            ("sop_scoped_guidelines", section.get("sop_scoped_guidelines", []), "journey"),
        ]
    projected: list[dict[str, Any]] = []
    for key, raw_items, forced_scope in groups:
        if not isinstance(raw_items, list):
            raise FinalDefinitionProjectionError(f"guidelines.{key} 必须是数组")
        for index, item in enumerate(raw_items):
            if not isinstance(item, dict):
                raise FinalDefinitionProjectionError(f"guidelines.{key}[{index}] 必须是对象")
            path = f"guidelines.{key}[{index}]"
            tools = _string_list(
                item.get("tools") or item.get("bind_tool_ids") or item.get("tool_ids"),
                f"{path}.tools",
            )
            retrievers = _string_list(
                item.get("retrievers") or item.get("bind_retriever_ids") or item.get("retriever_ids"),
                f"{path}.retrievers",
            )
            if tools or retrievers:
                raise FinalDefinitionProjectionError(
                    f"{path} 引用了未返回的 Tool/Retriever"
                )
            _reject_unavailable_refs(item.get("tags"), f"{path}.tags", "Tag")
            _reject_unavailable_refs(
                item.get("trigger_observations"),
                f"{path}.trigger_observations",
                "Observation",
            )
            scope = forced_scope or str(item.get("scope") or "global").strip().lower()
            category = str(item.get("category") or scope or "global")
            journey_ids = _string_list(item.get("journey_ids"), f"{path}.journey_ids")
            if scope == "journey" and not journey_ids and scoped_journey_id:
                journey_ids = [scoped_journey_id]
            projected.append(
                {
                    "id": _required_string(item.get("id") or item.get("guideline_id"), f"{path}.id"),
                    "title": str(item.get("title") or ""),
                    "condition": str(item.get("condition") or ""),
                    "action": str(item.get("action") or ""),
                    "description": str(item.get("description") or ""),
                    "composition_mode": _composition_mode(item.get("composition_mode"), f"{path}.composition_mode"),
                    "criticality": str(item.get("criticality") or "medium").lower(),
                    "priority": _integer(item.get("priority", 0), f"{path}.priority"),
                    "track": item.get("track") is not False,
                    "enabled": item.get("enabled") is not False,
                    "category": category,
                    "scope": scope,
                    "labels": _string_list(item.get("labels"), f"{path}.labels"),
                    "tags": [],
                    "dependencies": _string_list(item.get("dependencies"), f"{path}.dependencies"),
                    "tools": [],
                    "canned_responses": _string_list(
                        item.get("canned_responses") or item.get("bind_canned_response_ids"),
                        f"{path}.canned_responses",
                    ),
                    "retrievers": [],
                    "journey_ids": journey_ids,
                    "node_ids": _string_list(
                        item.get("node_ids") or item.get("target_state_ids") or item.get("target_node_ids"),
                        f"{path}.node_ids",
                    ),
                    "trigger_observations": [],
                    "variable_conditions": deepcopy(item.get("variable_conditions") or []),
                    "variable_updates_on_match": deepcopy(item.get("variable_updates_on_match") or []),
                    "metadata": deepcopy(item.get("metadata")) if isinstance(item.get("metadata"), dict) else {},
                }
            )
    return projected


def _compact_guideline_ids(
    guidelines: list[dict[str, Any]],
    *,
    canned_backlinks: dict[str, list[str]],
    journeys: list[dict[str, Any]],
) -> None:
    """压缩接口返回的 Guideline ID，并同步更新最终 Definition 内的引用。"""

    original_ids: list[str] = []
    seen: set[str] = set()
    for index, guideline in enumerate(guidelines):
        original_id = _required_string(
            guideline.get("id"), f"guidelines.guidelines[{index}].id"
        )
        if original_id in seen:
            raise FinalDefinitionProjectionError(
                f"guidelines.guidelines 存在重复 id `{original_id}`"
            )
        seen.add(original_id)
        original_ids.append(original_id)

    id_map = {
        original_id: f"gl_{index:03d}"
        for index, original_id in enumerate(original_ids, start=1)
    }
    for guideline, original_id in zip(guidelines, original_ids):
        guideline["id"] = id_map[original_id]
        guideline["dependencies"] = [
            id_map.get(dependency, dependency)
            for dependency in guideline["dependencies"]
        ]
    for journey in journeys:
        journey["dependencies"] = [
            id_map.get(dependency, dependency)
            for dependency in journey["dependencies"]
        ]
    for canned_id, backlinks in canned_backlinks.items():
        canned_backlinks[canned_id] = [
            id_map.get(guideline_id, guideline_id)
            for guideline_id in backlinks
        ]


def _compact_canned_response_ids(
    canned: list[dict[str, Any]],
    *,
    canned_backlinks: dict[str, list[str]],
    guidelines: list[dict[str, Any]],
    journeys: list[dict[str, Any]],
) -> None:
    """压缩接口返回的 Canned Response ID，并同步所有五区块内引用。"""

    original_ids = _collect_unique_ids(canned, "id", "canned_responses.responses")
    id_map = {
        original_id: f"cr_{index:03d}"
        for index, original_id in enumerate(original_ids, start=1)
    }
    for response, original_id in zip(canned, original_ids):
        response["id"] = id_map[original_id]
        response["title"] = id_map[original_id]
    for guideline in guidelines:
        guideline["canned_responses"] = [
            id_map.get(canned_id, canned_id)
            for canned_id in guideline["canned_responses"]
        ]
    for journey in journeys:
        for state in journey["states"]:
            state["canned_responses"] = [
                id_map.get(canned_id, canned_id)
                for canned_id in state["canned_responses"]
            ]
            for transition in state["transitions"]:
                transition["canned_responses"] = [
                    id_map.get(canned_id, canned_id)
                    for canned_id in transition["canned_responses"]
                ]
    mapped_backlinks = {
        id_map.get(original_id, original_id): backlinks
        for original_id, backlinks in canned_backlinks.items()
    }
    canned_backlinks.clear()
    canned_backlinks.update(mapped_backlinks)


def _compact_journey_ids(
    journeys: list[dict[str, Any]],
    *,
    guidelines: list[dict[str, Any]],
) -> None:
    """压缩接口返回的 Journey ID，并同步 Journey/Guideline 引用。"""

    original_ids = _collect_unique_ids(journeys, "id", "journeys.journeys")
    id_map = {
        original_id: f"j_{index:03d}"
        for index, original_id in enumerate(original_ids, start=1)
    }
    for journey, original_id in zip(journeys, original_ids):
        journey["id"] = id_map[original_id]
        journey["dependencies"] = [
            id_map.get(dependency, dependency)
            for dependency in journey["dependencies"]
        ]
        for state in journey["states"]:
            for transition in state["transitions"]:
                if transition["journey"]:
                    transition["journey"] = id_map.get(
                        transition["journey"],
                        transition["journey"],
                    )
    for guideline in guidelines:
        guideline["dependencies"] = [
            id_map.get(dependency, dependency)
            for dependency in guideline["dependencies"]
        ]
        guideline["journey_ids"] = [
            id_map.get(journey_id, journey_id)
            for journey_id in guideline["journey_ids"]
        ]


def _collect_unique_ids(
    items: list[dict[str, Any]],
    key: str,
    path: str,
) -> list[str]:
    original_ids: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        original_id = _required_string(item.get(key), f"{path}[{index}].{key}")
        if original_id in seen:
            raise FinalDefinitionProjectionError(
                f"{path} 存在重复 {key} `{original_id}`"
            )
        seen.add(original_id)
        original_ids.append(original_id)
    return original_ids


def _project_journeys(value: Any, *, default_language: str) -> list[dict[str, Any]]:
    if isinstance(value, dict) and isinstance(value.get("journeys"), list):
        legacy_keys = {key for key in ("states", "sop_states") if key in value}
        if legacy_keys:
            raise FinalDefinitionProjectionError(
                f"journeys 同时包含新旧包装字段：{sorted(legacy_keys | {'journeys'})}"
            )
        items = value["journeys"]
    elif isinstance(value, list):
        items = value
    elif isinstance(value, dict):
        items = [value]
    else:
        raise FinalDefinitionProjectionError("journeys 必须是对象、数组或 journeys 包装对象")
    return [
        _project_journey(item, index=index, default_language=default_language)
        for index, item in enumerate(items)
    ]


def _project_journey(item: Any, *, index: int, default_language: str) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise FinalDefinitionProjectionError(f"journeys.journeys[{index}] 必须是对象")
    path = f"journeys.journeys[{index}]"
    journey_id = _required_string(item.get("id") or item.get("sop_id"), f"{path}.id")
    states_raw = item.get("states") if isinstance(item.get("states"), list) else item.get("sop_states")
    if not isinstance(states_raw, list):
        raise FinalDefinitionProjectionError(f"{path}.states 必须是数组")
    states = [
        _project_state(
            state,
            path=f"{path}.states[{position}]",
            default_language=default_language,
        )
        for position, state in enumerate(states_raw)
    ]
    entry_node = str(item.get("entry_node") or item.get("entry_state_id") or "").strip()
    if not entry_node and states:
        entry_node = states[0]["id"]
    sop_type = str(item.get("sop_type") or "main").strip().lower()
    if sop_type == "edge":
        sop_type = "branch"
    if sop_type not in {"main", "branch"}:
        raise FinalDefinitionProjectionError(f"{path}.sop_type 不受支持：{sop_type}")
    status = str(item.get("status") or "alive").strip().lower()
    if status not in {"alive", "draft"}:
        raise FinalDefinitionProjectionError(f"{path}.status 不受支持：{status}")
    retrievers = _string_list(item.get("retrievers") or item.get("bind_retriever_ids"), f"{path}.retrievers")
    if retrievers:
        raise FinalDefinitionProjectionError(f"{path}.retrievers 引用了未返回的 Retriever")
    _reject_unavailable_refs(item.get("tags"), f"{path}.tags", "Tag")
    return {
        "id": journey_id,
        "sop_type": sop_type,
        "status": status,
        "title": _required_string(item.get("title") or item.get("sop_title") or journey_id, f"{path}.title"),
        "description": str(item.get("description") or item.get("sop_description") or ""),
        "triggers": _flatten_triggers(item.get("triggers") or item.get("trigger_conditions")),
        "retrievers": [],
        "composition_mode": _composition_mode(item.get("composition_mode"), f"{path}.composition_mode"),
        "tags": [],
        "labels": _string_list(item.get("labels"), f"{path}.labels"),
        "dependencies": _string_list(item.get("dependencies"), f"{path}.dependencies"),
        "priority": _integer(item.get("priority", 1), f"{path}.priority"),
        "business_goal": str(item.get("business_goal") or ""),
        "bound_to": str(item.get("bound_to") or ""),
        "entry_node": entry_node,
        "states": states,
        "metadata": deepcopy(item.get("metadata")) if isinstance(item.get("metadata"), dict) else {},
    }


def _project_state(item: Any, *, path: str, default_language: str) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise FinalDefinitionProjectionError(f"{path} 必须是对象")
    state_id = _required_string(item.get("id") or item.get("state_id"), f"{path}.id")
    state_type = str(item.get("type") or item.get("state_type") or "chat").strip().lower()
    if state_type not in _STATE_TYPES:
        raise FinalDefinitionProjectionError(f"{path}.type 不受支持：{state_type}")
    if state_type == "fork":
        state_type = "chat"
    tools = _string_list(
        item.get("tool_state") or item.get("bind_tool_ids") or item.get("tool_ids"),
        f"{path}.tool_state",
    )
    retrievers = _string_list(
        item.get("retrievers") or item.get("bind_retriever_ids"), f"{path}.retrievers"
    )
    if tools or retrievers:
        raise FinalDefinitionProjectionError(f"{path} 引用了未返回的 Tool/Retriever")
    instruction = str(item.get("instruction") or "")
    transitions = [
        _project_transition(transition, path=f"{path}.transitions[{index}]")
        for index, transition in enumerate(_list(item.get("transitions"), f"{path}.transitions"))
    ]
    for index, child in enumerate(_list(item.get("child_journeys"), f"{path}.child_journeys")):
        transitions.append(
            _project_child_journey_transition(
                child, path=f"{path}.child_journeys[{index}]"
            )
        )
    is_end_state = (
        not transitions
        or item.get("is_end_state") is True
        or state_type == "terminal"
    )
    if is_end_state and transitions:
        raise FinalDefinitionProjectionError(f"{path} 是终态，不能包含 transitions")
    metadata = deepcopy(item.get("metadata")) if isinstance(item.get("metadata"), dict) else {}
    quality = _quality_metadata(
        item,
        metadata.get("generator_quality"),
        path=path,
        is_end_state=is_end_state,
    )
    if quality:
        metadata["generator_quality"] = quality
    else:
        metadata.pop("generator_quality", None)
    return {
        "id": state_id,
        "title": _project_state_title(
            item,
            state_id=state_id,
            default_language=default_language,
            path=f"{path}.title",
        ),
        "description": str(item.get("description") or ""),
        "type": state_type,
        "chat_state": str(
            item.get("chat_state") or instruction
            if state_type in {"chat", "fork"}
            else item.get("chat_state") or ""
        ),
        "tool_instruction": str(
            item.get("tool_instruction") or instruction
            if state_type == "tool"
            else item.get("tool_instruction") or ""
        ),
        "tool_state": [],
        "canned_responses": _string_list(
            item.get("canned_responses") or item.get("bind_canned_response_ids"),
            f"{path}.canned_responses",
        ),
        "variables": _string_list(item.get("variables"), f"{path}.variables"),
        "retrievers": [],
        "composition_mode": _composition_mode(item.get("composition_mode"), f"{path}.composition_mode"),
        "labels": _string_list(item.get("labels"), f"{path}.labels"),
        "priority": _integer(item.get("priority", 0), f"{path}.priority"),
        "variable_updates_on_enter": deepcopy(item.get("variable_updates_on_enter") or []),
        "variable_updates_on_exit": deepcopy(item.get("variable_updates_on_exit") or []),
        "transitions": transitions,
        "metadata": metadata,
    }


def _project_state_title(
    item: dict[str, Any],
    *,
    state_id: str,
    default_language: str,
    path: str,
) -> str:
    title = str(item.get("title") or "").strip()
    state_name = str(item.get("state_name") or "").strip()
    if (
        str(default_language or "").strip().lower().startswith("zh")
        and _contains_han_text(state_name)
        and _looks_like_english_label(title)
    ):
        return state_name
    return _required_string(title or state_name or state_id, path)


def _contains_han_text(value: Any) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", str(value or "")))


def _looks_like_english_label(value: Any) -> bool:
    text = str(value or "").strip()
    if not text or _contains_han_text(text):
        return False
    return bool(re.search(r"[A-Za-z]{3,}", text))


def _project_transition(item: Any, *, path: str) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise FinalDefinitionProjectionError(f"{path} 必须是对象")
    target = str(item.get("to") or item.get("target_state_id") or "").strip() or None
    journey = str(item.get("journey") or "").strip() or None
    if bool(target) == bool(journey):
        raise FinalDefinitionProjectionError(f"{path} 必须且只能包含 to 或 journey")
    response_mode = str(item.get("response_mode") or "inherit").strip().lower()
    if response_mode not in {"inherit", "strict", "canned", "fluid", "composition"}:
        raise FinalDefinitionProjectionError(f"{path}.response_mode 不受支持：{response_mode}")
    return {
        "transition_id": target,
        "condition": str(item.get("condition") or ""),
        "to": target,
        "journey": journey,
        "resume_state_id": str(item.get("resume_state_id") or "").strip() or None,
        "intent": str(item.get("intent") or ""),
        "canned_responses": _string_list(
            item.get("canned_responses") or item.get("bind_canned_response_ids"),
            f"{path}.canned_responses",
        ),
        "response_mode": response_mode,
        "variable_conditions": deepcopy(item.get("variable_conditions") or []),
        "timeout_branch": bool(item.get("timeout_branch", False)),
        "keywords": _string_list(item.get("keywords"), f"{path}.keywords"),
        "exclude_keywords": _string_list(item.get("exclude_keywords"), f"{path}.exclude_keywords"),
        "patterns": _string_list(item.get("patterns"), f"{path}.patterns"),
        "intent_labels": _string_list(item.get("intent_labels"), f"{path}.intent_labels"),
        "topic_terms": _string_list(item.get("topic_terms"), f"{path}.topic_terms"),
        "metadata": deepcopy(item.get("metadata")) if isinstance(item.get("metadata"), dict) else {},
    }


def _project_child_journey_transition(item: Any, *, path: str) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise FinalDefinitionProjectionError(f"{path} 必须是对象")
    journey = _required_string(
        item.get("journey") or item.get("journey_id") or item.get("journey_name") or item.get("sop_id"),
        f"{path}.journey",
    )
    return _project_transition(
        {
            "transition_id": item.get("child_link_id") or item.get("transition_id"),
            "condition": item.get("trigger") or item.get("condition") or "",
            "journey": journey,
            "resume_state_id": item.get("resume_state_id"),
            "canned_responses": item.get("bind_canned_response_ids") or [],
        },
        path=path,
    )


def _quality_metadata(
    item: dict[str, Any],
    existing: Any,
    *,
    path: str,
    is_end_state: bool,
) -> dict[str, Any]:
    quality: dict[str, Any] = {}
    if existing is not None:
        if not isinstance(existing, dict):
            raise FinalDefinitionProjectionError(f"{path}.metadata.generator_quality 必须是对象")
        unknown = set(existing) - _QUALITY_KEYS
        if unknown:
            raise FinalDefinitionProjectionError(
                f"{path}.metadata.generator_quality 包含未知字段：{sorted(unknown)}"
            )
        quality = deepcopy(existing)
    quality["is_end_state"] = is_end_state
    for key in ("exit_condition", "node_key_info"):
        value = item.get(key, quality.get(key))
        if value is None:
            continue
        if not isinstance(value, str):
            raise FinalDefinitionProjectionError(f"{path}.{key} 必须是字符串")
        quality[key] = value
    structure = quality.get("source_structure")
    if structure is not None:
        if not isinstance(structure, dict):
            raise FinalDefinitionProjectionError(f"{path}.metadata.generator_quality.source_structure 必须是对象")
        unknown = set(structure) - _SOURCE_STRUCTURE_KEYS
        if unknown:
            raise FinalDefinitionProjectionError(
                f"{path}.metadata.generator_quality.source_structure 包含未知字段：{sorted(unknown)}"
            )
        structure = deepcopy(structure)
    else:
        structure = {}
    for key in ("section_path", "hierarchy_kind"):
        value = item.get(key, structure.get(key))
        if value is None:
            continue
        if not isinstance(value, str):
            raise FinalDefinitionProjectionError(f"{path}.{key} 必须是字符串")
        structure[key] = value
    level = item.get("level", structure.get("level"))
    if level is not None:
        if isinstance(level, bool) or not isinstance(level, int):
            raise FinalDefinitionProjectionError(f"{path}.level 必须是整数")
        structure["level"] = level
    if structure:
        quality["source_structure"] = structure
    return quality


def _validate_projection(
    definition: dict[str, Any], *, canned_backlinks: dict[str, list[str]]
) -> None:
    if set(definition) != FINAL_DEFINITION_KEYS:
        raise FinalDefinitionProjectionError("最终 Definition 根键不等于五区块")
    variables = definition["variables"]["variables"]
    canned = definition["canned_responses"]["responses"]
    guidelines = definition["guidelines"]["guidelines"]
    journeys = definition["journeys"]["journeys"]
    variable_names = _unique_values(variables, "name", "variables.variables")
    canned_ids = _unique_values(canned, "id", "canned_responses.responses")
    guideline_ids = _unique_values(guidelines, "id", "guidelines.guidelines")
    journey_ids = _unique_values(journeys, "id", "journeys.journeys")
    state_ids: set[str] = set()
    for journey_index, journey in enumerate(journeys):
        local_ids = {state["id"] for state in journey["states"]}
        if len(local_ids) != len(journey["states"]):
            raise FinalDefinitionProjectionError(
                f"journeys.journeys[{journey_index}].states 存在重复 id"
            )
        overlap = state_ids & local_ids
        if overlap:
            raise FinalDefinitionProjectionError(f"State id 跨 Journey 重复：{sorted(overlap)}")
        state_ids.update(local_ids)
        _require_subset(
            journey["dependencies"],
            guideline_ids | journey_ids,
            f"journeys.journeys[{journey_index}].dependencies",
        )
        if journey["entry_node"] not in local_ids:
            raise FinalDefinitionProjectionError(
                f"journeys.journeys[{journey_index}].entry_node 无法解析"
            )
        for state_index, state in enumerate(journey["states"]):
            _require_subset(
                state["canned_responses"], canned_ids,
                f"journeys.journeys[{journey_index}].states[{state_index}].canned_responses",
            )
            _require_subset(
                state["variables"], variable_names,
                f"journeys.journeys[{journey_index}].states[{state_index}].variables",
            )
            state_path = (
                f"journeys.journeys[{journey_index}].states[{state_index}]"
            )
            _require_variable_names(
                state["variable_updates_on_enter"],
                variable_names,
                f"{state_path}.variable_updates_on_enter",
            )
            _require_variable_names(
                state["variable_updates_on_exit"],
                variable_names,
                f"{state_path}.variable_updates_on_exit",
            )
            for transition_index, transition in enumerate(state["transitions"]):
                transition_path = (
                    f"journeys.journeys[{journey_index}].states[{state_index}]"
                    f".transitions[{transition_index}]"
                )
                if transition["to"] and transition["to"] != "__end__" and transition["to"] not in local_ids:
                    raise FinalDefinitionProjectionError(f"{transition_path}.to 无法解析")
                if transition["journey"] and transition["journey"] not in journey_ids:
                    raise FinalDefinitionProjectionError(f"{transition_path}.journey 无法解析")
                if transition["resume_state_id"] and transition["resume_state_id"] not in local_ids:
                    raise FinalDefinitionProjectionError(f"{transition_path}.resume_state_id 无法解析")
                _require_subset(
                    transition["canned_responses"], canned_ids,
                    f"{transition_path}.canned_responses",
                )
                _require_variable_names(
                    transition["variable_conditions"],
                    variable_names,
                    f"{transition_path}.variable_conditions",
                )
    for index, response in enumerate(canned):
        _require_subset(
            response["field_dependencies"], variable_names,
            f"canned_responses.responses[{index}].field_dependencies",
        )
    guideline_canned: dict[str, list[str]] = {}
    for index, guideline in enumerate(guidelines):
        path = f"guidelines.guidelines[{index}]"
        _require_subset(guideline["canned_responses"], canned_ids, f"{path}.canned_responses")
        _require_subset(guideline["journey_ids"], journey_ids, f"{path}.journey_ids")
        _require_subset(guideline["node_ids"], state_ids, f"{path}.node_ids")
        _require_subset(
            guideline["dependencies"], guideline_ids | journey_ids, f"{path}.dependencies"
        )
        _require_variable_names(
            guideline["variable_conditions"],
            variable_names,
            f"{path}.variable_conditions",
        )
        _require_variable_names(
            guideline["variable_updates_on_match"],
            variable_names,
            f"{path}.variable_updates_on_match",
        )
        guideline_canned[guideline["id"]] = guideline["canned_responses"]
    for canned_id, backlinks in canned_backlinks.items():
        _require_subset(backlinks, guideline_ids, f"canned_response[{canned_id}].bind_guideline_ids")
        expected = sorted(gid for gid, refs in guideline_canned.items() if canned_id in refs)
        if sorted(backlinks) != expected:
            raise FinalDefinitionProjectionError(
                f"Canned Response `{canned_id}` 与 Guideline 双向绑定不一致"
            )


def _object(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise FinalDefinitionProjectionError(f"{path} 必须是对象")
    return value


def _wrapped_items(value: Any, keys: tuple[str, ...], path: str) -> list[dict[str, Any]]:
    section = _object(value, path)
    present_keys = [key for key in keys if key in section]
    if len(present_keys) > 1:
        raise FinalDefinitionProjectionError(
            f"{path} 同时包含多个包装字段：{present_keys}"
        )
    selected: Any = section[present_keys[0]] if present_keys else None
    if not isinstance(selected, list):
        raise FinalDefinitionProjectionError(f"{path}.{keys[0]} 必须是数组")
    if any(not isinstance(item, dict) for item in selected):
        raise FinalDefinitionProjectionError(f"{path}.{keys[0]} 的元素必须是对象")
    return selected


def _list(value: Any, path: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise FinalDefinitionProjectionError(f"{path} 必须是数组")
    return value


def _string_list(value: Any, path: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise FinalDefinitionProjectionError(f"{path} 必须是字符串数组")
    result: list[str] = []
    for item in value:
        text = item.strip()
        if text and text not in result:
            result.append(text)
    return result


def _required_string(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise FinalDefinitionProjectionError(f"{path} 必须是非空字符串")
    return value.strip()


def _integer(value: Any, path: str) -> int:
    if isinstance(value, bool):
        raise FinalDefinitionProjectionError(f"{path} 必须是整数")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise FinalDefinitionProjectionError(f"{path} 必须是整数") from exc


def _composition_mode(value: Any, path: str) -> str:
    mode = str(value or "fluid").strip().lower()
    if mode == "composition":
        mode = "composited"
    if mode not in _COMPOSITION_MODES:
        raise FinalDefinitionProjectionError(f"{path} 不受支持：{mode}")
    return mode


def _flatten_triggers(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise FinalDefinitionProjectionError("journey.triggers 必须是数组")
    flattened: list[str] = []
    for item in value:
        values = [item]
        if isinstance(item, dict):
            values = [item.get("trigger"), *(_list(item.get("trigger_examples"), "trigger_examples"))]
        for raw in values:
            if raw is None:
                continue
            if not isinstance(raw, str):
                raise FinalDefinitionProjectionError("journey.triggers 必须包含字符串")
            text = raw.strip()
            if text and text not in flattened:
                flattened.append(text)
    return flattened


def _unique_values(items: list[dict[str, Any]], key: str, path: str) -> set[str]:
    values = [str(item[key]) for item in items]
    if len(values) != len(set(values)):
        raise FinalDefinitionProjectionError(f"{path} 存在重复 {key}")
    return set(values)


def _require_subset(values: list[str], known: set[str], path: str) -> None:
    missing = sorted(set(values) - known)
    if missing:
        raise FinalDefinitionProjectionError(f"{path} 包含无法解析的引用：{missing}")


def _require_variable_names(items: Any, known: set[str], path: str) -> None:
    if not isinstance(items, list):
        raise FinalDefinitionProjectionError(f"{path} 必须是数组")
    names: list[str] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise FinalDefinitionProjectionError(f"{path}[{index}] 必须是对象")
        names.append(_required_string(item.get("name"), f"{path}[{index}].name"))
    _require_subset(names, known, path)


def _reject_unavailable_refs(value: Any, path: str, resource_name: str) -> None:
    refs = _string_list(value, path)
    if refs:
        raise FinalDefinitionProjectionError(
            f"{path} 引用了五区块未返回的 {resource_name}：{refs}"
        )
