#!/usr/bin/env python3
"""Allocate main SOP child journeys with LLM + deterministic guardrails."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Tuple
import json

from json_repair import repair_json
from .logger import logger


def _infer_node_id_from_journey_name(name: str) -> str:
    s = str(name or "").strip().lower()
    if not s:
        return ""
    import re
    m = re.search(r"node_\d{3}", s)
    return m.group(0) if m else ""


def _load_prompt(name: str) -> str:
    p = Path(__file__).resolve().parents[1] / "prompts" / name
    if not p.exists():
        return ""
    try:
        return p.read_text(encoding="utf-8")
    except Exception:
        return ""


def _fallback_allocate(
    node_ids: List[str],
    branch_map: Dict[str, List[str]],
    edge_map: Dict[str, List[str]],
    end_state_id: str = "node_005",
) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    """Deterministic allocator: keep existing mapping, but never attach to end state."""
    b = {k: list(v or []) for k, v in (branch_map or {}).items()}
    e = {k: list(v or []) for k, v in (edge_map or {}).items()}

    end_branches = b.pop(end_state_id, [])
    end_edges = e.pop(end_state_id, [])
    # 强约束：结束节点自产生的 child journey 直接丢弃，不迁移到其他节点。
    end_branches = [j for j in end_branches if _infer_node_id_from_journey_name(j) != end_state_id]
    end_edges = [j for j in end_edges if _infer_node_id_from_journey_name(j) != end_state_id]
    movable = end_branches + end_edges
    if not movable:
        return b, e

    preferred = [x for x in node_ids if x != end_state_id]
    if len(preferred) >= 2:
        preferred = preferred[1:]
    if not preferred:
        return b, e
    target = preferred[0]
    if end_branches:
        b.setdefault(target, [])
        b[target].extend(end_branches)
    if end_edges:
        e.setdefault(target, [])
        e[target].extend(end_edges)
    return b, e


def _validate_allocation(
    *,
    node_ids: List[str],
    candidate: Dict[str, Any],
    all_branches: List[str],
    all_edges: List[str],
    end_state_id: str = "node_005",
) -> Tuple[bool, str]:
    if not isinstance(candidate, dict):
        return False, "allocation payload is not dict"
    alloc = candidate.get("allocations")
    if not isinstance(alloc, list):
        return False, "allocations must be list"

    node_set = set(node_ids)
    branch_set = set(all_branches)
    edge_set = set(all_edges)
    seen_branch = set()
    seen_edge = set()

    for item in alloc:
        if not isinstance(item, dict):
            return False, "allocation item is not dict"
        sid = str(item.get("state_id") or "")
        if sid not in node_set:
            return False, f"unknown state_id: {sid}"
        branches = [str(x) for x in (item.get("branch_journeys") or [])]
        edges = [str(x) for x in (item.get("edge_journeys") or [])]
        if sid == end_state_id and (branches or edges):
            return False, f"{end_state_id} cannot have child journeys"
        for j in branches:
            if j not in branch_set:
                return False, f"unknown branch journey: {j}"
            inferred = _infer_node_id_from_journey_name(j)
            if inferred and inferred in node_set and inferred != sid:
                return False, f"branch journey mapped to wrong state: {j} -> {sid} (expected {inferred})"
            if j in seen_branch:
                return False, f"duplicated branch journey: {j}"
            seen_branch.add(j)
        for j in edges:
            if j not in edge_set:
                return False, f"unknown edge journey: {j}"
            inferred = _infer_node_id_from_journey_name(j)
            if inferred and inferred in node_set and inferred != sid:
                return False, f"edge journey mapped to wrong state: {j} -> {sid} (expected {inferred})"
            if j in seen_edge:
                return False, f"duplicated edge journey: {j}"
            seen_edge.add(j)

    if seen_branch != branch_set:
        return False, "not all branch journeys are allocated"
    if seen_edge != edge_set:
        return False, "not all edge journeys are allocated"
    return True, ""


def finalize_child_journey_maps_for_assembly(
    *,
    node_ids: List[str],
    branch_map: Dict[str, List[str]],
    edge_map: Dict[str, List[str]],
    end_state_id: str = "node_005",
) -> Tuple[Dict[str, List[str]], Dict[str, List[str]], Dict[str, Any]]:
    """Step7 组装模式：信任 Step5/6 的 parent 映射，仅做结构护栏（禁止结束态挂载、按包名纠正错挂）。

    不调用 LLM，不把子 journey 迁移到其他主节点。
    """
    node_set = set(node_ids)
    warnings: List[str] = []

    def _canonical_parent(journey_name: str, declared_parent: str) -> str:
        inferred = _infer_node_id_from_journey_name(journey_name)
        declared = str(declared_parent or "").strip()
        if inferred and inferred in node_set:
            if declared and inferred != declared:
                warnings.append(
                    f"{journey_name}: Step7 map had {declared}, using {inferred} from package name"
                )
            return inferred
        if declared in node_set:
            return declared
        return ""

    def _rebuild(source: Dict[str, List[str]], kind: str) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {}
        seen: set[str] = set()
        for declared_sid, names in (source or {}).items():
            for name in names or []:
                jname = str(name).strip()
                if not jname or jname in seen:
                    continue
                parent = _canonical_parent(jname, str(declared_sid or "").strip())
                if not parent:
                    warnings.append(f"{kind} `{jname}` dropped: no valid parent node")
                    continue
                if parent == end_state_id:
                    warnings.append(
                        f"{kind} `{jname}` dropped: cannot attach to end state {end_state_id}"
                    )
                    continue
                seen.add(jname)
                out.setdefault(parent, []).append(jname)
        return out

    b_map = _rebuild(branch_map, "branch")
    e_map = _rebuild(edge_map, "edge")
    meta: Dict[str, Any] = {
        "mode": "assembly_only",
        "retries": 0,
        "errors": [],
        "warnings": warnings[:30],
    }
    if warnings:
        for w in warnings[:5]:
            logger.warning("Child journey assembly guardrail: %s", w)
    return b_map, e_map, meta


def _alloc_to_maps(alloc: List[Dict[str, Any]]) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    b: Dict[str, List[str]] = {}
    e: Dict[str, List[str]] = {}
    for item in alloc:
        sid = str(item.get("state_id") or "")
        bj = [str(x) for x in (item.get("branch_journeys") or [])]
        ej = [str(x) for x in (item.get("edge_journeys") or [])]
        if bj:
            b[sid] = bj
        if ej:
            e[sid] = ej
    return b, e


async def allocate_child_journeys_with_policy(
    *,
    orchestrator: Any,
    node_ids: List[str],
    branch_map: Dict[str, List[str]],
    edge_map: Dict[str, List[str]],
    business_desc: str,
    business_scenario: str,
    step5_deep_research_snippet: str = "",
    step6_deep_research_snippet: str = "",
    child_journey_blueprint_snippet: str = "",
    enabled: bool = True,
    max_retry: int = 1,
    end_state_id: str = "node_005",
) -> Tuple[Dict[str, List[str]], Dict[str, List[str]], Dict[str, Any]]:
    if not enabled:
        return finalize_child_journey_maps_for_assembly(
            node_ids=node_ids,
            branch_map=branch_map,
            edge_map=edge_map,
            end_state_id=end_state_id,
        )

    all_branches = [j for arr in (branch_map or {}).values() for j in (arr or [])]
    all_edges = [j for arr in (edge_map or {}).values() for j in (arr or [])]
    if not all_branches and not all_edges:
        return branch_map, edge_map, {"mode": "no_child_journeys", "retries": 0, "errors": []}

    sys_prompt = _load_prompt("main_sop_child_allocator_system_prompt.txt")
    user_tpl = _load_prompt("main_sop_child_allocator_user_prompt.txt")
    if not sys_prompt or not user_tpl:
        b, e = _fallback_allocate(node_ids, branch_map, edge_map, end_state_id=end_state_id)
        return b, e, {"mode": "prompt_missing_fallback", "retries": 0, "errors": ["prompt_missing"]}

    errors: List[str] = []
    for attempt in range(max_retry + 1):
        try:
            await orchestrator.initialize_agent(agent_type="CoordinatorAgent", agent_name="MainSOPChildAllocator")
            agent = orchestrator.agents.get("MainSOPChildAllocator")
            if agent is None:
                raise RuntimeError("allocator agent init failed")

            payload = {
                "node_ids": node_ids,
                "end_state_id": end_state_id,
                "branch_map": branch_map,
                "edge_map": edge_map,
                "all_branches": all_branches,
                "all_edges": all_edges,
                "business_desc": business_desc,
                "business_scenario": business_scenario,
                "step5_deep_research_snippet": (step5_deep_research_snippet or "")[:3500],
                "step6_deep_research_snippet": (step6_deep_research_snippet or "")[:3500],
                "child_journey_blueprint_snippet": (child_journey_blueprint_snippet or "")[:3200],
                "errors": errors,
            }
            user_prompt = user_tpl.replace("{allocator_input_json}", json.dumps(payload, ensure_ascii=False, indent=2))
            response = await agent.call_llm(f"{sys_prompt}\n\n{user_prompt}", context={"task": "allocate_main_child_journeys"})
            parsed = repair_json(str(response or ""), return_objects=True)
            ok, reason = _validate_allocation(
                node_ids=node_ids,
                candidate=parsed if isinstance(parsed, dict) else {},
                all_branches=all_branches,
                all_edges=all_edges,
                end_state_id=end_state_id,
            )
            if not ok:
                raise ValueError(reason)
            b_map, e_map = _alloc_to_maps(parsed.get("allocations") or [])
            b_map, e_map = _fallback_allocate(node_ids, b_map, e_map, end_state_id=end_state_id)
            return b_map, e_map, {"mode": "llm", "retries": attempt, "errors": []}
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            logger.warning(f"MainSOPChildAllocator attempt {attempt + 1} failed: {msg}")
            errors = [msg]

    b, e = _fallback_allocate(node_ids, branch_map, edge_map, end_state_id=end_state_id)
    return b, e, {"mode": "fallback", "retries": max_retry + 1, "errors": errors}

