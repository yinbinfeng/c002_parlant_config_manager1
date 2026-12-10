"""Versioned production gate for API3 generated definitions.

The default compatibility policy preserves the historical productionReady
decision.  The strict policy additionally requires all five readiness layers.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

_FINAL_PACKAGE_SOURCE = "final_parlant_config"
COMPAT_GATE_POLICY = "api3-gate-v1-compat"
STRICT_GATE_POLICY = "api3-gate-v2-runtime"


def _value(payload: Dict[str, Any], camel: str, snake: str, default: Any) -> Any:
    if camel in payload:
        return payload[camel]
    return payload.get(snake, default)


def evaluate_production_gate(final_sop: Any) -> Dict[str, Any]:
    """Evaluate compatibility and strict readiness without conflating them."""
    if not isinstance(final_sop, dict):
        return {
            "productionReady": False,
            "reasons": ["final_sop is not an object"],
            "gatePolicyVersion": COMPAT_GATE_POLICY,
            "runtimeCapabilityLevel": "unknown",
            "runtimeReady": False,
            "runtime_ready": False,
        }

    policy = str(
        _value(final_sop, "gatePolicyVersion", "gate_policy_version", COMPAT_GATE_POLICY)
        or COMPAT_GATE_POLICY
    )
    validation_passed = final_sop.get("validationPassed")
    package_source = final_sop.get("packageSource")
    compliance_gate_passed = final_sop.get("complianceGatePassed")
    structural_passed = bool(
        _value(final_sop, "structuralPassed", "structural_passed", validation_passed is True)
    )
    semantic_passed = bool(
        _value(final_sop, "semanticPassed", "semantic_passed", validation_passed is True)
    )
    runtime_ready = bool(_value(final_sop, "runtimeReady", "runtime_ready", False))
    translation_passed = bool(
        _value(final_sop, "translationPassed", "translation_passed", True)
    )
    projection_passed = bool(
        _value(final_sop, "projectionPassed", "projection_passed", True)
    )
    runtime_level = str(
        _value(final_sop, "runtimeCapabilityLevel", "runtime_capability_level", "unknown")
        or "unknown"
    )

    reasons: List[str] = []
    if validation_passed is not True:
        reasons.append(f"validationPassed != true (got {validation_passed!r})")
    if package_source != _FINAL_PACKAGE_SOURCE:
        reasons.append(
            f"packageSource != '{_FINAL_PACKAGE_SOURCE}' (got {package_source!r})"
        )
    if compliance_gate_passed is False:
        reasons.append("complianceGatePassed == false")

    # These checks run after Step8, so they can only preserve or lower the
    # release decision under both compatibility and strict policies.
    if not translation_passed:
        reasons.append("translationPassed != true")
    if not projection_passed:
        reasons.append("projectionPassed != true")

    if policy == STRICT_GATE_POLICY:
        for name, passed in (
            ("structuralPassed", structural_passed),
            ("semanticPassed", semantic_passed),
            ("runtimeReady", runtime_ready),
        ):
            if not passed:
                reasons.append(f"{name} != true")

    return {
        "productionReady": not reasons,
        "reasons": reasons,
        "gatePolicyVersion": policy,
        "structuralPassed": structural_passed,
        "semanticPassed": semantic_passed,
        "runtimeCapabilityLevel": runtime_level,
        "runtimeReady": runtime_ready,
        "runtime_ready": runtime_ready,
        "translationPassed": translation_passed,
        "projectionPassed": projection_passed,
    }


def is_production_ready(final_sop: Any) -> bool:
    return bool(evaluate_production_gate(final_sop)["productionReady"])


def annotate_production_gate(final_sop: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(final_sop, dict):
        return final_sop
    gate = evaluate_production_gate(final_sop)
    final_sop["productionReady"] = gate["productionReady"]
    if gate["reasons"]:
        final_sop["productionReadyReasons"] = gate["reasons"]
    else:
        final_sop.pop("productionReadyReasons", None)
    return final_sop


def production_gate_fields() -> Tuple[str, ...]:
    return ("productionReady", "productionReadyReasons")
