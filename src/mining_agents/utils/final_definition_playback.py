"""Deterministic path playback for API3 five-block definitions."""

from __future__ import annotations

import re
from typing import Any, Dict, Mapping, Sequence

from .scenario_variable_routes import resolve_variable_values, select_variable_transition


def _journeys(definition: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    section = definition.get("journeys")
    if isinstance(section, Mapping):
        raw = section.get("journeys") or []
    else:
        raw = section or []
    return [item for item in raw if isinstance(item, Mapping)]


def _tokens(value: Any) -> set[str]:
    text = str(value or "").strip().lower()
    if not text:
        return set()
    return {token for token in re.split(r"[\s,，。；;、|/]+", text) if token}


def _match_transition(
    transitions: Sequence[Mapping[str, Any]], turn: Mapping[str, Any]
) -> tuple[Mapping[str, Any] | None, str]:
    transition_id = str(turn.get("transition_id") or "").strip()
    target_id = str(turn.get("target_state_id") or "").strip()
    expected_condition = str(turn.get("condition") or "").strip()
    if transition_id:
        matches = [
            edge
            for edge in transitions
            if str(edge.get("transition_id") or "").strip() == transition_id
        ]
        return (matches[0], "matched_transition_id") if len(matches) == 1 else (None, "transition_id_not_unique")
    if target_id:
        target_matches = [
            edge
            for edge in transitions
            if str(edge.get("to") or "").strip() == target_id
        ]
        # A unique target already identifies the edge. Condition wording may
        # legitimately be enriched after planning and is audited separately.
        if len(target_matches) == 1:
            return target_matches[0], "matched_expected_edge"
        if expected_condition:
            condition_matches = [
                edge
                for edge in target_matches
                if str(edge.get("condition") or "").strip() == expected_condition
            ]
            if len(condition_matches) == 1:
                return condition_matches[0], "matched_expected_edge_condition"
            from .sop_requirement_manifest import (
                SOURCE_CONTRACT_MATCH_THRESHOLD,
                _branch_condition_score,
            )

            ranked = sorted(
                (
                    (
                        _branch_condition_score(
                            expected_condition, str(edge.get("condition") or "")
                        ),
                        edge,
                    )
                    for edge in target_matches
                ),
                key=lambda item: item[0],
                reverse=True,
            )
            if (
                ranked
                and ranked[0][0] >= SOURCE_CONTRACT_MATCH_THRESHOLD
                and (len(ranked) == 1 or ranked[0][0] > ranked[1][0] + 0.1)
            ):
                return ranked[0][1], "matched_expected_edge_semantics"
        return None, "expected_edge_not_unique"
    if expected_condition:
        matches = [
            edge
            for edge in transitions
            if str(edge.get("condition") or "").strip() == expected_condition
        ]
        return (
            (matches[0], "matched_expected_condition")
            if len(matches) == 1
            else (None, "expected_condition_not_unique")
        )

    signal_tokens = _tokens(turn.get("signal"))
    if not signal_tokens:
        return None, "missing_observable_signal"
    matches = []
    for edge in transitions:
        positive = {
            str(item).strip().lower()
            for key in ("keywords", "intent_labels", "topic_terms")
            for item in (edge.get(key) or [])
            if str(item).strip()
        }
        excluded = {
            str(item).strip().lower()
            for item in (edge.get("exclude_keywords") or [])
            if str(item).strip()
        }
        patterns = [str(item) for item in (edge.get("patterns") or []) if str(item)]
        signal_text = str(turn.get("signal") or "")
        pattern_match = False
        for pattern in patterns:
            try:
                if re.search(pattern, signal_text):
                    pattern_match = True
                    break
            except re.error:
                continue
        positive_match = bool(positive & signal_tokens) or pattern_match
        if positive_match and not (excluded & signal_tokens):
            matches.append(edge)
    if len(matches) == 1:
        return matches[0], "matched_structured_signal"
    if len(matches) > 1:
        return None, "ambiguous_structured_signal"
    return None, "natural_language_condition_indeterminate"


def playback_scenario(
    definition: Mapping[str, Any], scenario: Mapping[str, Any]
) -> Dict[str, Any]:
    if isinstance(scenario.get("source_semantic_route"), Mapping):
        return _playback_source_semantic_route(definition, scenario)
    journey_id = str(scenario.get("journey_id") or "").strip()
    journeys = _journeys(definition)
    journey = next(
        (item for item in journeys if not journey_id or str(item.get("id") or "") == journey_id),
        None,
    )
    scenario_id = str(scenario.get("scenario_id") or "scenario")
    if journey is None:
        return {
            "scenario_id": scenario_id,
            "status": "failed",
            "actual_path": [],
            "failed_state_id": None,
            "reason": "journey_not_found",
            "evidence": [],
        }
    states = {
        str(item.get("id") or ""): item
        for item in (journey.get("states") or [])
        if isinstance(item, Mapping) and str(item.get("id") or "")
    }
    current = str(scenario.get("start_state_id") or journey.get("entry_node") or "")
    actual_path = [current] if current else []
    evidence = []
    if current not in states:
        return {
            "scenario_id": scenario_id,
            "status": "failed",
            "actual_path": actual_path,
            "failed_state_id": current or None,
            "reason": "start_state_not_found",
            "evidence": evidence,
        }
    for turn_index, turn in enumerate(scenario.get("turns") or [], start=1):
        if not isinstance(turn, Mapping):
            continue
        transitions = [
            item
            for item in (states[current].get("transitions") or [])
            if isinstance(item, Mapping)
        ]
        use_variable_values = (
            "variable_values" in turn
            or "variable_values" in scenario
            or bool(turn.get("use_variable_defaults"))
            or bool(scenario.get("use_variable_defaults"))
        )
        resolved_values: dict[str, str] = {}
        if use_variable_values:
            supplied_values = dict(scenario.get("variable_values") or {})
            supplied_values.update(turn.get("variable_values") or {})
            try:
                resolved_values = resolve_variable_values(definition, supplied_values)
                selected, reason = select_variable_transition(transitions, resolved_values)
            except ValueError as error:
                selected, reason = None, f"invalid_variable_value:{error}"
            expected_target = str(turn.get("target_state_id") or "")
            if selected is not None and expected_target and str(selected.get("to") or "") != expected_target:
                selected, reason = None, "unexpected_variable_target"
        else:
            selected, reason = _match_transition(transitions, turn)
        evidence.append(
            {
                "turn": turn_index,
                "state_id": current,
                "signal": str(turn.get("signal") or ""),
                "decision": reason,
                **({"variable_values": resolved_values} if use_variable_values else {}),
            }
        )
        if selected is None:
            return {
                "scenario_id": scenario_id,
                "status": "indeterminate" if "indeterminate" in reason or "ambiguous" in reason else "failed",
                "actual_path": actual_path,
                "failed_state_id": current,
                "reason": reason,
                "evidence": evidence,
            }
        target = str(selected.get("to") or "").strip()
        if target == "__end__":
            actual_path.append(target)
            current = target
            break
        if target not in states:
            return {
                "scenario_id": scenario_id,
                "status": "failed",
                "actual_path": actual_path,
                "failed_state_id": current,
                "reason": "transition_target_not_found",
                "evidence": evidence,
            }
        current = target
        actual_path.append(current)

    expected_terminal = str(scenario.get("expected_terminal_id") or "").strip()
    expected_state = str(scenario.get("expected_state_id") or "").strip()
    if expected_state and current != expected_state:
        status, reason = "failed", "unexpected_state"
    elif expected_state and current == expected_state:
        status, reason = "passed", "expected_state_reached"
    elif expected_terminal and current != expected_terminal:
        status, reason = "failed", "unexpected_terminal"
    elif current == "__end__" or not (states.get(current, {}).get("transitions") or []):
        status, reason = "passed", "expected_path_completed"
    else:
        status, reason = "indeterminate", "scenario_ended_before_terminal"
    return {
        "scenario_id": scenario_id,
        "status": status,
        "actual_path": actual_path,
        "expected_terminal_id": expected_terminal or None,
        "expected_state_id": expected_state or None,
        "failed_state_id": None if status == "passed" else current,
        "reason": reason,
        "evidence": evidence,
    }


def _playback_source_semantic_route(
    definition: Mapping[str, Any], scenario: Mapping[str, Any]
) -> Dict[str, Any]:
    from .sop_requirement_manifest import (
        SOURCE_CONTRACT_MATCH_THRESHOLD,
        _branch_condition_score,
        _text_score,
    )

    expected = scenario["source_semantic_route"]
    condition = str(expected.get("condition") or "").strip()
    action = str(expected.get("action") or "").strip()
    scenario_id = str(scenario.get("scenario_id") or "source_semantic_route")
    journey_id = str(scenario.get("journey_id") or "")
    journey = next(
        (item for item in _journeys(definition) if not journey_id or str(item.get("id") or "") == journey_id),
        None,
    )
    if not journey or not condition or not action:
        return {"scenario_id": scenario_id, "status": "failed", "actual_path": [],
                "failed_state_id": None, "reason": "source_semantic_route_invalid", "evidence": []}
    states = {
        str(item.get("id") or ""): item
        for item in journey.get("states") or []
        if isinstance(item, Mapping) and str(item.get("id") or "")
    }
    matches = []
    for source_id, state in states.items():
        for edge in state.get("transitions") or []:
            if not isinstance(edge, Mapping):
                continue
            target_id = str(edge.get("to") or "")
            target = states.get(target_id)
            if target is None:
                continue
            condition_score = _branch_condition_score(condition, str(edge.get("condition") or ""))
            target_text = " ".join(
                str(target.get(field) or "")
                for field in ("title", "state_name", "description", "chat_state")
            )
            action_score = _text_score(action, target_text)
            if min(condition_score, action_score) >= SOURCE_CONTRACT_MATCH_THRESHOLD:
                matches.append((min(condition_score, action_score), source_id, target_id))
    matches.sort(reverse=True)
    unique = len(matches) == 1 or (
        len(matches) > 1 and matches[0][0] > matches[1][0] + 0.1
    )
    if not unique and matches:
        # A source condition may reach one responsibility from several states
        # (for example, escalation after a failed retry or a retry limit).
        # These are equivalent routes only when their source states differ.
        unique = (
            len({target_id for _, _, target_id in matches}) == 1
            and len({source_id for _, source_id, _ in matches}) == len(matches)
        )
    if not matches or not unique:
        return {"scenario_id": scenario_id, "status": "failed", "actual_path": [],
                "failed_state_id": None,
                "reason": "source_semantic_route_missing" if not matches else "source_semantic_route_ambiguous",
                "evidence": []}
    _, source_id, target_id = matches[0]
    return {"scenario_id": scenario_id, "status": "passed",
            "actual_path": [source_id, target_id], "failed_state_id": None,
            "reason": "source_condition_and_action_reached",
            "evidence": [{"state_id": source_id, "target_state_id": target_id}]}


def playback_scenarios(
    definition: Mapping[str, Any], scenarios: Sequence[Mapping[str, Any]]
) -> list[Dict[str, Any]]:
    return [playback_scenario(definition, scenario) for scenario in scenarios]


def build_requirement_playback_scenarios(
    definition: Mapping[str, Any],
    requirement_manifest: Mapping[str, Any] | None,
    *,
    source_nodes: Sequence[Mapping[str, Any]] = (),
) -> list[Dict[str, Any]]:
    """Build data-driven edge checks from source-backed flow requirements."""

    journeys = _journeys(definition)
    journey_id = str((journeys[0] if journeys else {}).get("id") or "")
    scenarios: list[Dict[str, Any]] = []
    for index, requirement in enumerate(
        (requirement_manifest or {}).get("requirements") or [], start=1
    ):
        if not isinstance(requirement, Mapping):
            continue
        if str(requirement.get("type") or "") not in {"branch", "sequence", "inline_edge"}:
            continue
        source_id = str(requirement.get("from_node_id") or "").strip()
        target_id = str(requirement.get("expected_target_node_id") or "").strip()
        expected_condition = str(
            requirement.get("condition")
            or requirement.get("expected_condition")
            or ""
        ).strip()
        if not source_id or not target_id:
            continue
        requirement_id = str(requirement.get("requirement_id") or f"requirement_{index:04d}")
        scenarios.append(
            {
                "scenario_id": f"requirement:{requirement_id}",
                "journey_id": journey_id,
                "requirement_ids": [requirement_id],
                "start_state_id": source_id,
                "turns": [
                    {
                        "target_state_id": target_id,
                        **(
                            {"condition": expected_condition}
                            if expected_condition
                            else {}
                        ),
                    }
                ],
                "expected_state_id": target_id,
                "source_refs": [f"requirement:{requirement_id}"],
            }
        )
    if scenarios:
        return scenarios

    # A confirmed SOP may carry explicit edges even when the requirement
    # extractor could not pair its prose with source and target node IDs.
    # Never derive expected routes from the generated definition under test.
    explicit_sources = {
        "sop_explicit_prose_route",
        "sop_explicit_branch_list",
        "sop_explicit_reference",
        "flat_compiler_lock",
    }
    seen: set[tuple[str, str, str]] = set()
    for node in source_nodes:
        if not isinstance(node, Mapping):
            continue
        source_id = str(node.get("node_id") or "").strip()
        if not source_id:
            continue
        for index, edge in enumerate(node.get("transitions") or [], start=1):
            if not isinstance(edge, Mapping):
                continue
            source = str(edge.get("source") or "").strip()
            target_id = str(edge.get("target_state_id") or "").strip()
            condition = str(edge.get("condition") or "").strip()
            evidence = str(edge.get("evidence") or "").strip()
            locked_flat_condition = (
                source == "flat_compiler_lock"
                and str(node.get("hierarchy_kind") or "") == "flat_compiler_lock"
                and any(
                    condition in str(node.get(field) or "")
                    for field in ("node_key_info", "instruction")
                )
            )
            confirmed_source_condition = (
                source in explicit_sources
                and condition in str(node.get("node_key_info") or "")
            )
            if (
                source not in explicit_sources
                or not target_id
                or not condition
                or not (evidence or locked_flat_condition or confirmed_source_condition)
            ):
                continue
            key = (source_id, target_id, condition)
            if key in seen:
                continue
            seen.add(key)
            source_ref = f"source_edge:{source_id}:{index}"
            scenarios.append(
                {
                    "scenario_id": source_ref,
                    "journey_id": journey_id,
                    "start_state_id": source_id,
                    "turns": [{"target_state_id": target_id, "condition": condition}],
                    "expected_state_id": target_id,
                    "source_refs": [source_ref],
                }
            )
    if not scenarios:
        source_ids = {
            str(node.get("node_id") or "")
            for node in source_nodes if isinstance(node, Mapping)
        }
        by_section = {
            str(node.get("section_path") or ""): str(node.get("node_id") or "")
            for node in source_nodes
            if isinstance(node, Mapping)
            and str(node.get("section_path") or "")
            and str(node.get("node_id") or "")
        }
        for node in source_nodes:
            if not isinstance(node, Mapping) or str(node.get("hierarchy_kind") or "") != "inline_flow_tree":
                continue
            source_id = str(node.get("parent_node_id") or "").strip()
            target_id = str(node.get("node_id") or "").strip()
            section = str(node.get("section_path") or "")
            if not source_id and "." in section:
                source_id = by_section.get(section.rsplit(".", 1)[0], "")
            if not source_id or not target_id or source_id not in source_ids:
                continue
            source_ref = f"source_parent:{source_id}->{target_id}"
            scenarios.append(
                {
                    "scenario_id": source_ref,
                    "journey_id": journey_id,
                    "start_state_id": source_id,
                    "turns": [{"target_state_id": target_id}],
                    "expected_state_id": target_id,
                    "source_refs": [source_ref],
                }
            )
    if not scenarios:
        named_nodes = [node for node in source_nodes if isinstance(node, Mapping)]
        for node in named_nodes:
            source_id = str(node.get("node_id") or "").strip()
            source_text = str(node.get("node_key_info") or "")
            if not source_id or not source_text:
                continue
            for target in named_nodes:
                target_id = str(target.get("node_id") or "").strip()
                target_name = str(target.get("node_name") or "").strip()
                if not target_id or target_id == source_id or not target_name:
                    continue
                core_name = re.sub(r"(?:节点|环节|流程)$", "", target_name)
                if not core_name:
                    continue
                pattern = (
                    rf"进入(?:[「“])?{re.escape(core_name)}"
                    rf"(?:节点|环节|流程)?(?:[」”])?(?![\u4e00-\u9fffA-Za-z0-9_])"
                )
                matches = list(re.finditer(pattern, source_text))
                if not matches:
                    continue
                if sum(
                    1 for candidate in named_nodes
                    if re.sub(r"(?:节点|环节|流程)$", "", str(candidate.get("node_name") or ""))
                    == core_name
                ) != 1:
                    continue
                for index, match in enumerate(matches, start=1):
                    clause_start = max(
                        source_text.rfind(mark, 0, match.start())
                        for mark in "。；;：:\n"
                    )
                    condition = source_text[clause_start + 1:match.start()].strip(" ，,、")
                    condition = re.sub(r"^(?:若|如果|当)", "", condition)
                    condition = re.sub(r"(?:则|时|直接)$", "", condition).strip()
                    source_ref = f"source_text_edge:{source_id}->{target_id}:{index}"
                    scenarios.append(
                        {
                            "scenario_id": source_ref,
                            "journey_id": journey_id,
                            "start_state_id": source_id,
                            "turns": [{
                                "target_state_id": target_id,
                                **({"condition": condition} if condition else {}),
                            }],
                            "expected_state_id": target_id,
                            "source_refs": [source_ref],
                        }
                    )
    if not scenarios:
        semantic_nodes = (requirement_manifest or {}).get("nodes") or source_nodes
        for node in semantic_nodes:
            if not isinstance(node, Mapping):
                continue
            text = str(node.get("node_key_info") or "")
            for index, match in enumerate(re.finditer(
                r"(?:^|[。；;])\s*(?:若|如果|当)\s*"
                r"(?P<condition>[^，,。；;：:\n]{2,90})[，,]\s*"
                r"(?:则)?\s*(?P<action>[^。；;\n]{4,180})",
                text,
            ), start=1):
                source_ref = f"source_semantic:{node.get('node_id') or index}:{index}"
                scenarios.append({
                    "scenario_id": source_ref,
                    "journey_id": journey_id,
                    "source_semantic_route": {
                        "condition": match.group("condition").strip(),
                        "action": match.group("action").strip(),
                    },
                    "source_refs": [source_ref],
                })
    return scenarios


__all__ = [
    "build_requirement_playback_scenarios",
    "playback_scenario",
    "playback_scenarios",
]
