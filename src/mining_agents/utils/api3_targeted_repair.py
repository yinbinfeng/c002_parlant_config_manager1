"""Transactional DefinitionDelta application with final-definition acceptance."""

from __future__ import annotations

from typing import Any, Dict, Iterable, Mapping, Sequence, Tuple

from .api3_definition_delta import DefinitionDeltaError, apply_definition_delta
from .final_definition_audit import audit_final_definition


class TargetedDefinitionRepairError(ValueError):
    """The candidate DefinitionDelta failed acceptance and was not committed."""


def apply_targeted_definition_delta(
    definition: Mapping[str, Any],
    delta: Mapping[str, Any],
    *,
    allowed_resources: Iterable[str],
    scenarios: Sequence[Mapping[str, Any]] = (),
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    baseline_audit = audit_final_definition(definition, scenarios=scenarios)
    try:
        candidate, delta_audit = apply_definition_delta(
            definition,
            delta,
            allowed_resources=allowed_resources,
        )
    except DefinitionDeltaError as error:
        raise TargetedDefinitionRepairError(str(error)) from error
    candidate_audit = audit_final_definition(candidate, scenarios=scenarios)
    baseline_blockers = {
        str(item.get("issue_id") or "")
        for item in (baseline_audit.get("issues") or [])
        if str(item.get("severity") or "") == "blocker"
    }
    candidate_blockers = {
        str(item.get("issue_id") or "")
        for item in (candidate_audit.get("issues") or [])
        if str(item.get("severity") or "") == "blocker"
    }
    new_blockers = sorted(candidate_blockers - baseline_blockers)
    if new_blockers:
        raise TargetedDefinitionRepairError(
            "DefinitionDelta introduced blockers: " + ", ".join(new_blockers)
        )

    requested = {
        str(item) for item in (delta.get("issue_ids") or []) if str(item)
    }
    open_ids = set(candidate_audit.get("open_issue_ids") or [])
    closed = sorted(requested - open_ids)
    unresolved = sorted(requested & open_ids)
    if unresolved:
        raise TargetedDefinitionRepairError(
            "DefinitionDelta did not satisfy acceptance: " + ", ".join(unresolved)
        )
    return candidate, {
        **delta_audit,
        "closed_issue_ids": closed,
        "open_issue_ids": unresolved,
        "baseline_audit": baseline_audit,
        "final_audit": candidate_audit,
    }


__all__ = ["TargetedDefinitionRepairError", "apply_targeted_definition_delta"]
