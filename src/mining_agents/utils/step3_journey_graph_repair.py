"""Step3 锁定拓扑后的受约束补边：只修可达性，不改节点集合。"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from json_repair import repair_json

from .context_signal_catalog import render_mining_prompt
from .logger import logger


def _nid(node: Dict[str, Any]) -> str:
    return str(node.get("node_id") or node.get("state_id") or "").strip()


def _is_terminal(node: Dict[str, Any]) -> bool:
    if node.get("is_end_state") is True:
        return True
    return str(node.get("control_type") or "").strip().lower() in {"terminal", "handoff"}


def _snapshot(nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        sid = _nid(node)
        if not sid:
            continue
        edges = []
        for edge in node.get("transitions") or []:
            if not isinstance(edge, dict):
                continue
            tgt = str(edge.get("target_state_id") or "").strip()
            if not tgt:
                continue
            edges.append(
                {
                    "target_state_id": tgt,
                    "condition": str(edge.get("condition") or "").strip()[:160],
                }
            )
        out.append(
            {
                "node_id": sid,
                "node_name": str(node.get("node_name") or "")[:40],
                "is_end_state": bool(_is_terminal(node)),
                "control_type": str(node.get("control_type") or ""),
                "transitions": edges,
            }
        )
    return out


def apply_constrained_repair_edges(
    refined_sop: Dict[str, Any],
    edges: Any,
) -> Tuple[Dict[str, Any], List[str]]:
    out = dict(refined_sop or {})
    nodes = [dict(n) for n in (out.get("main_sop_nodes") or []) if isinstance(n, dict)]
    by_id = {_nid(n): n for n in nodes if _nid(n)}
    applied: List[str] = []
    if not isinstance(edges, list):
        return out, applied
    for item in edges[:40]:
        if not isinstance(item, dict):
            continue
        src = str(item.get("from_state_id") or item.get("from") or "").strip()
        tgt = str(item.get("to_state_id") or item.get("to") or "").strip()
        cond = str(item.get("condition") or "").strip()
        if not src or not tgt or src == tgt or src not in by_id or tgt not in by_id:
            continue
        if not cond or len(cond) < 4:
            continue
        source = by_id[src]
        if _is_terminal(source):
            continue
        existing = [
            t for t in (source.get("transitions") or []) if isinstance(t, dict)
        ]
        if any(str(t.get("target_state_id") or "").strip() == tgt for t in existing):
            for t in existing:
                if str(t.get("target_state_id") or "").strip() != tgt:
                    continue
                if not str(t.get("condition") or "").strip():
                    t["condition"] = cond[:160]
                    t["source"] = "step3_graph_repair"
                    applied.append(f"fill_condition:{src}->{tgt}")
            source["transitions"] = existing
            continue
        existing.append(
            {
                "target_state_id": tgt,
                "condition": cond[:160],
                "source": "step3_graph_repair",
            }
        )
        source["transitions"] = existing
        applied.append(f"add_edge:{src}->{tgt}")
    out["main_sop_nodes"] = nodes
    return out, applied


async def repair_locked_journey_graph_via_llm(
    refined_sop: Dict[str, Any],
    *,
    agent: Any,
    sop_text: str = "",
    graph_audit: Dict[str, Any] | None = None,
    rework_issues: Optional[List[str]] = None,
    context: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Add missing inbound/outbound edges only. Nodes stay frozen."""
    meta: Dict[str, Any] = {"applied": False, "added": []}
    nodes = [n for n in (refined_sop.get("main_sop_nodes") or []) if isinstance(n, dict)]
    if agent is None or len(nodes) < 2:
        meta["reason"] = "no_agent_or_nodes"
        return refined_sop, meta
    audit = dict(graph_audit or {})
    issues = list(audit.get("issues") or [])
    for item in rework_issues or []:
        text = str(item or "").strip()
        if text:
            issues.append(text)
    if not issues and audit.get("passed") is True:
        meta["reason"] = "graph_already_passed"
        return refined_sop, meta
    prompt = render_mining_prompt(
        "journey/inline_lock_repair_prompt.txt",
        issues_json=json.dumps(issues[:20], ensure_ascii=False),
        graph_json=json.dumps(_snapshot(nodes), ensure_ascii=False, indent=2),
        sop_text=str(sop_text or "")[:5000],
    )
    try:
        raw = await agent.call_llm(prompt, context=context or {})
        parsed = repair_json(str(raw or ""), return_objects=True)
    except Exception as exc:
        meta["reason"] = f"llm_error:{exc}"
        logger.warning("step3 graph repair LLM failed: {}", exc)
        return refined_sop, meta
    edges = parsed.get("edges") if isinstance(parsed, dict) else []
    repaired, added = apply_constrained_repair_edges(refined_sop, edges)
    meta["applied"] = bool(added)
    meta["added"] = added
    meta["reason"] = "ok" if added else "no_valid_edges"
    logger.info("Step3 journey graph repair: applied={} added={}", meta["applied"], added[:12])
    return repaired, meta
