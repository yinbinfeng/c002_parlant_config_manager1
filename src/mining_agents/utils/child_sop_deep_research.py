"""Per-node Deep Research for child branch SOP generation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from json_repair import repair_json

from .business_text_utils import dedupe_business_text
from .logger import logger


def build_child_sop_dr_query(
    *,
    business_desc: str,
    business_scenario: str,
    node_id: str,
    node_name: str,
    node_key_info: str = "",
    node_exit_condition: str = "",
    node_specific_clarification: str = "",
    journey_type: str = "branch",
    scene_description: str = "",
) -> str:
    biz = dedupe_business_text(business_desc, business_scenario)[:200]
    common = (
        f"业务={biz}；主节点={node_id}/{node_name}；"
        f"关键信息={node_key_info[:300] or '无'}；"
        f"澄清摘要={node_specific_clarification[:800] or '无'}。"
    )
    if str(journey_type).strip().lower() == "edge":
        return (
            "请为以下主节点的边缘场景（edge）客服流程做结构化调研，输出 JSON（不要 markdown）：\n"
            f"{common}"
            f"边缘场景描述={scene_description[:400] or '无'}。\n"
            "JSON 字段：edge_purpose, user_signals[], escalation_triggers[], "
            "compliance_phrases[], deescalation_steps[], "
            "trigger_examples[]（用户原话）, must_avoid[]。"
        )
    return (
        "请为以下主节点的二级分支（branch）客服流程做结构化调研，输出 JSON（不要 markdown）：\n"
        f"{common}"
        f"退出条件={node_exit_condition[:200] or '无'}。\n"
        "JSON 字段：branch_purpose, must_cover_scenarios[{name,user_signals,risk}], "
        "common_objections[], minimal_data_slots[], "
        "tool_hints[{name,when}], regulatory_or_policy[], "
        "suggested_fork_points[{after_step,branches[]}]。"
    )


def format_child_sop_dr_snippet(
    raw: str,
    *,
    max_chars: int = 2000,
) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        data = repair_json(text, return_objects=True)
    except Exception:
        data = None
    if isinstance(data, dict):
        return json.dumps(data, ensure_ascii=False, indent=0)[:max_chars]
    return text[:max_chars]


async def fetch_child_sop_deep_research_for_node(
    *,
    orchestrator: Any,
    context: Dict[str, Any],
    business_desc: str,
    business_scenario: str,
    node_id: str,
    node_name: str,
    node_key_info: str = "",
    node_exit_condition: str = "",
    node_specific_clarification: str = "",
    journey_type: str = "branch",
    scene_description: str = "",
    cfg: Optional[Dict[str, Any]] = None,
    audit_output_dir: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Return (snippet, meta). Respects mode: per_node | reuse_step5_global | reuse_step6_global | off."""
    cfg = cfg or {}
    meta: Dict[str, Any] = {
        "dr_used": False,
        "mode": str(cfg.get("mode") or "per_node"),
        "journey_type": journey_type,
    }
    mode = meta["mode"].strip().lower()
    max_chars = int(cfg.get("max_snippet_chars") or 2000)
    jt = str(journey_type or "branch").strip().lower()

    if mode in ("off", "false", "0", "no"):
        return "", meta

    if mode in ("reuse_step6_global", "reuse_step6", "step6"):
        snippet = format_child_sop_dr_snippet(
            str(context.get("step6_deep_research_results") or ""),
            max_chars=max_chars,
        )
        meta["dr_used"] = bool(snippet)
        return snippet, meta

    if mode in ("reuse_step5_global", "reuse", "step5", "reuse_step5"):
        snippet = format_child_sop_dr_snippet(
            str(context.get("step5_deep_research_results") or ""),
            max_chars=max_chars,
        )
        meta["dr_used"] = bool(snippet)
        return snippet, meta

    tool = None
    if orchestrator and hasattr(orchestrator, "get_tool"):
        try:
            if "deep_research" in (orchestrator.list_tools() or []):
                tool = orchestrator.get_tool("deep_research")
        except Exception:
            tool = None

    if tool is None:
        fallback_key = (
            "step6_deep_research_results"
            if jt == "edge" and str(context.get("step6_deep_research_results") or "").strip()
            else "step5_deep_research_results"
        )
        snippet = format_child_sop_dr_snippet(
            str(context.get(fallback_key) or ""),
            max_chars=max_chars,
        )
        meta["dr_used"] = bool(snippet)
        meta["fallback"] = "no_tool"
        return snippet, meta

    query = build_child_sop_dr_query(
        business_desc=business_desc,
        business_scenario=business_scenario,
        node_id=node_id,
        node_name=node_name,
        node_key_info=node_key_info,
        node_exit_condition=node_exit_condition,
        node_specific_clarification=node_specific_clarification,
        journey_type=journey_type,
        scene_description=scene_description,
    )
    try:
        raw = str(
            await tool.search(
                query,
                audit_output_dir=audit_output_dir,
                caller_agent="ChildSOPGeneration",
                query_tag=f"child_sop_dr_{jt}_{node_id}",
            )
        ).strip()
        snippet = format_child_sop_dr_snippet(raw, max_chars=max_chars)
        meta["dr_used"] = bool(snippet)
        if audit_output_dir and snippet:
            try:
                suffix = f"{node_id}_{jt}" if jt == "edge" else node_id
                out = Path(audit_output_dir) / f"{suffix}.json"
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(snippet, encoding="utf-8")
            except Exception as e:
                logger.warning("Child SOP DR audit write failed: %s", e)
        return snippet, meta
    except Exception as e:
        logger.warning("Child SOP per-node deep research failed (%s/%s): %s", node_id, jt, e)
        fallback_key = (
            "step6_deep_research_results"
            if jt == "edge" and str(context.get("step6_deep_research_results") or "").strip()
            else "step5_deep_research_results"
        )
        snippet = format_child_sop_dr_snippet(
            str(context.get(fallback_key) or ""),
            max_chars=max_chars,
        )
        meta["dr_used"] = bool(snippet)
        meta["fallback"] = "exception"
        return snippet, meta
