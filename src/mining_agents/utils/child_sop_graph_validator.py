"""Validate and patch branch child SOP state graphs."""

from __future__ import annotations

import re
from collections import defaultdict, deque
from typing import Any, Dict, List, Optional, Tuple

from .child_sop_transition_compiler import compile_branch_sop_states
from .child_sop_transition_semantics import (
    patch_branch_intent_fork_targets,
    patch_branch_transition_logic,
    patch_self_loops_and_escalate_edges,
    validate_branch_intent_fork_targets,
    validate_branch_narrative_coherence,
    validate_branch_transition_logic,
)


def _ensure_list(x: Any) -> List[Any]:
    if x is None:
        return []
    if isinstance(x, list):
        return x
    return [x]


def coerce_meta_dict(value: Any) -> Dict[str, Any]:
    """Avoid `(meta or {}).get` when meta is bool from malformed LLM/config."""
    return value if isinstance(value, dict) else {}


def _ordered_state_ids(states: List[dict]) -> List[str]:
    return [
        str(s.get("state_id") or "").strip()
        for s in states
        if isinstance(s, dict) and str(s.get("state_id") or "").strip()
    ]


def _has_fork(states: List[dict]) -> bool:
    for state in states:
        if not isinstance(state, dict) or state.get("is_end_state") is True:
            continue
        transitions = [t for t in _ensure_list(state.get("transitions")) if isinstance(t, dict)]
        if len(transitions) >= 2:
            return True
    return False


def _auto_add_fork(states: List[dict]) -> Tuple[List[dict], bool]:
    """Add escalate transition on a mid non-terminal state when graph is linear only."""
    if not states or _has_fork(states):
        return states, False

    end_id = str(states[-1].get("state_id") or "").strip()
    if not end_id:
        return states, False

    candidates = [s for s in states[:-1] if isinstance(s, dict)]
    if not candidates:
        return states, False

    pick = candidates[min(1, len(candidates) - 1)]
    transitions = [t for t in _ensure_list(pick.get("transitions")) if isinstance(t, dict)]
    if not transitions:
        return states, False

    existing_targets = {str(t.get("target_state_id") or "").strip() for t in transitions}
    if end_id in existing_targets and len(transitions) >= 2:
        return states, False

    new_trans = dict(transitions[0])
    new_trans["target_state_id"] = end_id
    new_trans["condition"] = (
        "用户明确拒绝继续当前方案、要求转人工协助，或表示暂不再处理本分支事项"
    )
    new_trans["edge_kind"] = "escalate"
    pick = dict(pick)
    pick["transitions"] = transitions + [new_trans]

    out: List[dict] = []
    pick_id = str(pick.get("state_id") or "").strip()
    for state in states:
        if isinstance(state, dict) and str(state.get("state_id") or "").strip() == pick_id:
            out.append(pick)
        else:
            out.append(state)
    return out, True


def _reachable_state_ids(states: List[dict]) -> set[str]:
    state_ids = _ordered_state_ids(states)
    if not state_ids:
        return set()
    reachable: set[str] = set()
    dq: deque[str] = deque([state_ids[0]])
    edges: Dict[str, List[str]] = defaultdict(list)
    for state in states:
        if not isinstance(state, dict):
            continue
        sid = str(state.get("state_id") or "").strip()
        for trans in _ensure_list(state.get("transitions")):
            if isinstance(trans, dict):
                tid = str(trans.get("target_state_id") or "").strip()
                if sid and tid:
                    edges[sid].append(tid)
    while dq:
        cur = dq.popleft()
        if cur in reachable:
            continue
        reachable.add(cur)
        for nxt in edges.get(cur, []):
            dq.append(nxt)
    return reachable


def _dedupe_transition_conditions(states: List[dict]) -> Tuple[List[dict], List[str]]:
    """Remove duplicate normalized conditions on the same state (merge keeps first)."""
    patches: List[str] = []
    out: List[dict] = []
    for state in states:
        if not isinstance(state, dict):
            continue
        st = dict(state)
        if st.get("is_end_state") is True:
            out.append(st)
            continue
        transitions = [t for t in _ensure_list(st.get("transitions")) if isinstance(t, dict)]
        if len(transitions) < 2:
            out.append(st)
            continue
        seen: set[str] = set()
        deduped: List[dict] = []
        for trans in transitions:
            cond = str(trans.get("condition") or "").strip()
            norm = re.sub(r"\s+", "", cond.lower())
            if norm and norm in seen:
                continue
            if norm:
                seen.add(norm)
            deduped.append(trans)
        if len(deduped) < len(transitions):
            sid = str(st.get("state_id") or "").strip()
            patches.append(f"dedupe_transition_conditions:{sid}")
            st["transitions"] = deduped
        out.append(st)
    return out, patches


def _patch_unreachable_states(states: List[dict]) -> Tuple[List[dict], List[str]]:
    """Link orphan states via a transition from the nearest reachable predecessor."""
    patches: List[str] = []
    state_list = [dict(s) if isinstance(s, dict) else {} for s in states]
    state_ids = _ordered_state_ids(state_list)
    if len(state_ids) < 2:
        return state_list, patches
    by_id = {
        str(s.get("state_id") or "").strip(): s
        for s in state_list
        if str(s.get("state_id") or "").strip()
    }
    changed = True
    while changed:
        changed = False
        reachable = _reachable_state_ids(state_list)
        for i, sid in enumerate(state_ids):
            if sid in reachable:
                continue
            pred = state_ids[i - 1] if i > 0 else ""
            if not pred or pred not in reachable:
                continue
            pred_state = by_id.get(pred)
            if not isinstance(pred_state, dict) or pred_state.get("is_end_state") is True:
                continue
            transitions = [
                t for t in _ensure_list(pred_state.get("transitions")) if isinstance(t, dict)
            ]
            if any(str(t.get("target_state_id") or "").strip() == sid for t in transitions):
                continue
            name = str(by_id.get(sid, {}).get("state_name") or sid).strip()
            transitions.append(
                {
                    "target_state_id": sid,
                    "condition": f"完成上一处理后进入「{name}」",
                    "edge_kind": "happy",
                }
            )
            pred_state["transitions"] = transitions
            patches.append(f"link_unreachable:{pred}->{sid}")
            changed = True
    return state_list, patches


def validate_branch_sop_states(
    states: List[dict],
    *,
    cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, List[str]]:
    cfg = cfg or {}
    issues: List[str] = []
    if not states:
        return False, ["journey has no sop_states"]

    state_ids = _ordered_state_ids(states)
    if not state_ids:
        return False, ["journey has no valid state_id"]
    state_set = set(state_ids)

    end_states = {
        str(s.get("state_id") or "").strip()
        for s in states
        if isinstance(s, dict) and s.get("is_end_state") is True
    }
    if not end_states:
        issues.append("journey has no end state")

    for state in states:
        if not isinstance(state, dict):
            continue
        sid = str(state.get("state_id") or "").strip()
        if not sid:
            continue
        if state.get("is_end_state") is True:
            transitions = _ensure_list(state.get("transitions"))
            if transitions:
                issues.append(f"end state must not have transitions: {sid}")
            continue

        transitions = [t for t in _ensure_list(state.get("transitions")) if isinstance(t, dict)]
        if not transitions:
            issues.append(f"non-terminal state missing transitions: {sid}")
            continue

        conditions = [str(t.get("condition") or "").strip() for t in transitions]
        normalized = [re.sub(r"\s+", "", c.lower()) for c in conditions if c]
        if len(normalized) != len(set(normalized)):
            issues.append(f"state has duplicate transition conditions: {sid}")

        for trans in transitions:
            target = str(trans.get("target_state_id") or "").strip()
            if target and target not in state_set:
                issues.append(f"transition target not found: {sid} -> {target}")

    if cfg.get("require_fork", True) and not _has_fork(states):
        issues.append("journey has no fork (out-degree>=2 on any non-terminal state)")

    reachable = _reachable_state_ids(states)

    for sid in state_ids:
        if sid not in reachable:
            issues.append(f"unreachable state: {sid}")

    errors = [x for x in issues if not x.startswith("journey has no fork")]
    ok = len(errors) == 0
    return ok, issues


def validate_and_patch_branch_journey(
    journey: Dict[str, Any],
    *,
    cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, List[str], Dict[str, Any]]:
    """Compile transitions, optional auto-fork, validate; return (ok, issues, journey)."""
    cfg = cfg or {}
    out = dict(journey)
    meta: Dict[str, Any] = {
        "schema_version": "1",
        "compiler_applied": False,
        "validator_applied": False,
        "auto_fork_applied": False,
        "patches": [],
    }

    states = [s for s in _ensure_list(out.get("sop_states")) if isinstance(s, dict)]
    if not states:
        return False, ["journey has no sop_states"], out

    compiler_cfg = dict(cfg.get("transition_compiler") or {})
    if cfg.get("transition_compiler_enabled", True):
        states = compile_branch_sop_states(states, cfg=compiler_cfg)
        meta["compiler_applied"] = True
        meta["patches"].append("compile_branch_sop_states")

    if cfg.get("auto_fork", True):
        states, forked = _auto_add_fork(states)
        if forked:
            meta["auto_fork_applied"] = True
            meta["patches"].append("auto_fork")

    states, link_patches = _patch_unreachable_states(states)
    if link_patches:
        meta["patches"].extend(link_patches)

    states, dedupe_patches = _dedupe_transition_conditions(states)
    if dedupe_patches:
        meta["patches"].extend(dedupe_patches)

    states, sem_patches = patch_branch_transition_logic(states)
    if sem_patches:
        meta["patches"].extend(sem_patches)

    states, loop_patches = patch_self_loops_and_escalate_edges(states)
    if loop_patches:
        meta["patches"].extend(loop_patches)

    sk = coerce_meta_dict(out.get("child_sop_generation_meta")).get("skeleton")
    skeleton = sk if isinstance(sk, dict) else None
    states, fork_patches = patch_branch_intent_fork_targets(states, skeleton=skeleton)
    if fork_patches:
        meta["patches"].extend(fork_patches)

    out["sop_states"] = states
    meta["validator_applied"] = True

    ok, issues = validate_branch_sop_states(states, cfg=cfg)
    sem_ok, sem_issues = validate_branch_transition_logic(states)
    fork_ok, fork_issues = validate_branch_intent_fork_targets(states)
    if fork_issues:
        meta["intent_fork_issues"] = fork_issues
    if not fork_ok:
        issues = list(issues) + fork_issues
        ok = ok and fork_ok

    narr_ok, narr_issues = validate_branch_narrative_coherence(states)
    if narr_issues:
        meta["narrative_coherence_issues"] = narr_issues
    if not narr_ok and bool(cfg.get("strict_narrative_coherence", False)):
        issues = list(issues) + narr_issues
        ok = ok and narr_ok
    if sem_issues:
        meta["transition_semantics_issues"] = sem_issues
    if not sem_ok:
        issues = list(issues) + sem_issues
        ok = ok and sem_ok
    meta["issues"] = list(issues)

    rel_map = out.get("relationship_map")
    if isinstance(rel_map, list):
        valid_ids = set(_ordered_state_ids(states))
        cleaned = []
        for item in rel_map:
            if not isinstance(item, dict):
                continue
            row = dict(item)
            rel_ids = [
                str(x).strip()
                for x in _ensure_list(row.get("state_id") or row.get("related_state_ids"))
                if str(x).strip()
            ]
            if "state_id" in row:
                sid = str(row.get("state_id") or "").strip()
                if sid and sid not in valid_ids:
                    meta["patches"].append(f"drop_relationship_map:{sid}")
                    continue
            if "related_state_ids" in row:
                row["related_state_ids"] = [
                    x for x in _ensure_list(row.get("related_state_ids")) if str(x).strip() in valid_ids
                ]
            cleaned.append(row)
        out["relationship_map"] = cleaned

    out["child_sop_generation_meta"] = {
        **coerce_meta_dict(out.get("child_sop_generation_meta")),
        **meta,
    }
    return ok, issues, out


def normalize_edge_sop_states(states: List[dict]) -> List[dict]:
    """Normalize single- or few-state edge journeys."""
    out: List[dict] = []
    for state in states:
        if not isinstance(state, dict):
            continue
        st = dict(state)
        st.setdefault("state_type", "chat")
        name = str(st.get("state_name") or "").strip()
        if not name or name.isdigit():
            st["state_name"] = "边缘场景处理"
        if st.get("is_end_state") is True:
            st["transitions"] = []
            st["return_to_parent"] = st.get("return_to_parent", True)
        out.append(st)
    return out


def validate_edge_sop_states(
    states: List[dict],
    *,
    cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, List[str]]:
    cfg = cfg or {}
    issues: List[str] = []
    if not states:
        return False, ["edge journey has no sop_states"]
    end_states = [s for s in states if isinstance(s, dict) and s.get("is_end_state") is True]
    if not end_states:
        issues.append("edge journey has no end state")
    for state in states:
        if not isinstance(state, dict):
            continue
        sid = str(state.get("state_id") or "").strip()
        if state.get("is_end_state") is True:
            if _ensure_list(state.get("transitions")):
                issues.append(f"edge end state must not have transitions: {sid}")
        elif not cfg.get("allow_multi_state_edge", False):
            issues.append(f"edge non-terminal state not supported in single-state mode: {sid}")
    ok = bool(end_states) and len(issues) == 0
    return ok, issues


def validate_and_patch_edge_journey(
    journey: Dict[str, Any],
    *,
    cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, List[str], Dict[str, Any]]:
    cfg = cfg or {}
    out = dict(journey)
    meta: Dict[str, Any] = {
        "schema_version": "1",
        "journey_type": "edge",
        "validator_applied": True,
        "patches": ["normalize_edge_sop_states"],
    }
    states = normalize_edge_sop_states(
        [s for s in _ensure_list(out.get("sop_states")) if isinstance(s, dict)]
    )
    out["sop_states"] = states
    ok, issues = validate_edge_sop_states(states, cfg=cfg)
    meta["issues"] = list(issues)
    out["child_sop_generation_meta"] = {
        **coerce_meta_dict(out.get("child_sop_generation_meta")),
        **meta,
    }
    return ok, issues, out


def resolve_child_sop_generation_cfg(context: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    raw = (context or {}).get("config") or {}
    sys_cfg = raw.get("system_config") if isinstance(raw.get("system_config"), dict) else raw
    if not isinstance(sys_cfg, dict):
        sys_cfg = {}
    block = sys_cfg.get("child_sop_generation")
    if not isinstance(block, dict):
        block = {}
    gv = block.get("graph_validator") if isinstance(block.get("graph_validator"), dict) else {}
    tc = block.get("transition_compiler") if isinstance(block.get("transition_compiler"), dict) else {}
    dr = block.get("deep_research") if isinstance(block.get("deep_research"), dict) else {}
    pipeline = block.get("pipeline") if isinstance(block.get("pipeline"), dict) else {}
    return {
        "enabled": bool(block.get("enabled", True)),
        "transition_compiler_enabled": bool(tc.get("enabled", True)),
        "transition_compiler": tc,
        "graph_validator": gv,
        "deep_research": dr,
        "pipeline": pipeline,
        "pipeline_enabled": bool(pipeline.get("enabled", False)),
        "require_fork": bool(gv.get("require_fork", True)),
        "auto_fork": bool(gv.get("auto_fork", True)),
        "semantic_fail_closed": bool(gv.get("semantic_fail_closed", False)),
        "keep_legacy_condition": bool(tc.get("keep_legacy_condition", True)),
        "edge_enrich_enabled": bool(pipeline.get("edge_enrich", True)),
        "generate_elements": bool(pipeline.get("generate_elements", True)),
    }
