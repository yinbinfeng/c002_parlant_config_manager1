#!/usr/bin/env python3
"""Read-only main SOP semantic audit (observe only — does not modify sop)."""

from __future__ import annotations

from typing import Any, Dict, List

from .business_text_utils import (
    GENERIC_PLACEHOLDER_INSTRUCTION,
    is_placeholder_instruction,
)


def audit_main_sop_semantics(main_sop: Dict[str, Any]) -> Dict[str, Any]:
    issues: List[Dict[str, Any]] = []
    states = [s for s in (main_sop.get("sop_states") or []) if isinstance(s, dict)]
    instructions: List[str] = []

    for st in states:
        sid = str(st.get("state_id") or "")
        inst = str(st.get("instruction") or "").strip()
        instructions.append(inst)
        if len(inst) < 24:
            issues.append(
                {
                    "rule_id": "B002_instruction_min_length",
                    "severity": "info",
                    "state_id": sid,
                    "message": "instruction 较短",
                }
            )

    if len(instructions) >= 2 and len(set(instructions)) < len(instructions):
        issues.append(
            {
                "rule_id": "B001_instruction_distinct",
                "severity": "warning",
                "message": "存在重复 instruction",
            }
        )

    placeholder_count = sum(1 for i in instructions if is_placeholder_instruction(i))
    if placeholder_count > 0:
        issues.append(
            {
                "rule_id": "B005_placeholder_instruction",
                "severity": "warning",
                "message": f"{placeholder_count} 个节点仍使用占位 instruction",
            }
        )

    return {
        "mode": "observe",
        "issues": issues,
        "issues_count": len(issues),
        "placeholder_instruction": GENERIC_PLACEHOLDER_INSTRUCTION,
    }
