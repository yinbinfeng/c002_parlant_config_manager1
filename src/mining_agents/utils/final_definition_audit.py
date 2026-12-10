"""Unified structural, semantic, runtime, and playback audit for API3."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from typing import Any, Dict, Mapping, Sequence

from .final_definition_playback import playback_scenarios


FINAL_KEYS = {"agent", "variables", "canned_responses", "guidelines", "journeys"}
_BLACKBOX_CONDITIONS = (
    "进入下一阶段",
    "正常推进",
    "已完成处理",
    "安全收尾",
    "根据情况决定",
    "完成当前阶段后进入",
)


def _issue(
    issue_id: str,
    category: str,
    problem: str,
    *,
    severity: str = "blocker",
    affected_ids: Sequence[str] = (),
    evidence: str = "",
) -> Dict[str, Any]:
    return {
        "issue_id": issue_id,
        "severity": severity,
        "category": category,
        "affected_ids": [str(item) for item in affected_ids if str(item)],
        "problem": problem,
        "evidence": evidence or problem,
        "expected_fix": "Repair only the affected elements and rerun the final audit.",
        "acceptance_check": "The issue no longer appears in the deterministic audit.",
    }


def _items(definition: Mapping[str, Any], section: str, key: str) -> list[Mapping[str, Any]]:
    wrapper = definition.get(section)
    raw = wrapper.get(key) if isinstance(wrapper, Mapping) else []
    return [item for item in (raw or []) if isinstance(item, Mapping)]


def _reachable(entry: str, states: Mapping[str, Mapping[str, Any]]) -> set[str]:
    reached: set[str] = set()
    pending = [entry]
    while pending:
        current = pending.pop()
        if current in reached or current not in states:
            continue
        reached.add(current)
        pending.extend(
            str(edge.get("to") or "")
            for edge in (states[current].get("transitions") or [])
            if isinstance(edge, Mapping) and str(edge.get("to") or "") != "__end__"
        )
    return reached


def _states_with_terminal_path(
    states: Mapping[str, Mapping[str, Any]],
) -> set[str]:
    """Return states from which at least one finite path reaches a terminal."""

    reverse: Dict[str, set[str]] = {state_id: set() for state_id in states}
    terminal_reachable: set[str] = set()
    for state_id, state in states.items():
        transitions = [
            edge
            for edge in (state.get("transitions") or [])
            if isinstance(edge, Mapping)
        ]
        if state.get("type") == "terminal" or not transitions:
            terminal_reachable.add(state_id)
        for edge in transitions:
            target = str(edge.get("to") or "").strip()
            if target == "__end__":
                terminal_reachable.add(state_id)
            elif target in reverse:
                reverse[target].add(state_id)
    pending = list(terminal_reachable)
    while pending:
        target = pending.pop()
        for predecessor in reverse.get(target, set()):
            if predecessor in terminal_reachable:
                continue
            terminal_reachable.add(predecessor)
            pending.append(predecessor)
    return terminal_reachable


def audit_final_definition(
    definition: Mapping[str, Any],
    *,
    scenarios: Sequence[Mapping[str, Any]] = (),
    require_playback: bool = False,
    runtime_capability_level: str = "",
    agent_scenario: str = "",
) -> Dict[str, Any]:
    structural: list[Dict[str, Any]] = []
    semantic: list[Dict[str, Any]] = []
    runtime: list[Dict[str, Any]] = []
    if set(definition) != FINAL_KEYS:
        structural.append(
            _issue("final_root_keys", "structural", "final Definition root keys are not the five-block contract")
        )

    variables = _items(definition, "variables", "variables")
    canned = _items(definition, "canned_responses", "responses")
    guidelines = _items(definition, "guidelines", "guidelines")
    journeys = _items(definition, "journeys", "journeys")
    if len(journeys) != 1 or str((journeys[0] if journeys else {}).get("sop_type") or "") != "main":
        structural.append(
            _issue("main_only_contract", "structural", "API3 must contain exactly one main Journey")
        )

    variable_names = {str(item.get("name") or "") for item in variables if str(item.get("name") or "")}
    canned_ids = {str(item.get("id") or "") for item in canned if str(item.get("id") or "")}
    guideline_ids = {str(item.get("id") or "") for item in guidelines if str(item.get("id") or "")}
    journey_ids = {str(item.get("id") or "") for item in journeys if str(item.get("id") or "")}
    all_state_ids: set[str] = set()
    source_conflicts: list[Any] = []
    existing_runtime_blockers: list[Any] = []
    repair_rounds: Dict[str, int] = {}

    for journey_index, journey in enumerate(journeys):
        journey_id = str(journey.get("id") or f"journey_{journey_index}")
        metadata = journey.get("metadata") if isinstance(journey.get("metadata"), Mapping) else {}
        prior_summary = (
            metadata.get("generator_quality_summary")
            if isinstance(metadata.get("generator_quality_summary"), Mapping)
            else {}
        )
        source_conflicts.extend(prior_summary.get("source_conflicts") or [])
        existing_runtime_blockers.extend(prior_summary.get("runtime_blockers") or [])
        for key, value in (prior_summary.get("repair_rounds") or {}).items():
            try:
                repair_rounds[str(key)] = max(repair_rounds.get(str(key), 0), int(value))
            except (TypeError, ValueError):
                continue
        state_list = [item for item in (journey.get("states") or []) if isinstance(item, Mapping)]
        states = {str(item.get("id") or ""): item for item in state_list if str(item.get("id") or "")}
        if len(states) != len(state_list) or all_state_ids & set(states):
            structural.append(
                _issue(f"duplicate_state_{journey_index}", "structural", "State IDs are missing or duplicated", affected_ids=[journey_id])
            )
        all_state_ids.update(states)
        entry = str(journey.get("entry_node") or "")
        if entry not in states:
            structural.append(
                _issue(f"entry_{journey_index}", "structural", "Journey entry_node cannot be resolved", affected_ids=[journey_id, entry])
            )
        else:
            reachable = _reachable(entry, states)
            unreachable = sorted(set(states) - reachable)
            if unreachable:
                structural.append(
                    _issue(f"unreachable_{journey_index}", "structural", "Journey contains unreachable States", affected_ids=unreachable)
                )
            no_terminal_path = sorted(
                reachable - _states_with_terminal_path(states)
            )
            if no_terminal_path:
                structural.append(
                    _issue(
                        f"no_terminal_path_{journey_index}",
                        "structural",
                        "Reachable States cannot complete through any finite path to a terminal",
                        affected_ids=no_terminal_path,
                    )
                )

        for state_id, state in states.items():
            transitions = [item for item in (state.get("transitions") or []) if isinstance(item, Mapping)]
            is_terminal = state.get("type") == "terminal" or not transitions
            if state.get("type") == "terminal" and transitions:
                structural.append(
                    _issue(f"terminal_outbound_{state_id}", "structural", "Terminal State has outbound transitions", affected_ids=[state_id])
                )
            if not is_terminal and not transitions:
                structural.append(
                    _issue(f"missing_outbound_{state_id}", "structural", "Non-terminal State has no outbound transition", affected_ids=[state_id])
                )
            seen_edges: set[tuple[str, str]] = set()
            seen_conditions: set[str] = set()
            for edge_index, edge in enumerate(transitions):
                edge_id = str(edge.get("transition_id") or f"{state_id}:{edge_index}")
                to = str(edge.get("to") or "").strip()
                child = str(edge.get("journey") or "").strip()
                if bool(to) == bool(child):
                    structural.append(
                        _issue(f"target_xor_{edge_id}", "structural", "Transition must set exactly one target", affected_ids=[state_id, edge_id])
                    )
                if to and to != "__end__" and to not in states:
                    structural.append(
                        _issue(f"dangling_{edge_id}", "structural", "Transition target cannot be resolved in the current Journey", affected_ids=[state_id, edge_id, to])
                    )
                if child:
                    structural.append(
                        _issue(f"child_journey_{edge_id}", "structural", "Main-only API3 cannot reference child Journeys", affected_ids=[state_id, edge_id, child])
                    )
                condition = str(edge.get("condition") or "").strip()
                normalized = re.sub(r"\s+", "", condition).lower()
                signature = (to or child, normalized)
                if not condition:
                    semantic.append(
                        _issue(f"empty_condition_{edge_id}", "semantic", "Transition condition is empty", affected_ids=[state_id, edge_id])
                    )
                elif any(marker in condition for marker in _BLACKBOX_CONDITIONS):
                    semantic.append(
                        _issue(f"blackbox_condition_{edge_id}", "semantic", "Transition condition is not an observable signal", affected_ids=[state_id, edge_id], evidence=condition)
                    )
                if signature in seen_edges or normalized in seen_conditions:
                    semantic.append(
                        _issue(f"duplicate_condition_{edge_id}", "semantic", "State has duplicate transition conditions", affected_ids=[state_id, edge_id])
                    )
                seen_edges.add(signature)
                seen_conditions.add(normalized)

            for reference in state.get("canned_responses") or []:
                if str(reference) not in canned_ids:
                    structural.append(
                        _issue(f"state_canned_{state_id}_{reference}", "structural", "State references a missing Canned Response", affected_ids=[state_id, str(reference)])
                    )
            for reference in state.get("variables") or []:
                if str(reference) not in variable_names:
                    structural.append(
                        _issue(f"state_variable_{state_id}_{reference}", "structural", "State references a missing Variable", affected_ids=[state_id, str(reference)])
                    )
            if state.get("tool_state"):
                runtime.append(
                    _issue(f"tool_contract_{state_id}", "runtime", "State references Tool behavior absent from the five-block contract", affected_ids=[state_id])
                )

    for guideline in guidelines:
        guideline_id = str(guideline.get("id") or "")
        scope = str(guideline.get("scope") or guideline.get("category") or "").lower()
        if scope == "journey" and not (guideline.get("journey_ids") or []):
            structural.append(
                _issue(
                    f"guideline_scope_journey_{guideline_id}",
                    "structural",
                    "Journey-scoped Guideline must reference its Journey",
                    affected_ids=[guideline_id],
                )
            )
        if scope == "journey" and not (guideline.get("node_ids") or []):
            structural.append(
                _issue(
                    f"guideline_scope_state_{guideline_id}",
                    "structural",
                    "Journey-scoped Guideline must reference at least one State",
                    affected_ids=[guideline_id],
                )
            )
        for reference in guideline.get("journey_ids") or []:
            if str(reference) not in journey_ids:
                structural.append(_issue(f"guideline_journey_{guideline_id}_{reference}", "structural", "Guideline references a missing Journey", affected_ids=[guideline_id, str(reference)]))
        for reference in guideline.get("node_ids") or []:
            if str(reference) not in all_state_ids:
                structural.append(_issue(f"guideline_state_{guideline_id}_{reference}", "structural", "Guideline references a missing State", affected_ids=[guideline_id, str(reference)]))
        for reference in guideline.get("canned_responses") or []:
            if str(reference) not in canned_ids:
                structural.append(_issue(f"guideline_canned_{guideline_id}_{reference}", "structural", "Guideline references a missing Canned Response", affected_ids=[guideline_id, str(reference)]))

    readable_payload = json.dumps(
        {
            "canned": canned,
            "guidelines": guidelines,
            "journeys": journeys,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    for variable in variables:
        name = str(variable.get("name") or "")
        if name and f"{{{name}}}" not in readable_payload and name not in readable_payload:
            runtime.append(
                _issue(f"unused_variable_{name}", "runtime", "Variable has no observable read location", affected_ids=[name])
            )
    if agent_scenario in {"inbound", "outbound"}:
        from .scenario_variable_binding import audit_final_scenario_variables

        for index, problem in enumerate(audit_final_scenario_variables(definition), start=1):
            semantic.append(
                _issue(
                    f"scenario_variable_{index:03d}",
                    "semantic",
                    problem,
                    evidence=problem,
                )
            )

    agent = definition.get("agent") if isinstance(definition.get("agent"), Mapping) else {}
    agent_metadata = agent.get("metadata") if isinstance(agent.get("metadata"), Mapping) else {}
    runtime_level = str(
        runtime_capability_level
        or agent_metadata.get("runtime_capability_level")
        or ""
    ).lower()
    if str(agent_metadata.get("system_query_modeling") or "").lower() == "demo_chat":
        runtime.append(_issue("demo_chat_runtime", "runtime", "System queries are modeled as demo chat behavior", severity="major"))
    if str(agent_metadata.get("session_variable_modeling") or "").lower() == "demo_variable":
        runtime.append(_issue("demo_variable_runtime", "runtime", "Session variables are not backed by production storage", severity="major"))
    for index, blocker in enumerate(existing_runtime_blockers, start=1):
        problem = (
            str(blocker.get("problem") or blocker.get("evidence") or "")
            if isinstance(blocker, Mapping)
            else str(blocker)
        ).strip()
        if problem:
            runtime.append(
                _issue(
                    f"declared_runtime_blocker_{index:03d}",
                    "runtime",
                    problem,
                    severity="major",
                )
            )

    playback = playback_scenarios(definition, scenarios)
    if require_playback and not scenarios:
        semantic.append(
            _issue(
                "playback_scenarios_missing",
                "playback",
                "No source-derived playback scenarios were supplied",
            )
        )
        runtime.append(
            _issue(
                "playback_not_run",
                "runtime",
                "Runtime readiness cannot be established without required playback",
            )
        )
    playback_issues = [
        _issue(
            f"playback_{item['scenario_id']}",
            "playback",
            f"Scenario playback {item['status']}: {item['reason']}",
            affected_ids=[str(item.get("failed_state_id") or "")],
            evidence=json.dumps(item, ensure_ascii=False),
        )
        for item in playback
        if item.get("status") != "passed"
    ]
    semantic.extend(playback_issues)
    structural_passed = not structural
    semantic_passed = not semantic
    runtime_ready = (
        not runtime
        and not playback_issues
        and runtime_level not in {"demo", "configuration_only", "simulated"}
    )
    issues = structural + semantic + runtime
    return {
        "structural_passed": structural_passed,
        "semantic_passed": semantic_passed,
        "runtime_ready": runtime_ready,
        "runtime_blockers": [item for item in runtime],
        "source_conflicts": list(dict.fromkeys(str(item) for item in source_conflicts if str(item))),
        "repair_rounds": repair_rounds,
        "open_issue_ids": [item["issue_id"] for item in issues],
        "issues": issues,
        "playback": playback,
    }


def attach_generator_quality_summary(
    definition: Mapping[str, Any], audit: Mapping[str, Any]
) -> Dict[str, Any]:
    result = deepcopy(dict(definition))
    journeys = (result.get("journeys") or {}).get("journeys") or []
    computed = {
        "structural_passed": bool(audit.get("structural_passed")),
        "semantic_passed": bool(audit.get("semantic_passed")),
        "runtime_ready": bool(audit.get("runtime_ready")),
        "runtime_blockers": [
            str(item.get("problem") or item.get("evidence") or "")
            if isinstance(item, Mapping)
            else str(item)
            for item in (audit.get("runtime_blockers") or [])
            if str(item)
        ],
        "source_conflicts": list(audit.get("source_conflicts") or []),
        "open_issue_ids": list(audit.get("open_issue_ids") or []),
        "repair_rounds": dict(audit.get("repair_rounds") or {}),
    }
    for journey in journeys:
        if not isinstance(journey, dict):
            continue
        metadata = journey.setdefault("metadata", {})
        summary = deepcopy(metadata.get("generator_quality_summary") or {})
        summary.update(deepcopy(computed))
        metadata["generator_quality_summary"] = summary
        if not computed["structural_passed"] or not computed["semantic_passed"]:
            journey["status"] = "draft"
    return result


__all__ = ["attach_generator_quality_summary", "audit_final_definition"]
