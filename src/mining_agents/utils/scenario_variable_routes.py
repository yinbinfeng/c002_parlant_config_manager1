"""Evaluate source-backed variable predicates on an existing Journey graph."""

from __future__ import annotations

from itertools import product
from typing import Any, Mapping, Sequence


def normalized_value(value: Any) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "unknown"
    return str(value).strip().lower() or "unknown"


def resolve_variable_values(
    definition: Mapping[str, Any],
    current_values: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """Use a session/customer value when present; otherwise use the declared default."""
    section = definition.get("variables") or {}
    items = section.get("variables") or [] if isinstance(section, Mapping) else []
    overrides = current_values or {}
    result: dict[str, str] = {}
    for item in items:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or item.get("id") or "").strip()
        if not name:
            continue
        raw_default = item.get("default_value")
        if isinstance(raw_default, list):
            # Old schema V2 used this field for allowed values, not a current value.
            raw_default = None
        raw_value = overrides[name] if name in overrides else raw_default
        value = normalized_value(raw_value)
        allowed = item.get("allowed_values") or []
        if allowed and value not in {normalized_value(option) for option in allowed}:
            raise ValueError(f"variable `{name}` has value outside allowed_values: {value}")
        result[name] = value
    unknown_names = set(overrides) - set(result)
    if unknown_names:
        raise ValueError(f"current values reference undeclared variables: {sorted(unknown_names)}")
    return result


def select_variable_transition(
    transitions: Sequence[Mapping[str, Any]],
    values: Mapping[str, Any],
) -> tuple[Mapping[str, Any] | None, str]:
    """Select one existing edge using equality predicates; never infer an edge."""
    matches: list[Mapping[str, Any]] = []
    for transition in transitions:
        conditions = transition.get("variable_conditions") or []
        if not conditions:
            continue
        if not isinstance(conditions, list):
            return None, "invalid_variable_conditions"
        passed = True
        for condition in conditions:
            if not isinstance(condition, Mapping):
                return None, "invalid_variable_condition"
            name = str(condition.get("name") or "").strip()
            operator = str(condition.get("operator") or "").strip()
            if not name or operator != "equals" or "value" not in condition:
                return None, "unsupported_variable_condition"
            if name not in values:
                return None, f"variable_value_missing:{name}"
            if normalized_value(values[name]) != normalized_value(condition["value"]):
                passed = False
                break
        if passed:
            matches.append(transition)
    if len(matches) == 1:
        return matches[0], "matched_variable_conditions"
    if len(matches) > 1:
        return None, "ambiguous_variable_conditions"
    return None, "no_matching_variable_condition"


def audit_variable_route_values(definition: Mapping[str, Any]) -> list[str]:
    """Check every declared non-unknown value against existing conditional edges."""
    section = definition.get("variables") or {}
    variables = section.get("variables") or [] if isinstance(section, Mapping) else []
    by_name = {
        str(item.get("name") or ""): item
        for item in variables if isinstance(item, Mapping) and str(item.get("name") or "")
    }
    journey_section = definition.get("journeys") or {}
    journeys = journey_section.get("journeys") or [] if isinstance(journey_section, Mapping) else []
    issues: list[str] = []
    try:
        resolve_variable_values(definition)
    except ValueError as error:
        issues.append(f"variable_default_invalid:{error}")
    for journey in journeys:
        if not isinstance(journey, Mapping):
            continue
        for state in journey.get("states") or []:
            if not isinstance(state, Mapping):
                continue
            state_id = str(state.get("id") or "")
            transitions = [edge for edge in state.get("transitions") or [] if isinstance(edge, Mapping)]
            names = sorted({
                str(condition.get("name") or "")
                for edge in transitions
                for condition in edge.get("variable_conditions") or []
                if isinstance(condition, Mapping) and str(condition.get("name") or "")
            })
            if not names:
                continue
            if any(not (edge.get("variable_conditions") or []) for edge in transitions):
                issues.append(f"variable_route_mixed_unconditional:{state_id}")
            options: list[list[str]] = []
            for name in names:
                variable = by_name.get(name)
                if variable is None:
                    issues.append(f"variable_route_undeclared:{state_id}:{name}")
                    options = []
                    break
                allowed = [normalized_value(value) for value in variable.get("allowed_values") or []]
                non_unknown = [value for value in allowed if value != "unknown"]
                if not non_unknown:
                    issues.append(f"variable_route_values_missing:{state_id}:{name}")
                    options = []
                    break
                options.append(list(dict.fromkeys(non_unknown)))
            if not options:
                continue
            combinations = 1
            for values in options:
                combinations *= len(values)
            if combinations > 64:
                issues.append(f"variable_route_combinations_exceeded:{state_id}:{combinations}")
                continue
            for combination in product(*options):
                values = dict(zip(names, combination))
                selected, reason = select_variable_transition(transitions, values)
                if selected is None:
                    detail = ",".join(f"{name}={value}" for name, value in values.items())
                    issues.append(f"variable_route_{reason}:{state_id}:{detail}")
            unknown_values = {name: "unknown" for name in names}
            selected, _reason = select_variable_transition(transitions, unknown_values)
            if selected is not None and any(
                normalized_value(condition.get("value")) != "unknown"
                for condition in selected.get("variable_conditions") or []
                if isinstance(condition, Mapping)
            ):
                issues.append(f"variable_route_unknown_matches_business_edge:{state_id}")
    return list(dict.fromkeys(issues))
