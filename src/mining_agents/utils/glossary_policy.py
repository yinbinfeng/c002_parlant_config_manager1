"""Glossary generation policy (system_config.glossary)."""
from __future__ import annotations

from typing import Any, Dict, Optional


def resolve_glossary_policy_cfg(context: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    raw = (context or {}).get("config") or {}
    sys_cfg = raw.get("system_config") if isinstance(raw.get("system_config"), dict) else raw
    if not isinstance(sys_cfg, dict):
        sys_cfg = {}
    block = sys_cfg.get("glossary")
    if not isinstance(block, dict):
        block = {}
    branch = block.get("branch_nodes") if isinstance(block.get("branch_nodes"), dict) else {}
    step3_max = block.get("step3_max_terms", 8)
    try:
        step3_max_terms = int(step3_max)
    except (TypeError, ValueError):
        step3_max_terms = 8
    if step3_max_terms < 0:
        step3_max_terms = 0
    return {
        "step3_max_terms": step3_max_terms,
        "branch_generate_glossary": bool(branch.get("generate_glossary", False)),
        "merge_step5_into_master": bool(
            block.get("merge_step5_into_master", branch.get("generate_glossary", False))
        ),
        "emit_step5_per_node_files": bool(
            block.get("emit_step5_per_node_files", branch.get("generate_glossary", False))
        ),
    }


def branch_glossary_enabled(policy: Optional[Dict[str, Any]] = None, *, context: Optional[Dict[str, Any]] = None) -> bool:
    cfg = policy if policy is not None else resolve_glossary_policy_cfg(context)
    return bool(cfg.get("branch_generate_glossary"))


def merge_step5_glossary_into_master(
    policy: Optional[Dict[str, Any]] = None, *, context: Optional[Dict[str, Any]] = None
) -> bool:
    cfg = policy if policy is not None else resolve_glossary_policy_cfg(context)
    return bool(cfg.get("merge_step5_into_master"))


def emit_step5_per_node_glossary_files(
    policy: Optional[Dict[str, Any]] = None, *, context: Optional[Dict[str, Any]] = None
) -> bool:
    cfg = policy if policy is not None else resolve_glossary_policy_cfg(context)
    return bool(cfg.get("emit_step5_per_node_files"))
