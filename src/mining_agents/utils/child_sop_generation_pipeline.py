"""Multi-phase branch child SOP generation: DR → skeleton LLM → states LLM → compile/validate."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from json_repair import repair_json

from .business_context import scenario_block_markdown
from .language_utils import build_final_sop_language_instruction
from .logger import logger
from .child_journey_activation_builder import finalize_child_journey_with_activation
from .child_sop_instruction_shape import (
    clamp_branch_sop_state_count,
    polish_branch_sop_states,
    resolve_branch_instruction_policy,
)
from .child_sop_graph_validator import (
    coerce_meta_dict,
    resolve_child_sop_generation_cfg,
    validate_and_patch_branch_journey,
    validate_and_patch_edge_journey,
)
from .child_sop_parent_dedup import (
    build_upstream_main_nodes_summary,
    parent_scope_hard_requirements,
    prune_redundant_identity_from_skeleton,
)
from .child_sop_id import build_branch_sop_id, build_branch_sop_id_skipped
from .child_sop_skeleton_title_align import align_branch_skeleton_title_description
from .branch_skeleton_templates import (
    ARCHETYPE_GENERIC,
    build_skeleton_from_archetype,
    infer_branch_archetype,
    resolve_use_archetype_skeleton,
)
from .child_sop_transition_compiler import compile_branch_sop_states, looks_misaligned_branch_state_name
from .child_sop_transition_semantics import (
    _condition_target_score,
    validate_branch_narrative_coherence,
)
from .main_journey_activation_builder import _load_prompt


class ChildSopPipelineError(Exception):
    """Raised when phased pipeline cannot produce a valid branch journey."""


def _ensure_list(x: Any) -> List[Any]:
    if x is None:
        return []
    if isinstance(x, list):
        return x
    return [x]


def format_branch_activation_context(
    *,
    blueprint_entry: Optional[Dict[str, Any]] = None,
    journey: Optional[Dict[str, Any]] = None,
    main_activation_condition: str = "",
) -> str:
    """Format blueprint + journey triggers for branch elements/guideline LLM prompts."""
    lines: List[str] = []
    act = str(main_activation_condition or "").strip()
    if act:
        lines.append(f"- 主流程/branch 激活条件: {act[:600]}")
    bp = blueprint_entry if isinstance(blueprint_entry, dict) else {}
    for i, cond in enumerate(_ensure_list(bp.get("branch_activation_conditions"))[:5], start=1):
        text = str(cond or "").strip()
        if text:
            lines.append(f"- blueprint 激活条件 {i}: {text[:500]}")
    for key, label in (
        ("branch_rationale", "分支设计理由"),
        ("parent_child_relation", "父子关系"),
        ("split_decision_reason", "拆分原因"),
    ):
        val = str(bp.get(key) or "").strip()
        if val:
            lines.append(f"- {label}: {val[:400]}")
    must_not = _ensure_list(bp.get("must_not_cover") or bp.get("forbidden_scenes"))
    for item in must_not[:4]:
        text = str(item or "").strip()
        if text:
            lines.append(f"- 本 branch 不得覆盖的场景: {text[:200]}")
    j = journey if isinstance(journey, dict) else {}
    for item in _ensure_list(j.get("trigger_conditions"))[:3]:
        if isinstance(item, dict):
            text = str(item.get("trigger") or item.get("condition") or "").strip()
        else:
            text = str(item or "").strip()
        if text:
            lines.append(f"- journey trigger: {text[:400]}")
    pj = j.get("parlant_journey") if isinstance(j.get("parlant_journey"), dict) else {}
    for cond in _ensure_list(pj.get("conditions"))[:3]:
        text = str(cond or "").strip()
        if text:
            lines.append(f"- parlant_journey condition: {text[:400]}")
    rel = [r for r in _ensure_list(j.get("relationship_map")) if isinstance(r, dict)]
    for row in rel[:3]:
        if str(row.get("type") or "") == "initiation":
            text = str(row.get("condition") or "").strip()
            if text:
                lines.append(f"- 分支入口条件: {text[:300]}")
    return "\n".join(lines) if lines else "（无显式锚点；请严格依据 node_name 与业务描述推断，勿套用其他节点场景。）"


def format_child_journey_trigger(
    *,
    blueprint_entry: Optional[Dict[str, Any]] = None,
    journey: Optional[Dict[str, Any]] = None,
    main_activation_condition: str = "",
) -> str:
    """Single primary trigger line for branch alignment."""
    bp = blueprint_entry if isinstance(blueprint_entry, dict) else {}
    acts = [str(x).strip() for x in _ensure_list(bp.get("branch_activation_conditions")) if str(x).strip()]
    if acts:
        return acts[0][:800]
    act = str(main_activation_condition or "").strip()
    if act:
        return act[:800]
    j = journey if isinstance(journey, dict) else {}
    for item in _ensure_list(j.get("trigger_conditions"))[:1]:
        if isinstance(item, dict):
            text = str(item.get("trigger") or "").strip()
        else:
            text = str(item or "").strip()
        if text:
            return text[:800]
    pj = j.get("parlant_journey") if isinstance(j.get("parlant_journey"), dict) else {}
    conds = [str(x).strip() for x in _ensure_list(pj.get("conditions")) if str(x).strip()]
    if conds:
        return conds[0][:800]
    return "（见分支激活语义锚点）"


def extract_use_case_script_hints(business_scenario: str, *, max_chars: int = 1200) -> str:
    """Extract Reference script / 参考话术 fragments from useCaseDesc for LLM hints."""
    text = str(business_scenario or "").strip()
    if not text:
        return "（无）"
    hints: List[str] = []
    for m in re.finditer(r"Reference script:\s*([^\.]+(?:\.|$))", text, flags=re.I):
        frag = m.group(1).strip()
        if frag and frag not in hints:
            hints.append(frag[:220])
    if not hints:
        for m in re.finditer(r"参考话术[：:]\s*([^\.。]+[\.。]?)", text):
            frag = m.group(1).strip()
            if frag and frag not in hints:
                hints.append(frag[:220])
    if not hints:
        return text[:max_chars]
    body = "\n".join(f"- {h}" for h in hints[:8])
    return body[:max_chars]


def _safe_id(text: str) -> str:
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "_", str(text or "").strip())
    return s.strip("_") or "id"


def validate_branch_skeleton(
    skeleton: Dict[str, Any],
    *,
    min_states: int = 5,
    max_states: int = 10,
) -> List[str]:
    issues: List[str] = []
    if skeleton.get("need_branch") is False:
        return issues
    states = [s for s in _ensure_list(skeleton.get("states")) if isinstance(s, dict)]
    if not (min_states <= len(states) <= max_states):
        issues.append(f"skeleton state count {len(states)} not in [{min_states},{max_states}]")
    id_set: set[str] = set()
    for i, st in enumerate(states):
        sid = str(st.get("state_id") or "").strip()
        expected = f"branch_state_{i:03d}"
        if sid != expected:
            issues.append(f"expected {expected}, got {sid}")
        id_set.add(sid)
        name = str(st.get("state_name") or "").strip()
        if looks_misaligned_branch_state_name(name, sid):
            issues.append(f"misaligned state_name at {sid}: {name}")
    if states and states[-1].get("is_end_state") is not True:
        issues.append("last state must be is_end_state")
    edges = [e for e in _ensure_list(skeleton.get("edges")) if isinstance(e, dict)]
    out_degree: Dict[str, int] = defaultdict(int)
    for e in edges:
        fr = str(e.get("from") or "").strip()
        to = str(e.get("to") or "").strip()
        if fr not in id_set or to not in id_set:
            issues.append(f"edge references unknown state: {fr}->{to}")
        if fr:
            out_degree[fr] += 1
    if states and max(out_degree.values() or [0]) < 2:
        forks = _ensure_list(skeleton.get("fork_state_ids"))
        if len(forks) < 1:
            issues.append("skeleton has no fork (out-degree>=2)")
    return issues


_ESCALATE_EDGE_KINDS = frozenset({"objection", "escalate", "abort"})


def _normalize_edge_kind(kind: str) -> str:
    k = str(kind or "happy").strip().lower() or "happy"
    return k if k else "happy"


def _is_escalate_kind(kind: str) -> bool:
    k = _normalize_edge_kind(kind)
    return k in _ESCALATE_EDGE_KINDS or k.startswith("cond")


def _intent_explicit_target(ti: dict) -> str:
    return str(ti.get("target_state_id") or ti.get("to") or "").strip()


def _pick_skeleton_edge_for_intent(
    ti: dict,
    edge_list: List[dict],
    used_indices: set[int],
) -> Optional[dict]:
    """将一条 transition_intent 对齐到 skeleton.edges 中尚未使用的外出边。"""
    if not edge_list:
        return None
    kind = _normalize_edge_kind(str(ti.get("edge_kind") or "happy"))
    cond = str(ti.get("condition_draft") or "").strip()
    candidates: List[Tuple[int, dict]] = [
        (idx, edge)
        for idx, edge in enumerate(edge_list)
        if idx not in used_indices and isinstance(edge, dict)
    ]
    if not candidates:
        return None
    same_kind = [
        (idx, edge)
        for idx, edge in candidates
        if _normalize_edge_kind(str(edge.get("edge_kind") or "happy")) == kind
    ]
    pool = same_kind or candidates
    best_idx = -1
    best_edge: Optional[dict] = None
    best_score = -1.0
    for idx, edge in pool:
        hint = str(edge.get("condition_hint") or edge.get("condition") or "").strip()
        score = _condition_target_score(cond, hint) if cond and hint else 0.0
        if score > best_score:
            best_score = score
            best_idx = idx
            best_edge = edge
    if best_edge is None:
        best_idx, best_edge = pool[0]
    if best_idx >= 0:
        used_indices.add(best_idx)
    return best_edge


def _build_transitions_from_intents(
    *,
    intents: List[dict],
    edge_list: List[dict],
    next_linear: str,
    end_id_global: str,
) -> List[dict]:
    """多 intent 时按 skeleton.edges 分配 target，避免全部落到 next_linear。"""
    transitions: List[dict] = []
    used_edge_indices: set[int] = set()

    for ti in intents:
        if not isinstance(ti, dict):
            continue
        kind = _normalize_edge_kind(str(ti.get("edge_kind") or "happy"))
        if _is_escalate_kind(kind):
            to_id = end_id_global
        else:
            to_id = _intent_explicit_target(ti)
            if to_id:
                for idx, edge in enumerate(edge_list):
                    if (
                        idx not in used_edge_indices
                        and isinstance(edge, dict)
                        and str(edge.get("to") or "").strip() == to_id
                    ):
                        used_edge_indices.add(idx)
                        break
            if not to_id:
                picked = _pick_skeleton_edge_for_intent(ti, edge_list, used_edge_indices)
                if picked is not None:
                    to_id = str(picked.get("to") or "").strip()
            if not to_id:
                to_id = next_linear or end_id_global

        cond = str(ti.get("condition_draft") or "").strip() or "已满足离开本状态的条件"
        rec: Dict[str, Any] = {
            "target_state_id": to_id,
            "condition": cond,
            "edge_kind": kind,
        }
        examples = [str(x).strip() for x in _ensure_list(ti.get("examples")) if str(x).strip()]
        if examples:
            rec["condition_examples"] = examples[:4]
        if to_id:
            transitions.append(rec)

    # skeleton 边多于 intent：补上剩余边（拓扑完整性）
    if edge_list and len(used_edge_indices) < len(edge_list):
        for idx, edge in enumerate(edge_list):
            if idx in used_edge_indices or not isinstance(edge, dict):
                continue
            to_id = str(edge.get("to") or "").strip()
            if not to_id:
                continue
            kind = _normalize_edge_kind(str(edge.get("edge_kind") or "happy"))
            cond = str(edge.get("condition_hint") or edge.get("condition") or "").strip()
            if not cond:
                cond = "已满足离开本状态的条件"
            transitions.append(
                {
                    "target_state_id": to_id,
                    "condition": cond,
                    "edge_kind": kind,
                }
            )

    return transitions


def _edges_by_from_state(skeleton: Dict[str, Any]) -> Dict[str, List[dict]]:
    out: Dict[str, List[dict]] = defaultdict(list)
    for edge in _ensure_list(skeleton.get("edges")):
        if isinstance(edge, dict) and str(edge.get("from") or "").strip():
            out[str(edge["from"]).strip()].append(edge)
    return out


def validate_state_details_against_skeleton(
    skeleton: Dict[str, Any],
    state_details: List[Dict[str, Any]],
) -> List[str]:
    """校验每个非结束态：transition_intents 条数须与 skeleton 外出边一致。"""
    issues: List[str] = []
    sk_states = [s for s in _ensure_list(skeleton.get("states")) if isinstance(s, dict)]
    detail_by_id = {
        str(d.get("state_id") or "").strip(): d
        for d in state_details
        if isinstance(d, dict) and str(d.get("state_id") or "").strip()
    }
    edges_by_from = _edges_by_from_state(skeleton)
    for sk in sk_states:
        sid = str(sk.get("state_id") or "").strip()
        if not sid or sk.get("is_end_state") is True:
            det = detail_by_id.get(sid, {})
            intents = _ensure_list(det.get("transition_intents")) if isinstance(det, dict) else []
            if intents:
                issues.append(f"{sid}: end state must have empty transition_intents")
            continue
        edge_n = len(edges_by_from.get(sid, []))
        det = detail_by_id.get(sid, {})
        intents = [
            x for x in _ensure_list(det.get("transition_intents") if isinstance(det, dict) else [])
            if isinstance(x, dict)
        ]
        if edge_n == 0:
            if intents:
                issues.append(f"{sid}: no skeleton edges but {len(intents)} transition_intents")
            continue
        if len(intents) != edge_n:
            issues.append(
                f"{sid}: transition_intents count {len(intents)} != skeleton out-edges {edge_n}"
            )
    return issues


def align_transition_intents_to_skeleton_edges(
    skeleton: Dict[str, Any],
    state_details: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """将 transition_intents 与 skeleton.edges 对齐（条数、edge_kind、target_state_id）。"""
    patches: List[str] = []
    sk_states = [s for s in _ensure_list(skeleton.get("states")) if isinstance(s, dict)]
    detail_by_id = {
        str(d.get("state_id") or "").strip(): dict(d)
        for d in state_details
        if isinstance(d, dict) and str(d.get("state_id") or "").strip()
    }
    edges_by_from = _edges_by_from_state(skeleton)
    out: List[dict] = []

    for sk in sk_states:
        sid = str(sk.get("state_id") or "").strip()
        det = detail_by_id.get(sid, {"state_id": sid})
        det["state_id"] = sid
        if sk.get("is_end_state") is True:
            det["transition_intents"] = []
            out.append(det)
            continue

        edges = [e for e in edges_by_from.get(sid, []) if isinstance(e, dict)]
        intents = [x for x in _ensure_list(det.get("transition_intents")) if isinstance(x, dict)]
        if len(intents) == len(edges):
            out.append(det)
            continue

        patches.append(f"align_intents:{sid}:{len(intents)}->{len(edges)}")
        aligned: List[dict] = []
        for i, edge in enumerate(edges):
            ti = dict(intents[i]) if i < len(intents) else {}
            kind = _normalize_edge_kind(str(ti.get("edge_kind") or edge.get("edge_kind") or "happy"))
            to_id = _intent_explicit_target(ti) or str(edge.get("to") or "").strip()
            cond = str(ti.get("condition_draft") or "").strip()
            if not cond:
                cond = str(edge.get("condition_hint") or edge.get("condition") or "").strip()
            if not cond:
                cond = "已满足离开本状态的条件"
            rec = {
                "edge_kind": kind,
                "condition_draft": cond,
                "target_state_id": to_id,
            }
            examples = [str(x).strip() for x in _ensure_list(ti.get("examples")) if str(x).strip()]
            if examples:
                rec["examples"] = examples[:4]
            aligned.append(rec)
        det["transition_intents"] = aligned
        out.append(det)

    return out, patches


def merge_skeleton_and_state_details(
    skeleton: Dict[str, Any],
    state_details: List[Dict[str, Any]],
) -> List[dict]:
    sk_states = [s for s in _ensure_list(skeleton.get("states")) if isinstance(s, dict)]
    detail_by_id = {
        str(d.get("state_id") or "").strip(): d
        for d in state_details
        if isinstance(d, dict) and str(d.get("state_id") or "").strip()
    }
    edges_by_from = _edges_by_from_state(skeleton)

    intent_map: Dict[Tuple[str, str], dict] = {}
    for detail in state_details:
        if not isinstance(detail, dict):
            continue
        sid = str(detail.get("state_id") or "").strip()
        for ti in _ensure_list(detail.get("transition_intents")):
            if isinstance(ti, dict):
                kind = str(ti.get("edge_kind") or "happy").strip() or "happy"
                intent_map[(sid, kind)] = ti

    compiled: List[dict] = []
    end_id_global = str(sk_states[-1].get("state_id") or "").strip() if sk_states else ""
    for i, sk in enumerate(sk_states):
        sid = str(sk.get("state_id") or "").strip()
        det = detail_by_id.get(sid, {})
        state: Dict[str, Any] = {
            "state_id": sid,
            "state_name": str(sk.get("state_name") or det.get("state_name") or "").strip(),
            "state_type": "chat",
            "instruction": str(det.get("instruction") or "").strip(),
            "bind_guideline_ids": [],
        }
        desc = str(det.get("description") or "").strip()
        role_purpose = str(sk.get("role_purpose") or "").strip()
        state_role = str(sk.get("state_role") or "").strip()
        if state_role:
            state["state_role"] = state_role
        if desc:
            state["description"] = desc
        elif role_purpose:
            state["description"] = role_purpose
        if sk.get("is_end_state") is True:
            state["is_end_state"] = True
            state["return_to_parent"] = sk.get("return_to_parent", True)
            state["transitions"] = []
            compiled.append(state)
            continue
        transitions: List[dict] = []
        edge_list = edges_by_from.get(sid, [])
        intents = [x for x in _ensure_list(det.get("transition_intents")) if isinstance(x, dict)]
        next_linear = ""
        if edge_list:
            next_linear = str(edge_list[0].get("to") or "").strip()
        elif i + 1 < len(sk_states):
            next_linear = str(sk_states[i + 1].get("state_id") or "").strip()
        if len(intents) > 1:
            transitions = _build_transitions_from_intents(
                intents=intents,
                edge_list=edge_list,
                next_linear=next_linear,
                end_id_global=end_id_global,
            )
        elif len(intents) == 1:
            transitions = _build_transitions_from_intents(
                intents=intents,
                edge_list=edge_list,
                next_linear=next_linear,
                end_id_global=end_id_global,
            )
        else:
            for edge in edge_list:
                to_id = str(edge.get("to") or "").strip()
                kind = str(edge.get("edge_kind") or "happy").strip() or "happy"
                ti = intent_map.get((sid, kind), {})
                cond = str(ti.get("condition_draft") or edge.get("condition_hint") or "").strip()
                if not cond:
                    cond = "已满足离开本状态的条件"
                rec = {
                    "target_state_id": to_id,
                    "condition": cond,
                    "edge_kind": kind,
                }
                examples = [str(x).strip() for x in _ensure_list(ti.get("examples")) if str(x).strip()]
                if examples:
                    rec["condition_examples"] = examples[:4]
                transitions.append(rec)
        state["transitions"] = transitions
        compiled.append(state)
    return compile_branch_sop_states(compiled)


def _render_prompt(template: str, mapping: Dict[str, str]) -> str:
    out = template
    for key, val in mapping.items():
        out = out.replace("{" + key + "}", val or "")
    return out


def sanitize_skeleton_edges(skeleton: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """Remove self-loops / duplicate edges; spread fork edges that share the same target."""
    patches: List[str] = []
    out = dict(skeleton)
    states = [s for s in _ensure_list(out.get("states")) if isinstance(s, dict)]
    id_order = [str(s.get("state_id") or "").strip() for s in states if str(s.get("state_id") or "").strip()]
    id_set = set(id_order)
    if not id_set:
        return out, patches

    raw_edges: List[dict] = []
    for e in _ensure_list(out.get("edges")):
        if not isinstance(e, dict):
            continue
        fr = str(e.get("from") or "").strip()
        to = str(e.get("to") or "").strip()
        if not fr or not to or fr not in id_set or to not in id_set:
            continue
        if fr == to:
            patches.append(f"skeleton_drop_self_loop:{fr}")
            continue
        raw_edges.append(dict(e))

    by_from: Dict[str, List[dict]] = defaultdict(list)
    for e in raw_edges:
        by_from[str(e.get("from") or "").strip()].append(e)
    for fr, elist in by_from.items():
        if len(elist) < 2:
            continue
        targets = [str(x.get("to") or "").strip() for x in elist]
        if len(set(targets)) != 1:
            continue
        try:
            start_i = id_order.index(fr)
        except ValueError:
            continue
        alt_targets = [tid for tid in id_order[start_i + 1 :] if tid != fr]
        if len(alt_targets) < 2:
            continue
        for j, edge in enumerate(elist):
            if j == 0:
                continue
            want = alt_targets[min(j, len(alt_targets) - 1)]
            cur = str(edge.get("to") or "").strip()
            if want and want != cur:
                patches.append(f"skeleton_spread_fork:{fr}:{cur}->{want}")
                edge["to"] = want

    cleaned: List[dict] = []
    seen: set[Tuple[str, str]] = set()
    for e in raw_edges:
        fr = str(e.get("from") or "").strip()
        to = str(e.get("to") or "").strip()
        key = (fr, to)
        if key in seen:
            patches.append(f"skeleton_drop_dup:{fr}->{to}")
            continue
        seen.add(key)
        cleaned.append(e)

    out["edges"] = cleaned
    fork_ids = [
        fr
        for fr, elist in by_from.items()
        if len({str(x.get("to") or "").strip() for x in elist}) >= 2 and len(elist) >= 2
    ]
    if fork_ids:
        out["fork_state_ids"] = fork_ids
    return out, patches


def materialize_skeleton_edges(skeleton: Dict[str, Any]) -> Dict[str, Any]:
    """LLM 骨架常缺 edges：按 states 顺序补全线性边，并设置 fork_state_ids 占位。"""
    out = dict(skeleton)
    states = [s for s in _ensure_list(out.get("states")) if isinstance(s, dict)]
    if not states:
        return out
    existing = [e for e in _ensure_list(out.get("edges")) if isinstance(e, dict)]
    if existing:
        return out
    edges: List[dict] = []
    for i in range(len(states) - 1):
        fr = str(states[i].get("state_id") or f"branch_state_{i:03d}").strip()
        to = str(states[i + 1].get("state_id") or f"branch_state_{i + 1:03d}").strip()
        edges.append(
            {
                "from": fr,
                "to": to,
                "edge_kind": "happy",
                "condition_hint": "已满足离开本状态、可进入下一处理步骤的条件",
            }
        )
    out["edges"] = edges
    if not _ensure_list(out.get("fork_state_ids")) and len(states) >= 3:
        mid = str(states[min(2, len(states) - 2)].get("state_id") or "branch_state_002").strip()
        out["fork_state_ids"] = [mid]
    return out


def align_state_details_to_skeleton(
    skeleton: Dict[str, Any],
    state_details: List[dict],
) -> List[dict]:
    """Pad missing state rows so Phase2 count matches skeleton (LLM often truncates)."""
    sk_states = [s for s in _ensure_list(skeleton.get("states")) if isinstance(s, dict)]
    detail_by_id = {
        str(d.get("state_id") or "").strip(): d
        for d in state_details
        if isinstance(d, dict) and str(d.get("state_id") or "").strip()
    }
    aligned: List[dict] = []
    for sk in sk_states:
        sid = str(sk.get("state_id") or "").strip()
        det = detail_by_id.get(sid)
        if det:
            aligned.append(det)
            continue
        name = str(sk.get("state_name") or sid).strip()
        aligned.append(
            {
                "state_id": sid,
                "instruction": f"执行「{name}」相关处理步骤，遵循主节点业务约束。",
                "description": "",
                "transition_intents": [],
            }
        )
    return aligned


async def call_branch_llm(
    *,
    orchestrator: Any,
    system_prompt: str,
    user_prompt: str,
    context: Dict[str, Any],
) -> str:
    await orchestrator.initialize_agent(agent_type="CoordinatorAgent", agent_name="BranchSOPGenerator")
    agent = orchestrator.agents.get("BranchSOPGenerator")
    if not agent:
        raise ChildSopPipelineError("BranchSOPGenerator not available")
    prior_system = getattr(agent, "system_prompt", None)
    try:
        agent.system_prompt = system_prompt
        response = await agent.call_llm(
            prompt=user_prompt,
            context={**context, "child_sop_pipeline": True},
        )
    finally:
        agent.system_prompt = prior_system
    if not response:
        raise ChildSopPipelineError("empty LLM response")
    return str(response).strip()


async def _call_branch_llm(
    *,
    orchestrator: Any,
    system_prompt: str,
    user_prompt: str,
    context: Dict[str, Any],
) -> str:
    return await call_branch_llm(
        orchestrator=orchestrator,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        context=context,
    )


async def generate_child_branch_sop(
    *,
    main_journey_name: str,
    node_id: str,
    node_name: str,
    node_key_info: str = "",
    node_exit_condition: str = "",
    business_desc: str,
    business_scenario: str = "",
    deep_research_snippet: str = "",
    node_clarification: str = "",
    parlant_relation_snippet: str = "",
    blueprint_plan_snippet: str = "",
    blueprint_entry: Optional[Dict[str, Any]] = None,
    hard_requirements_json: str = "[]",
    must_generate_branch: bool = False,
    primary_language: str = "zh-CN",
    supported_languages: Optional[List[str]] = None,
    orchestrator: Any,
    pipeline_context: Optional[Dict[str, Any]] = None,
    activation_cfg: Optional[Dict[str, Any]] = None,
    main_activation_condition: str = "",
    main_activation_examples: Optional[List[str]] = None,
    min_states: int = 5,
    max_states: int = 10,
) -> Dict[str, Any]:
    """Phased branch generation; raises ChildSopPipelineError on hard failure."""
    pipe_ctx = pipeline_context if isinstance(pipeline_context, dict) else {}
    gen_cfg = resolve_child_sop_generation_cfg(pipe_ctx)
    pipeline_cfg = gen_cfg.get("pipeline") if isinstance(gen_cfg.get("pipeline"), dict) else {}
    meta: Dict[str, Any] = {
        "schema_version": "1",
        "pipeline": "child_sop_generation",
        "phases": [],
    }

    lang_instr = build_final_sop_language_instruction(
        primary_language, supported_languages or [primary_language]
    )
    scenario = scenario_block_markdown(business_scenario)
    backbone = pipe_ctx.get("main_sop_backbone") if isinstance(pipe_ctx.get("main_sop_backbone"), dict) else {}
    main_nodes = [n for n in _ensure_list(backbone.get("main_sop_nodes")) if isinstance(n, dict)]
    upstream_summary = build_upstream_main_nodes_summary(main_nodes, node_id)
    main_act = str(main_activation_condition or "").strip()
    main_act_examples = [
        str(x).strip() for x in (main_activation_examples or []) if str(x).strip()
    ]
    common = {
        "business_desc": business_desc[:2000],
        "scenario_block": scenario,
        "node_id": node_id,
        "node_name": node_name,
        "node_key_info": node_key_info or "（无）",
        "node_exit_condition": node_exit_condition or "（无）",
        "upstream_main_summary": upstream_summary,
        "deep_research_snippet": deep_research_snippet or "无",
        "blueprint_snippet": blueprint_plan_snippet or "无",
        "hard_requirements": hard_requirements_json,
        "primary_language": primary_language,
        "language_instruction": lang_instr,
        "min_states": str(min_states),
        "max_states": str(max_states),
        "node_clarification": node_clarification or "无",
        "main_journey_activation_condition": main_act or "（主侧未提供，按业务推断）",
        "main_journey_activation_examples": json.dumps(
            main_act_examples[:4], ensure_ascii=False
        )
        if main_act_examples
        else "[]",
    }

    bp_entry = blueprint_entry if isinstance(blueprint_entry, dict) else {}
    core_intents = [str(x).strip() for x in _ensure_list(bp_entry.get("core_user_intents")) if str(x).strip()][:2]
    branch_complexity = str(bp_entry.get("branch_complexity") or "").strip().lower()
    if branch_complexity not in {"low", "standard"}:
        branch_complexity = "low" if len(core_intents) <= 1 else "standard"
    common["core_user_intents"] = json.dumps(core_intents, ensure_ascii=False) if core_intents else "[]"
    common["branch_complexity"] = branch_complexity
    branch_archetype = infer_branch_archetype(
        node_id=node_id,
        node_name=node_name,
        branch_activation_conditions=_ensure_list(bp_entry.get("branch_activation_conditions")),
        blueprint_entry=bp_entry,
        business_desc=business_desc,
        business_scenario=business_scenario,
    )
    use_archetype_skeleton = resolve_use_archetype_skeleton(
        pipeline_cfg,
        business_desc=business_desc,
        business_scenario=business_scenario,
        branch_archetype=branch_archetype,
    )

    if use_archetype_skeleton:
        skeleton = build_skeleton_from_archetype(
            branch_archetype,
            node_name=node_name,
            parent_state_id=node_id,
        )
        if not _ensure_list(skeleton.get("states")):
            raise ChildSopPipelineError(f"archetype skeleton empty: {branch_archetype}")
        skeleton, pruned_identity = prune_redundant_identity_from_skeleton(
            skeleton,
            main_sop_nodes=main_nodes,
            parent_state_id=node_id,
        )
        meta["phases"].append(
            {
                "name": "skeleton_template",
                "ok": True,
                "branch_archetype": branch_archetype,
            }
        )
        if pruned_identity:
            meta["phases"].append({"name": "parent_dedup_identity", "ok": True})
    else:
        sk_sys = _load_prompt("child_sop_skeleton_system.txt")
        sk_user_t = _load_prompt("child_sop_skeleton_user.txt")
        if not sk_sys or not sk_user_t:
            raise ChildSopPipelineError("skeleton prompts missing")

        sk_user = _render_prompt(sk_user_t, common)
        sk_sys_rendered = _render_prompt(sk_sys, common)

        skeleton_raw = await _call_branch_llm(
            orchestrator=orchestrator,
            system_prompt=sk_sys_rendered,
            user_prompt=sk_user,
            context={"node_id": node_id, "phase": "skeleton"},
        )
        skeleton = repair_json(skeleton_raw, return_objects=True)
        if not isinstance(skeleton, dict):
            raise ChildSopPipelineError("skeleton is not a JSON object")
        skeleton = materialize_skeleton_edges(skeleton)
        skeleton, sk_edge_patches = sanitize_skeleton_edges(skeleton)
        if sk_edge_patches:
            meta["phases"].append({"name": "skeleton_sanitize", "ok": True, "patches": sk_edge_patches[:8]})
        skeleton, pruned_identity = prune_redundant_identity_from_skeleton(
            skeleton,
            main_sop_nodes=main_nodes,
            parent_state_id=node_id,
        )
        meta["phases"].append({"name": "skeleton_llm", "ok": True, "branch_archetype": branch_archetype})
        if pruned_identity:
            meta["phases"].append({"name": "parent_dedup_identity", "ok": True})

    skeleton, title_patches = align_branch_skeleton_title_description(
        skeleton,
        node_name=node_name,
        node_id=node_id,
        main_activation_condition=main_act,
    )
    if title_patches:
        meta["phases"].append(
            {"name": "skeleton_title_align", "ok": True, "patches": title_patches}
        )

    if skeleton.get("need_branch") is False and not must_generate_branch:
        reason = str(skeleton.get("reason") or "pipeline: need_branch=false")
        return {
            "sop_id": build_branch_sop_id_skipped(main_journey_name, node_id),
            "sop_type": "branch",
            "parent_sop_id": f"{main_journey_name}_sop_001",
            "parent_state_id": node_id,
            "sop_title": f"{node_name} - 无需二级分支",
            "sop_description": reason,
            "sop_states": [],
            "skipped_by_model": True,
            "skip_reason": reason,
            "child_sop_generation_meta": meta,
        }

    sk_issues = validate_branch_skeleton(
        skeleton, min_states=min_states, max_states=max_states
    )
    if sk_issues:
        raise ChildSopPipelineError(f"skeleton validation: {'; '.join(sk_issues[:5])}")

    st_sys = _load_prompt("child_sop_states_system.txt")
    st_user_t = _load_prompt("child_sop_states_user.txt")
    if not st_sys or not st_user_t:
        raise ChildSopPipelineError("states prompts missing")

    st_user = _render_prompt(
        st_user_t,
        {
            **common,
            "skeleton_json": json.dumps(
                {
                    "branch_archetype": skeleton.get("branch_archetype") or branch_archetype,
                    "states": skeleton.get("states"),
                    "edges": skeleton.get("edges"),
                    "fork_state_ids": skeleton.get("fork_state_ids"),
                },
                ensure_ascii=False,
            )[:6000],
        },
    )
    expected_count = len(_ensure_list(skeleton.get("states")))
    state_details: List[dict] = []
    max_state_retries = int(pipeline_cfg.get("max_states_llm_retries") or 1)
    for attempt in range(max(1, max_state_retries + 1)):
        states_raw = await _call_branch_llm(
            orchestrator=orchestrator,
            system_prompt=st_sys,
            user_prompt=st_user,
            context={"node_id": node_id, "phase": "states", "attempt": attempt},
        )
        parsed = repair_json(states_raw, return_objects=True)
        if not isinstance(parsed, list):
            if attempt >= max_state_retries:
                raise ChildSopPipelineError("states phase is not a JSON array")
            continue
        state_details = [x for x in parsed if isinstance(x, dict)]
        if len(state_details) == expected_count or attempt >= max_state_retries:
            break
        logger.warning(
            "Child SOP states LLM count mismatch node={}: got {} expected {}, retry",
            node_id,
            len(state_details),
            expected_count,
        )
    if len(state_details) != expected_count:
        logger.warning(
            "Child SOP states LLM align node={}: padding {} -> {}",
            node_id,
            len(state_details),
            expected_count,
        )
        state_details = align_state_details_to_skeleton(skeleton, state_details)
    meta["phases"].append(
        {
            "name": "states_llm",
            "ok": True,
            "count": len(state_details),
            "expected": expected_count,
            "aligned": len(state_details) == expected_count,
        }
    )

    state_details, intent_align_patches = align_transition_intents_to_skeleton_edges(
        skeleton, state_details
    )
    if intent_align_patches:
        meta["phases"].append(
            {
                "name": "align_transition_intents",
                "ok": True,
                "patches": intent_align_patches[:20],
            }
        )
    intent_issues = validate_state_details_against_skeleton(skeleton, state_details)
    if intent_issues:
        strict = bool(pipeline_cfg.get("strict_intent_edge_match", False))
        meta["phases"].append(
            {
                "name": "intent_edge_validation",
                "ok": not strict,
                "issues": intent_issues[:10],
            }
        )
        if strict:
            raise ChildSopPipelineError(
                f"transition_intents vs skeleton edges: {'; '.join(intent_issues[:5])}"
            )
        logger.warning(
            "Child SOP intent/edge mismatch node={}: {}",
            node_id,
            "; ".join(intent_issues[:5]),
        )

    meta["skeleton"] = {
        "branch_archetype": skeleton.get("branch_archetype") or branch_archetype,
        "states": skeleton.get("states"),
        "edges": skeleton.get("edges"),
        "fork_state_ids": skeleton.get("fork_state_ids"),
    }

    sop_states = merge_skeleton_and_state_details(skeleton, state_details)
    if not sop_states:
        raise ChildSopPipelineError("merged sop_states empty")
    instr_policy = resolve_branch_instruction_policy(pipeline_cfg)
    sop_states, instr_patches = polish_branch_sop_states(sop_states, policy=instr_policy)
    if instr_patches:
        meta["phases"].append(
            {
                "name": "parlant_instruction_polish",
                "ok": True,
                "patches": instr_patches[:25],
            }
        )

    sop_states, clamp_notes = clamp_branch_sop_state_count(
        sop_states,
        max_states=max_states,
        min_states=min_states,
    )
    if clamp_notes:
        meta["phases"].append(
            {
                "name": "branch_state_count_clamp",
                "ok": True,
                "notes": clamp_notes[:10],
            }
        )
        logger.warning(
            "Child SOP state count clamped node={}: {}",
            node_id,
            "; ".join(clamp_notes),
        )

    sop_id = build_branch_sop_id(main_journey_name, node_id)
    journey: Dict[str, Any] = {
        "sop_id": sop_id,
        "sop_type": "branch",
        "parent_sop_id": f"{main_journey_name}_sop_001",
        "parent_state_id": node_id,
        "sop_title": str(skeleton.get("sop_title") or f"{node_name} 二级分支 Journey"),
        "sop_description": str(skeleton.get("sop_description") or ""),
        "trigger_conditions": [],
        "timeout": 900,
        "sop_states": sop_states,
        "fallback_source": None,
        "child_sop_generation_meta": meta,
    }

    require_fork = bool(gen_cfg.get("require_fork", True))
    if branch_complexity == "low":
        require_fork = False
    patch_cfg = {
        "transition_compiler_enabled": gen_cfg.get("transition_compiler_enabled", True),
        "transition_compiler": gen_cfg.get("transition_compiler") or {},
        "require_fork": require_fork,
        "auto_fork": gen_cfg.get("auto_fork", True) and branch_complexity != "low",
    }
    narr_ok, narr_issues = validate_branch_narrative_coherence(sop_states)
    if narr_issues:
        meta["phases"].append(
            {
                "name": "narrative_coherence_check",
                "ok": narr_ok,
                "issues": narr_issues[:10],
            }
        )

    graph_ok, graph_issues, journey = validate_and_patch_branch_journey(journey, cfg=patch_cfg)
    meta.update(coerce_meta_dict(journey.get("child_sop_generation_meta")))
    journey["child_sop_generation_meta"] = meta
    if not graph_ok:
        raise ChildSopPipelineError(f"graph validation: {'; '.join(graph_issues[:6])}")

    if gen_cfg.get("generate_elements", True):
        await _attach_branch_elements_via_llm(
            journey=journey,
            orchestrator=orchestrator,
            business_desc=business_desc,
            business_scenario=business_scenario,
            deep_research_snippet=deep_research_snippet,
            node_id=node_id,
            node_name=node_name,
            blueprint_entry=bp_entry,
            parlant_relation_snippet=parlant_relation_snippet or "",
            main_activation_condition=main_act,
        )
        meta["phases"].append({"name": "elements_llm", "ok": True})

    journey_conditions = _ensure_list(skeleton.get("journey_conditions"))
    journey_examples = _ensure_list(skeleton.get("journey_activation_trigger_examples"))
    if main_act:
        journey_conditions = [main_act]
        if main_act_examples:
            journey_examples = main_act_examples
    sop_data = {
        "journey_conditions": journey_conditions,
        "journey_activation_trigger_examples": journey_examples,
    }
    await finalize_child_journey_with_activation(
        journey=journey,
        sop_data=sop_data,
        journey_type="branch",
        orchestrator=orchestrator,
        context=pipe_ctx,
        activation_cfg=activation_cfg or {},
        node_id=node_id,
        node_name=node_name,
        node_key_info=node_key_info,
        business_desc=business_desc,
        business_scenario=business_scenario,
        parent_state_id=node_id,
        parent_state_summary=node_name or node_key_info,
        primary_language=primary_language,
        min_conditions=1,
        prescribed_activation_condition=main_act,
        prescribed_trigger_examples=main_act_examples or None,
    )
    meta["phases"].append({"name": "activation_finalize", "ok": True})
    journey["child_sop_generation_meta"] = meta
    logger.info(
        "Child SOP pipeline OK node={} states={}",
        node_id,
        len(journey.get("sop_states") or []),
    )
    return journey


async def _attach_branch_elements_via_llm(
    *,
    journey: Dict[str, Any],
    orchestrator: Any,
    business_desc: str,
    business_scenario: str,
    deep_research_snippet: str,
    node_id: str,
    node_name: str,
    blueprint_entry: Optional[Dict[str, Any]] = None,
    parlant_relation_snippet: str = "",
    main_activation_condition: str = "",
) -> None:
    sys_p = _load_prompt("child_sop_elements_system.txt")
    user_t = _load_prompt("child_sop_elements_user.txt")
    if not sys_p or not user_t:
        return
    compact_states = json.dumps(
        [
            {
                "state_id": s.get("state_id"),
                "state_name": s.get("state_name"),
                "instruction": (str(s.get("instruction") or ""))[:200],
            }
            for s in _ensure_list(journey.get("sop_states"))[:10]
            if isinstance(s, dict)
        ],
        ensure_ascii=False,
    )[:4000]
    branch_activation_context = format_branch_activation_context(
        blueprint_entry=blueprint_entry,
        journey=journey,
        main_activation_condition=main_activation_condition,
    )
    child_journey_trigger = format_child_journey_trigger(
        blueprint_entry=blueprint_entry,
        journey=journey,
        main_activation_condition=main_activation_condition,
    )
    user = _render_prompt(
        user_t,
        {
            "business_desc": business_desc[:1500],
            "scenario_block": scenario_block_markdown(business_scenario),
            "node_id": node_id,
            "node_name": node_name,
            "deep_research_snippet": deep_research_snippet or "无",
            "sop_states_compact": compact_states,
            "branch_activation_context": branch_activation_context,
            "child_journey_trigger": child_journey_trigger,
            "parlant_relation_snippet": (parlant_relation_snippet or "（无）")[:2800],
            "use_case_script_hints": extract_use_case_script_hints(business_scenario),
        },
    )
    raw = await _call_branch_llm(
        orchestrator=orchestrator,
        system_prompt=sys_p,
        user_prompt=user,
        context={"node_id": node_id, "phase": "elements"},
    )
    data = repair_json(raw, return_objects=True)
    if not isinstance(data, dict):
        return
    from .parlant_element_policy import generate_sop_observations_enabled

    orch_cfg = getattr(orchestrator, "config", None) or {}
    sys_cfg = orch_cfg.get("system_config") if isinstance(orch_cfg, dict) else {}
    element_keys = ["sop_scoped_guidelines", "sop_canned_responses", "relationship_map"]
    if generate_sop_observations_enabled(sys_cfg):
        element_keys.insert(2, "sop_observations")
    for key in element_keys:
        val = data.get(key)
        if isinstance(val, list) and val:
            journey[key] = val


async def enrich_edge_journey_via_llm(
    *,
    journey: Dict[str, Any],
    orchestrator: Any,
    business_desc: str,
    business_scenario: str,
    node_id: str,
    node_name: str,
    scene_description: str,
    deep_research_snippet: str = "",
    node_clarification: str = "",
) -> Dict[str, Any]:
    """Optional LLM pass to refine edge single-state instruction from DR + scenario."""
    sys_p = _load_prompt("child_sop_edge_enrich_system.txt")
    user_t = _load_prompt("child_sop_edge_enrich_user.txt")
    if not sys_p or not user_t:
        return journey
    states = [s for s in _ensure_list(journey.get("sop_states")) if isinstance(s, dict)]
    if not states:
        return journey
    user = _render_prompt(
        user_t,
        {
            "business_desc": business_desc[:1200],
            "scenario_block": scenario_block_markdown(business_scenario),
            "node_id": node_id,
            "node_name": node_name,
            "scene_description": scene_description[:600],
            "deep_research_snippet": deep_research_snippet or "无",
            "node_clarification": node_clarification or "无",
            "current_instruction": str(states[0].get("instruction") or "")[:800],
        },
    )
    try:
        raw = await _call_branch_llm(
            orchestrator=orchestrator,
            system_prompt=sys_p,
            user_prompt=user,
            context={"node_id": node_id, "phase": "edge_enrich"},
        )
        data = repair_json(raw, return_objects=True)
        if isinstance(data, dict):
            instr = str(data.get("instruction") or "").strip()
            desc = str(data.get("description") or "").strip()
            if instr:
                states[0]["instruction"] = instr
            if desc:
                states[0]["description"] = desc
            examples = [str(x).strip() for x in _ensure_list(data.get("exit_condition_examples")) if str(x).strip()]
            if examples:
                states[0]["exit_condition_examples"] = examples[:4]
            journey["sop_states"] = states
            meta = coerce_meta_dict(journey.get("child_sop_generation_meta"))
            journey["child_sop_generation_meta"] = meta
            phases = meta.setdefault("phases", [])
            if isinstance(phases, list):
                phases.append({"name": "edge_enrich_llm", "ok": True})
    except ChildSopPipelineError:
        pass
    return journey


def postprocess_edge_journey_record(
    journey: Dict[str, Any],
    *,
    pipeline_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    gen_cfg = resolve_child_sop_generation_cfg(pipeline_context)
    if not gen_cfg.get("enabled", True):
        return journey
    ok, issues, patched = validate_and_patch_edge_journey(journey, cfg={})
    if not ok:
        logger.warning(
            "Edge journey graph issues %s: %s",
            journey.get("sop_id"),
            "; ".join(issues[:4]),
        )
    return patched
