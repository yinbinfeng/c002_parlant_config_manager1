"""Step6 边缘场景策略（system_config.step6_edge_cases）。"""
from __future__ import annotations

from typing import Any, Dict, Optional


def _sys_cfg_from_context(context: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    raw = (context or {}).get("config") or {}
    if isinstance(raw.get("system_config"), dict):
        return raw["system_config"]
    return raw if isinstance(raw, dict) else {}


def resolve_step6_edge_cfg(context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    sys_cfg = _sys_cfg_from_context(context)
    block = sys_cfg.get("step6_edge_cases")
    if not isinstance(block, dict):
        block = {}
    child_dr = sys_cfg.get("child_sop_generation")
    child_dr_block = child_dr if isinstance(child_dr, dict) else {}
    child_dr_inner = child_dr_block.get("deep_research")
    child_dr_inner = child_dr_inner if isinstance(child_dr_inner, dict) else {}

    def _int(key: str, default: int) -> int:
        try:
            return int(block.get(key, sys_cfg.get(key, default)))
        except (TypeError, ValueError):
            return default

    edge_enrich = block.get("edge_enrich")
    if edge_enrich is None:
        pipeline = child_dr_block.get("pipeline")
        if isinstance(pipeline, dict) and "edge_enrich" in pipeline:
            edge_enrich = pipeline.get("edge_enrich")
        else:
            edge_enrich = True

    return {
        "max_parallel_edge_cases": max(1, _int("max_parallel_edge_cases", 1)),
        "max_edge_cases_per_node": max(1, min(3, _int("max_edge_cases_per_node", 1))),
        "prefer_blueprint_scenarios": bool(block.get("prefer_blueprint_scenarios", True)),
        "skip_scenario_llm_when_no_blueprint_edge": bool(
            block.get("skip_scenario_llm_when_no_blueprint_edge", True)
        ),
        "edge_deep_research_mode": str(
            block.get("edge_deep_research_mode")
            or child_dr_inner.get("mode")
            or "reuse_step6_global"
        ).strip(),
        "edge_enrich": bool(edge_enrich),
        "edge_dr_max_snippet_chars": int(
            block.get("edge_dr_max_snippet_chars")
            or child_dr_inner.get("max_snippet_chars")
            or 1200
        ),
    }
