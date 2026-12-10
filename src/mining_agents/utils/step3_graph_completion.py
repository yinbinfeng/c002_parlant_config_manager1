"""Step3 locked-graph completion: G1 chunked ops, G2 critic, G3 repair.

Nodes are frozen. Allowed ops: add_edge | set_condition | drop_edge.
Every accepted op needs SOP-quote evidence. No business-name hardcoding.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from json_repair import repair_json

from .business_text_utils import is_confirm_gate_name
from .context_signal_catalog import render_mining_prompt
from .journey_quality_config import graph_completion_settings
from .language_utils import english_condition_is_observable, is_english_language
from .logger import logger

_ALLOWED_OPS = frozenset({"add_edge", "set_condition", "drop_edge", "mark_end", "unmark_end"})
_DEFECT_CODES = (
    "MISSING_NEGATIVE_EXIT",
    "POLARITY_MISMATCH",
    "SEQUENCE_FANOUT",
    "SKIP_MANDATORY_GATE",
    "MIXED_SIBLING_CONDITION",
    "ORPHAN_NODE",
    "BLACKBOX_CONDITION",
    "TERMINAL_HAS_OUTBOUND",
    "EXCLUSIVE_AS_SEQUENCE",
    "FALSE_TERMINAL",
    "ENTRY_LOOP",
)
_TRUE_END_NAME_RE = re.compile(
    r"(结束通话|结束对话|挂断|挂机|礼貌结束|礼貌收尾|服务闭环|再见|结果确认与审计|审计留痕)"
)
_SUCCESS_OUTCOME_RE = re.compile(r"(成功|已完成|完成办理|已解决|已办结|success|completed)", re.IGNORECASE)
_OP_ORDER = {
    "unmark_end": 0,
    "drop_edge": 1,
    "set_condition": 2,
    "add_edge": 3,
    "mark_end": 4,
}


def _nid(node: Dict[str, Any]) -> str:
    return str(node.get("node_id") or node.get("state_id") or "").strip()


def _nodes_field(payload: Dict[str, Any]) -> str:
    if isinstance(payload.get("sop_states"), list):
        return "sop_states"
    return "main_sop_nodes"


def _is_true_end_name(node: Dict[str, Any]) -> bool:
    name = str(node.get("node_name") or node.get("state_name") or "")
    return bool(_TRUE_END_NAME_RE.search(name))


def _first_node_id(nodes: Sequence[Dict[str, Any]]) -> str:
    for node in nodes:
        sid = _nid(node)
        if sid:
            return sid
    return ""


def _compact(text: str) -> str:
    return re.sub(r"[\s，,。；;：:、（）()“”\"'‘’]+", "", str(text or "")).lower()


def _is_terminal(node: Dict[str, Any]) -> bool:
    if node.get("is_end_state") is True:
        return True
    return str(node.get("control_type") or "").strip().lower() in {"terminal", "handoff"}


def _node_blob(node: Dict[str, Any]) -> str:
    return " ".join(
        str(node.get(key) or "")
        for key in ("node_name", "state_name", "instruction", "node_key_info", "source_body")
    )


def mark_source_success_terminal(
    journey: Dict[str, Any], source_nodes: Sequence[Dict[str, Any]]
) -> Tuple[Dict[str, Any], List[str]]:
    """Close a unique source-backed success leaf when the source omits an explicit goodbye."""
    out = dict(journey)
    field = _nodes_field(out)
    states = [dict(state) for state in (out.get(field) or []) if isinstance(state, dict)]
    if any(_is_terminal(state) for state in states):
        return journey, []
    leaves = [state for state in states if not state.get("transitions")]
    if len(leaves) != 1:
        return journey, []
    leaf = leaves[0]
    leaf_id = _nid(leaf)
    source = next((node for node in source_nodes if _nid(node) == leaf_id), None)
    if not source or not _SUCCESS_OUTCOME_RE.search(_node_blob(source)):
        return journey, []
    if not _SUCCESS_OUTCOME_RE.search(_node_blob(leaf)):
        return journey, []
    incoming = [
        edge
        for state in states
        for edge in (state.get("transitions") or [])
        if isinstance(edge, dict) and str(edge.get("target_state_id") or "") == leaf_id
    ]
    if not incoming or not any(
        _SUCCESS_OUTCOME_RE.search(str(edge.get("condition") or "")) for edge in incoming
    ):
        return journey, []
    leaf["is_end_state"] = True
    out[field] = states
    return out, [leaf_id]


def _blackbox_re() -> re.Pattern[str]:
    pattern = graph_completion_settings().get("blackbox_condition_pattern") or ""
    try:
        return re.compile(str(pattern), re.IGNORECASE)
    except re.error:
        return re.compile(r"^(进入下一阶段|安全收尾|礼貌收尾|已完成处理)$")


def _is_blackbox_condition(condition: str) -> bool:
    text = str(condition or "").strip()
    if not text:
        return True
    compact = _compact(text)
    if compact in {
        "进入下一阶段",
        "安全收尾",
        "礼貌收尾",
        "已完成处理",
        "如果是",
        "若是",
        "如果否",
        "若否",
        "否则",
        "本节点处理完成",
        "本节点业务目标完成",
    }:
        return True
    if re.search(r"(?:进入|返回|回到|跳转到)(?:节点|第?\d|后续|下一)", text):
        return True
    return bool(_blackbox_re().fullmatch(text))


def _evidence_grounded(evidence: str, sop_text: str, nodes: Sequence[Dict[str, Any]]) -> bool:
    return bool(_normalize_grounded_evidence(evidence, sop_text, nodes))


def _normalize_grounded_evidence(
    evidence: str,
    sop_text: str,
    nodes: Sequence[Dict[str, Any]],
) -> str:
    """Return a source-backed quote after harmless model formatting drift.

    The model often prefixes quotes with labels or joins two real fragments
    using an ellipsis.  We accept only a contiguous fragment that can be found
    in the supplied SOP or a source-backed node; no semantic guessing occurs.
    """

    raw = str(evidence or "").strip()
    raw = re.sub(
        r"^(?:SOP\s*)?(?:原文|证据|来源)(?:\s+\d+(?:\.\d+)*)?\s*[：:]?\s*",
        "",
        raw,
        flags=re.I,
    )
    candidates = [raw]
    candidates.extend(
        part.strip(" \t\r\n，,。；;：:、|/“”\"'‘’")
        for part in re.split(r"(?:\.{3,}|…+|；|;|\||/)", raw)
    )
    candidates = sorted(
        {candidate for candidate in candidates if len(_compact(candidate)) >= 4},
        key=lambda value: len(_compact(value)),
        reverse=True,
    )
    sources = [str(sop_text or "")]
    sources.extend(
        str(node.get(key) or "")
        for node in nodes
        if isinstance(node, dict)
        for key in ("source_body", "node_key_info", "instruction", "node_name", "state_name")
        if str(node.get(key) or "").strip()
    )
    for candidate in candidates:
        compact_candidate = _compact(candidate)
        for source in sources:
            if compact_candidate in _compact(source):
                return candidate[:200]
    # Preserve the strict source contract while tolerating explanatory words
    # around a real quote: accept only a sufficiently long contiguous span
    # that exists in both the proposed evidence and a trusted source.
    compact_sources = [_compact(source) for source in sources]
    for candidate in candidates:
        compact_candidate = _compact(candidate)
        upper = min(len(compact_candidate), 80)
        for width in range(upper, 5, -1):
            for start in range(0, len(compact_candidate) - width + 1):
                fragment = compact_candidate[start : start + width]
                if any(fragment in source for source in compact_sources):
                    return fragment[:200]
    return ""


def _snapshot(nodes: Sequence[Dict[str, Any]], *, member_ids: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        sid = _nid(node)
        if not sid:
            continue
        if member_ids is not None and sid not in member_ids:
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
                "node_name": str(node.get("node_name") or node.get("state_name") or "")[:48],
                "parent_node_id": str(node.get("parent_node_id") or ""),
                "child_relation": str(node.get("child_relation") or ""),
                "is_end_state": bool(_is_terminal(node)),
                "instruction": str(node.get("instruction") or node.get("node_key_info") or "")[:240],
                "transitions": edges,
            }
        )
    return out


def _children_map(nodes: Sequence[Dict[str, Any]]) -> Dict[str, List[str]]:
    id_set = {_nid(node) for node in nodes if _nid(node)}
    by_parent: Dict[str, List[str]] = {}
    for node in nodes:
        cid = _nid(node)
        pid = str(node.get("parent_node_id") or "").strip()
        if not cid or not pid or pid not in id_set:
            continue
        by_parent.setdefault(pid, []).append(cid)
    return by_parent


def parent_chunks(nodes: Sequence[Dict[str, Any]], *, max_chunks: int = 8) -> List[List[str]]:
    """Chunk by numbered parent. Named-flat / no-parent graphs become one whole-graph chunk."""
    items = [node for node in nodes if isinstance(node, dict) and _nid(node)]
    children = _children_map(items)
    chunks: List[List[str]] = []
    seen: Set[str] = set()
    ranked = sorted(children.items(), key=lambda item: -len(item[1]))
    for parent_id, kids in ranked:
        member = [parent_id, *kids]
        key = "|".join(member)
        if key in seen:
            continue
        seen.add(key)
        chunks.append(member)
        if len(chunks) >= max_chunks:
            break
    if chunks:
        return chunks
    ids = [_nid(node) for node in items]
    return [ids] if ids else []


def validate_graph_ops(
    ops: Any,
    *,
    nodes: Sequence[Dict[str, Any]],
    sop_text: str,
    require_evidence: bool = True,
    primary_language: str = "zh-CN",
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Return (accepted_ops, reject_reasons). Never invents nodes."""
    items = [node for node in nodes if isinstance(node, dict)]
    by_id = {_nid(node): node for node in items if _nid(node)}
    children = _children_map(items)
    accepted: List[Dict[str, Any]] = []
    rejected: List[str] = []
    if not isinstance(ops, list):
        return accepted, ["ops_not_list"]
    planned_adds: Dict[str, Set[str]] = {}
    planned_drops: Set[Tuple[str, str]] = set()
    for item in ops:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("op") or item.get("action") or "").strip().lower()
        src = str(item.get("from_state_id") or item.get("from") or "").strip()
        tgt = str(item.get("to_state_id") or item.get("to") or "").strip()
        if kind == "add_edge" and src and tgt:
            planned_adds.setdefault(src, set()).add(tgt)
        elif kind == "drop_edge" and src and tgt:
            planned_drops.add((src, tgt))
    sequence_rewrite_sources: Set[str] = set()
    for source_id, targets in planned_adds.items():
        source = by_id.get(source_id) or {}
        kids = set(children.get(source_id) or [])
        if str(source.get("child_relation") or "") != "sequence":
            continue
        sibling_targets = targets & kids
        drops_sibling_chain = any(src in kids and tgt in kids for src, tgt in planned_drops)
        if len(sibling_targets) >= 2 and drops_sibling_chain:
            sequence_rewrite_sources.add(source_id)
    unmark_ids = {
        str(item.get("from_state_id") or item.get("from") or "").strip()
        for item in ops
        if isinstance(item, dict)
        and str(item.get("op") or item.get("action") or "").strip().lower() == "unmark_end"
    }
    for raw in ops[:40]:
        if not isinstance(raw, dict):
            rejected.append("op_not_object")
            continue
        kind = str(raw.get("op") or raw.get("action") or "").strip().lower()
        src = str(raw.get("from_state_id") or raw.get("from") or "").strip()
        tgt = str(raw.get("to_state_id") or raw.get("to") or "").strip()
        cond = str(raw.get("condition") or "").strip()
        evidence = str(raw.get("evidence") or raw.get("quote") or "").strip()
        if kind not in _ALLOWED_OPS:
            rejected.append(f"forbidden_op:{kind or 'empty'}")
            continue
        if kind in {"mark_end", "unmark_end"}:
            if src not in by_id:
                rejected.append(f"unknown_endpoint:{kind}:{src}")
                continue
            grounded_evidence = _normalize_grounded_evidence(evidence, sop_text, items)
            if require_evidence and not grounded_evidence:
                rejected.append(f"ungrounded_evidence:{kind}:{src}")
                continue
            if (
                kind == "unmark_end"
                and _is_true_end_name(by_id[src])
                and not (children.get(src) or [])
            ):
                rejected.append(f"cannot_unmark_true_end:{src}")
                continue
            if kind == "mark_end" and (children.get(src) or []):
                rejected.append(f"cannot_mark_container_as_end:{src}")
                continue
            if kind == "mark_end" and is_confirm_gate_name(
                str(by_id[src].get("node_name") or by_id[src].get("state_name") or "")
            ):
                rejected.append(f"cannot_mark_confirm_as_end:{src}")
                continue
            accepted.append(
                {
                    "op": kind,
                    "from_state_id": src,
                    "to_state_id": "",
                    "condition": "",
                    "evidence": (grounded_evidence or evidence)[:200],
                }
            )
            continue
        if src not in by_id or tgt not in by_id or src == tgt:
            rejected.append(f"unknown_endpoint:{kind}:{src}->{tgt}")
            continue
        source = by_id[src]
        if _is_terminal(source) and kind != "drop_edge" and src not in unmark_ids:
            rejected.append(f"terminal_outbound:{src}->{tgt}")
            continue
        entry_id = _first_node_id(items)
        if (
            kind == "add_edge"
            and entry_id
            and tgt == entry_id
            and src != entry_id
            and not re.search(r"(回到|返回|重新定位|重新选择|重新分类)", cond)
        ):
            rejected.append(f"ENTRY_LOOP:{src}->{tgt}")
            continue
        grounded_evidence = _normalize_grounded_evidence(evidence, sop_text, items)
        if require_evidence and not grounded_evidence:
            rejected.append(f"ungrounded_evidence:{kind}:{src}->{tgt}")
            continue
        existing = [
            str(edge.get("target_state_id") or "").strip()
            for edge in (source.get("transitions") or [])
            if isinstance(edge, dict)
        ]
        if kind == "add_edge":
            if not cond or len(cond) < 4 or _is_blackbox_condition(cond):
                rejected.append(f"blackbox_or_empty:{src}->{tgt}")
                continue
            if is_english_language(primary_language) and not english_condition_is_observable(cond):
                rejected.append(f"invalid_target_language_condition:{src}->{tgt}")
                continue
            relation = str(source.get("child_relation") or "")
            kids = children.get(src) or []
            if (
                relation == "sequence"
                and tgt in kids
                and kids
                and tgt != kids[0]
                and src not in sequence_rewrite_sources
            ):
                rejected.append(f"SEQUENCE_FANOUT:{src}->{tgt}")
                continue
            accepted.append(
                {
                    "op": "add_edge",
                    "from_state_id": src,
                    "to_state_id": tgt,
                    "condition": cond[:160],
                    "evidence": (grounded_evidence or evidence)[:200],
                }
            )
        elif kind == "set_condition":
            if tgt not in existing:
                rejected.append(f"set_missing_edge:{src}->{tgt}")
                continue
            if not cond or len(cond) < 4 or _is_blackbox_condition(cond):
                rejected.append(f"blackbox_or_empty:{src}->{tgt}")
                continue
            if is_english_language(primary_language) and not english_condition_is_observable(cond):
                rejected.append(f"invalid_target_language_condition:{src}->{tgt}")
                continue
            accepted.append(
                {
                    "op": "set_condition",
                    "from_state_id": src,
                    "to_state_id": tgt,
                    "condition": cond[:160],
                    "evidence": (grounded_evidence or evidence)[:200],
                }
            )
        else:
            if tgt not in existing:
                rejected.append(f"drop_missing_edge:{src}->{tgt}")
                continue
            existing_edge = next(
                (
                    edge
                    for edge in (source.get("transitions") or [])
                    if isinstance(edge, dict)
                    and str(edge.get("target_state_id") or "") == tgt
                ),
                {},
            )
            edge_source = str(existing_edge.get("source") or "")
            if edge_source.startswith("source_contract") or edge_source in {
                "semantic_explicit_reference",
                "source_completion_explicit_next",
            }:
                rejected.append(f"drop_source_backed_edge:{src}->{tgt}")
                continue
            replaced_in_batch = bool(planned_adds.get(src))
            removed_for_exclusive_rewrite = any(
                src in set(children.get(parent_id) or [])
                and tgt in set(children.get(parent_id) or [])
                for parent_id in sequence_rewrite_sources
            )
            if (
                len([item for item in existing if item]) <= 1
                and not _is_terminal(source)
                and not replaced_in_batch
                and not removed_for_exclusive_rewrite
            ):
                rejected.append(f"drop_last_outbound:{src}->{tgt}")
                continue
            accepted.append(
                {
                    "op": "drop_edge",
                    "from_state_id": src,
                    "to_state_id": tgt,
                    "condition": "",
                    "evidence": (grounded_evidence or evidence)[:200],
                }
            )
    return accepted, rejected


def demote_container_parent_terminals(
    refined_sop: Dict[str, Any],
    *,
    restore_missing_edges: bool = True,
) -> Tuple[Dict[str, Any], List[str]]:
    """Parents with numbered children are containers, not terminals.

    Children keep terminal semantics. Missing parent→child edges are restored.
    Sequence parents only restore the first child.
    """
    out = dict(refined_sop or {})
    field = _nodes_field(out)
    nodes = [dict(node) for node in (out.get(field) or []) if isinstance(node, dict)]
    children = _children_map(nodes)
    by_id = {_nid(node): node for node in nodes if _nid(node)}
    demoted: List[str] = []
    for parent_id, kids in children.items():
        parent = by_id.get(parent_id)
        if parent is None or not kids:
            continue
        was_terminal = _is_terminal(parent)
        if was_terminal:
            parent["is_end_state"] = False
            if str(parent.get("control_type") or "").strip().lower() in {"terminal", "handoff"}:
                parent["control_type"] = ""
            demoted.append(parent_id)
        relation = str(parent.get("child_relation") or "branch")
        restore_kids = (
            kids[:1] if relation == "sequence" else kids
        ) if restore_missing_edges else []
        edges = [
            dict(edge)
            for edge in (parent.get("transitions") or [])
            if isinstance(edge, dict) and str(edge.get("target_state_id") or "").strip()
        ]
        existing = {str(edge.get("target_state_id") or "").strip() for edge in edges}
        for kid in restore_kids:
            if not kid or kid not in by_id or kid in existing:
                continue
            child = by_id[kid]
            name = str(child.get("node_name") or child.get("state_name") or kid)
            edges.append(
                {
                    "target_state_id": kid,
                    "condition": f"进入「{name}」",
                    "source": "container_parent_restore",
                }
            )
            existing.add(kid)
        parent["transitions"] = edges
    out[field] = nodes
    return out, demoted


def enforce_terminal_no_outbound(
    refined_sop: Dict[str, Any],
    *,
    restore_container_edges: bool = True,
) -> Tuple[Dict[str, Any], List[str]]:
    """L0 last write: containers are not terminals; remaining terminals have no outbound."""
    out, _demoted = demote_container_parent_terminals(
        refined_sop,
        restore_missing_edges=restore_container_edges,
    )
    field = _nodes_field(out)
    nodes = [dict(node) for node in (out.get(field) or []) if isinstance(node, dict)]
    children = _children_map(nodes)
    stripped: List[str] = []
    for node in nodes:
        if children.get(_nid(node)):
            continue
        if not _is_terminal(node):
            continue
        edges = [
            edge
            for edge in (node.get("transitions") or [])
            if isinstance(edge, dict) and str(edge.get("target_state_id") or "").strip()
        ]
        if edges:
            stripped.append(_nid(node))
        node["transitions"] = []
    out[field] = nodes
    return out, stripped


def apply_graph_ops(
    refined_sop: Dict[str, Any],
    ops: Sequence[Dict[str, Any]],
) -> Tuple[Dict[str, Any], List[str]]:
    out = dict(refined_sop or {})
    field = _nodes_field(out)
    nodes = [dict(node) for node in (out.get(field) or []) if isinstance(node, dict)]
    by_id = {_nid(node): node for node in nodes if _nid(node)}
    applied: List[str] = []
    ordered = sorted(
        [op for op in ops if isinstance(op, dict)],
        key=lambda item: _OP_ORDER.get(str(item.get("op") or ""), 9),
    )
    for op in ordered:
        kind = str(op.get("op") or "")
        src = str(op.get("from_state_id") or "")
        tgt = str(op.get("to_state_id") or "")
        cond = str(op.get("condition") or "").strip()
        source = by_id.get(src)
        if source is None:
            continue
        if kind == "unmark_end":
            if source.get("is_end_state") is True:
                source["is_end_state"] = False
                source["_graph_completion_terminal_override"] = False
                applied.append(f"unmark_end:{src}")
            continue
        if kind == "mark_end":
            source["is_end_state"] = True
            source["transitions"] = []
            source["_graph_completion_terminal_override"] = True
            applied.append(f"mark_end:{src}")
            continue
        edges = [
            dict(edge)
            for edge in (source.get("transitions") or [])
            if isinstance(edge, dict)
        ]
        if kind == "add_edge":
            dropped = {
                str(item)
                for item in (source.get("_graph_completion_dropped_targets") or [])
                if str(item)
            }
            if tgt in dropped:
                dropped.remove(tgt)
                source["_graph_completion_dropped_targets"] = sorted(dropped)
            if any(str(edge.get("target_state_id") or "") == tgt for edge in edges):
                for edge in edges:
                    if str(edge.get("target_state_id") or "") != tgt:
                        continue
                    if cond and (not str(edge.get("condition") or "").strip() or _is_blackbox_condition(str(edge.get("condition") or ""))):
                        edge["condition"] = cond[:160]
                        edge["source"] = "step3_graph_completion"
                        applied.append(f"fill_condition:{src}->{tgt}")
                source["transitions"] = edges
                continue
            edges.append(
                {
                    "target_state_id": tgt,
                    "condition": cond[:160],
                    "source": "step3_graph_completion",
                }
            )
            source["transitions"] = edges
            applied.append(f"add_edge:{src}->{tgt}")
        elif kind == "set_condition":
            changed = False
            for edge in edges:
                if str(edge.get("target_state_id") or "") != tgt:
                    continue
                edge["condition"] = cond[:160]
                edge["source"] = "step3_graph_completion"
                changed = True
            if changed:
                source["transitions"] = edges
                applied.append(f"set_condition:{src}->{tgt}")
        elif kind == "drop_edge":
            kept = [
                edge
                for edge in edges
                if str(edge.get("target_state_id") or "") != tgt
            ]
            if len(kept) != len(edges):
                source["transitions"] = kept
                dropped = {
                    str(item)
                    for item in (source.get("_graph_completion_dropped_targets") or [])
                    if str(item)
                }
                dropped.add(tgt)
                source["_graph_completion_dropped_targets"] = sorted(dropped)
                applied.append(f"drop_edge:{src}->{tgt}")
    out[field] = nodes
    return out, applied


def graph_health_snapshot(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Return deterministic structural health used by transactional graph repair."""
    field = _nodes_field(payload)
    nodes = [node for node in (payload.get(field) or []) if isinstance(node, dict)]
    ids = [_nid(node) for node in nodes if _nid(node)]
    id_set = set(ids)
    adjacency: Dict[str, List[str]] = {sid: [] for sid in ids}
    dangling: List[str] = []
    terminal_outbound: List[str] = []
    dead_ends: List[str] = []
    normalized_names: Dict[str, List[str]] = {}
    for node in nodes:
        sid = _nid(node)
        if not sid:
            continue
        name = _compact(str(node.get("node_name") or node.get("state_name") or ""))
        if name:
            normalized_names.setdefault(name, []).append(sid)
        for edge in node.get("transitions") or []:
            if not isinstance(edge, dict):
                continue
            target = str(edge.get("target_state_id") or "").strip()
            if not target:
                continue
            if target not in id_set:
                dangling.append(f"{sid}->{target}")
                continue
            adjacency[sid].append(target)
        if _is_terminal(node) and adjacency[sid]:
            terminal_outbound.append(sid)
        if not _is_terminal(node) and not adjacency[sid] and sid != (ids[0] if ids else ""):
            dead_ends.append(sid)

    reachable: Set[str] = set()
    stack = [ids[0]] if ids else []
    while stack:
        current = stack.pop()
        if current in reachable:
            continue
        reachable.add(current)
        stack.extend(adjacency.get(current) or [])
    unreachable = [sid for sid in ids if sid not in reachable]
    duplicate_ids = sorted({sid for sid in ids if ids.count(sid) > 1})
    duplicate_names = sorted(
        name for name, members in normalized_names.items() if len(members) > 1
    )
    counts = {
        "unreachable": len(unreachable),
        "dangling": len(dangling),
        "terminal_outbound": len(terminal_outbound),
        "dead_ends": len(dead_ends),
        "duplicate_ids": len(duplicate_ids),
        "duplicate_names": len(duplicate_names),
    }
    return {
        "node_count": len(ids),
        "reachable_count": len(reachable),
        "unreachable_ids": unreachable,
        "dangling_edges": dangling,
        "terminal_outbound_ids": terminal_outbound,
        "dead_end_ids": dead_ends,
        "duplicate_ids": duplicate_ids,
        "duplicate_names": duplicate_names,
        "counts": counts,
        "issue_count": sum(counts.values()),
        "passed": not any(counts.values()),
    }


def apply_graph_ops_transactionally(
    payload: Dict[str, Any],
    ops: Sequence[Dict[str, Any]],
) -> Tuple[Dict[str, Any], List[str], Dict[str, Any]]:
    """Apply one LLM repair batch only when no structural metric regresses."""
    baseline, baseline_stripped = enforce_terminal_no_outbound(payload)
    before = graph_health_snapshot(baseline)
    candidate, applied = apply_graph_ops(baseline, ops)
    field = _nodes_field(candidate)
    candidate_nodes = [
        node for node in (candidate.get(field) or []) if isinstance(node, dict)
    ]
    baseline_nodes = [
        node
        for node in (baseline.get(_nodes_field(baseline)) or [])
        if isinstance(node, dict)
    ]
    baseline_children = _children_map(baseline_nodes)
    planned_adds: Dict[str, Set[str]] = {}
    planned_drops: Set[Tuple[str, str]] = set()
    for op in ops:
        if not isinstance(op, dict):
            continue
        kind = str(op.get("op") or "").strip().lower()
        src = str(op.get("from_state_id") or "").strip()
        tgt = str(op.get("to_state_id") or "").strip()
        if kind == "add_edge" and src and tgt:
            planned_adds.setdefault(src, set()).add(tgt)
        elif kind == "drop_edge" and src and tgt:
            planned_drops.add((src, tgt))
    for node in candidate_nodes:
        source_id = _nid(node)
        kids = set(baseline_children.get(source_id) or [])
        if str(node.get("child_relation") or "") != "sequence" or not kids:
            continue
        sibling_targets = planned_adds.get(source_id, set()) & kids
        drops_sibling_chain = any(src in kids and tgt in kids for src, tgt in planned_drops)
        if len(sibling_targets) >= 2 and drops_sibling_chain:
            node["child_relation"] = "exclusive"
            applied.append(f"set_child_relation:{source_id}->exclusive")
    candidate[field] = candidate_nodes
    # The repair batch may deliberately remove a direct parent->child shortcut
    # while keeping that child reachable through a mandatory sibling. Do not
    # recreate such an edge before evaluating the transaction.
    candidate, candidate_stripped = enforce_terminal_no_outbound(
        candidate,
        restore_container_edges=False,
    )
    after = graph_health_snapshot(candidate)
    before_counts = before.get("counts") or {}
    after_counts = after.get("counts") or {}
    regressed = [
        key
        for key in before_counts
        if int(after_counts.get(key, 0)) > int(before_counts.get(key, 0))
    ]
    node_count_changed = before.get("node_count") != after.get("node_count")
    rolled_back = bool(regressed or node_count_changed)
    meta = {
        "before_health": before,
        "candidate_health": after,
        "regressed_metrics": regressed,
        "node_count_changed": node_count_changed,
        "rolled_back": rolled_back,
        "baseline_terminal_stripped": baseline_stripped,
        "candidate_terminal_stripped": candidate_stripped,
    }
    if rolled_back:
        return baseline, [], meta
    return candidate, applied, meta


def _parse_ops(raw: Any) -> List[Dict[str, Any]]:
    parsed = raw
    if isinstance(raw, str):
        parsed = repair_json(raw, return_objects=True)
    if isinstance(parsed, dict):
        ops = parsed.get("ops") or parsed.get("edges") or parsed.get("repairs") or []
        return ops if isinstance(ops, list) else []
    return parsed if isinstance(parsed, list) else []


def _parse_defects(raw: Any) -> List[Dict[str, Any]]:
    parsed = raw
    if isinstance(raw, str):
        parsed = repair_json(raw, return_objects=True)
    items = parsed.get("defects") if isinstance(parsed, dict) else parsed
    if not isinstance(items, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "").strip().upper()
        if code not in _DEFECT_CODES:
            continue
        from_state_id = str(
            item.get("from_state_id")
            or item.get("source_node_id")
            or item.get("source_state_id")
            or item.get("node_id")
            or item.get("from")
            or ""
        ).strip()
        to_state_id = str(
            item.get("to_state_id")
            or item.get("target_node_id")
            or item.get("target_state_id")
            or item.get("to")
            or ""
        ).strip()
        detail = str(
            item.get("detail")
            or item.get("description")
            or item.get("problem")
            or item.get("message")
            or item.get("evidence")
            or ""
        ).strip()[:240]
        # An unlocated or unexplained defect cannot drive a constrained repair.
        if not from_state_id or not detail:
            continue
        out.append(
            {
                "code": code,
                "from_state_id": from_state_id,
                "to_state_id": to_state_id,
                "detail": detail,
            }
        )
    return out


def _target_language_rule(primary_language: str) -> str:
    if is_english_language(primary_language):
        return (
            "All natural-language output values must be in en-US. Every condition must be a complete "
            "observable customer or system fact with a subject and verb; never output labels or keyword lists.\n"
        )
    return f"所有自然语言输出值必须使用目标语言 {primary_language}。\n"


def _g1_prompt(
    *, chunk: List[Dict[str, Any]], sop_text: str, primary_language: str = "zh-CN"
) -> str:
    return render_mining_prompt(
        "journey/graph_g1_prompt.txt",
        language_rule=_target_language_rule(primary_language),
        chunk_json=json.dumps(chunk, ensure_ascii=False, indent=2),
        sop_text=str(sop_text or "")[:6000],
    )


def _g2_prompt(
    *, graph: List[Dict[str, Any]], sop_text: str, primary_language: str = "zh-CN"
) -> str:
    return render_mining_prompt(
        "journey/graph_g2_prompt.txt",
        language_rule=_target_language_rule(primary_language),
        defect_codes=" / ".join(_DEFECT_CODES),
        graph_json=json.dumps(graph, ensure_ascii=False, indent=2),
        sop_text=str(sop_text or "")[:6000],
    )


def _g3_prompt(
    *,
    defects: List[Dict[str, Any]],
    graph: List[Dict[str, Any]],
    sop_text: str,
    primary_language: str = "zh-CN",
) -> str:
    return render_mining_prompt(
        "journey/graph_g3_prompt.txt",
        language_rule=_target_language_rule(primary_language),
        defects_json=json.dumps(defects, ensure_ascii=False),
        graph_json=json.dumps(graph, ensure_ascii=False, indent=2),
        sop_text=str(sop_text or "")[:5000],
    )


async def _call_ops_llm(
    agent: Any,
    prompt: str,
    *,
    nodes: Sequence[Dict[str, Any]],
    sop_text: str,
    context: Optional[Dict[str, Any]],
    require_evidence: bool,
    primary_language: str = "zh-CN",
) -> Tuple[List[Dict[str, Any]], List[str]]:
    try:
        raw = await agent.call_llm(prompt, context=context or {})
    except Exception as exc:
        logger.warning("step3 graph completion LLM failed: {}", exc)
        return [], [f"llm_error:{exc}"]
    ops = _parse_ops(raw)
    accepted, rejected = validate_graph_ops(
        ops,
        nodes=nodes,
        sop_text=sop_text,
        require_evidence=require_evidence,
        primary_language=primary_language,
    )
    return accepted, rejected


async def infer_connectivity_edges(
    main_sop: Dict[str, Any],
    *,
    agent: Any,
    sop_text: str = "",
    context: Optional[Dict[str, Any]] = None,
    primary_language: str = "zh-CN",
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Use constrained model reasoning only after source-backed repair is exhausted."""
    current = dict(main_sop or {})
    field = _nodes_field(current)
    nodes = [node for node in (current.get(field) or []) if isinstance(node, dict)]
    before = graph_health_snapshot(current)
    unreachable = set(before.get("unreachable_ids") or [])
    meta: Dict[str, Any] = {
        "attempted": False,
        "applied": False,
        "before": before,
        "ops": [],
        "rejected": [],
    }
    if not unreachable or agent is None or len(nodes) < 2:
        meta["reason"] = "already_connected" if not unreachable else "no_agent_or_nodes"
        return current, meta

    reachable = {
        _nid(node)
        for node in nodes
        if _nid(node) and _nid(node) not in unreachable
    }
    prompt = render_mining_prompt(
        "journey/step8_infer_connectivity_prompt.txt",
        language_rule=_target_language_rule(primary_language),
        reachable=sorted(reachable),
        unreachable=sorted(unreachable),
        graph_json=json.dumps(_snapshot(nodes), ensure_ascii=False, indent=2),
        sop_text=str(sop_text or "")[:6000],
    )
    meta["attempted"] = True
    accepted, rejected = await _call_ops_llm(
        agent,
        prompt,
        nodes=nodes,
        sop_text=sop_text,
        context={**(context or {}), "task": "infer_connectivity_edges"},
        require_evidence=False,
        primary_language=primary_language,
    )
    constrained = [
        op
        for op in accepted
        if op.get("op") == "add_edge"
        and str(op.get("from_state_id") or "") in reachable
        and str(op.get("to_state_id") or "") in unreachable
    ]
    if not constrained:
        meta["reason"] = "no_valid_inferred_edges"
        meta["rejected"] = rejected[:24]
        return current, meta

    current, applied, transaction = apply_graph_ops_transactionally(
        current, constrained
    )
    after = graph_health_snapshot(current)
    meta.update(
        {
            "applied": bool(applied) and not transaction.get("rolled_back"),
            "reason": "ok" if applied and not transaction.get("rolled_back") else "transaction_rollback",
            "ops": applied,
            "rejected": rejected[:24],
            "transaction": transaction,
            "after": after,
        }
    )
    logger.info(
        "Step8 inferred connectivity edges: before_unreachable={} applied={} after_unreachable={}",
        sorted(unreachable),
        applied,
        after.get("unreachable_ids") or [],
    )
    return current, meta


def transition_semantic_defects(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Find ambiguous outbound conditions without making business assumptions."""
    field = _nodes_field(payload)
    defects: List[Dict[str, Any]] = []
    for node in payload.get(field) or []:
        if not isinstance(node, dict):
            continue
        source_id = _nid(node)
        grouped: Dict[str, List[Dict[str, str]]] = {}
        for edge in node.get("transitions") or []:
            if not isinstance(edge, dict):
                continue
            condition = str(edge.get("condition") or "").strip()
            if not condition or condition == "正常流程推进":
                continue
            normalized = _compact(condition)
            if not normalized:
                continue
            grouped.setdefault(normalized, []).append(
                {
                    "target_state_id": str(edge.get("target_state_id") or "").strip(),
                    "condition": condition,
                }
            )
        for members in grouped.values():
            if len(members) < 2:
                continue
            defects.append(
                {
                    "code": "DUPLICATE_TRANSITION_CONDITION",
                    "node_id": source_id,
                    "condition": members[0]["condition"],
                    "targets": [item["target_state_id"] for item in members],
                    "detail": "同一可观测条件不能同时路由到多个出口",
                }
            )
    return defects


def _dedupe_identical_transition_edges(
    payload: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """Coalesce exact same-target duplicates while preserving distinct outcomes."""
    out = dict(payload or {})
    field = _nodes_field(out)
    nodes = [dict(node) for node in (out.get(field) or []) if isinstance(node, dict)]
    notes: List[str] = []
    for node in nodes:
        source_id = _nid(node)
        kept: List[Dict[str, Any]] = []
        seen: Set[Tuple[str, str]] = set()
        for raw_edge in node.get("transitions") or []:
            if not isinstance(raw_edge, dict):
                continue
            edge = dict(raw_edge)
            target_id = str(edge.get("target_state_id") or "").strip()
            key = (target_id, _compact(str(edge.get("condition") or "")))
            if target_id and key in seen:
                notes.append(f"dedupe_edge:{source_id}->{target_id}")
                continue
            seen.add(key)
            kept.append(edge)
        node["transitions"] = kept
    out[field] = nodes
    return out, notes


def redundant_same_target_sequence_defects(
    payload: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """检测被具体业务边覆盖的同目标自动顺序边。"""

    field = _nodes_field(payload)
    defects: List[Dict[str, Any]] = []
    for node in payload.get(field) or []:
        if not isinstance(node, dict):
            continue
        source_id = _nid(node)
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for edge in node.get("transitions") or []:
            if not isinstance(edge, dict):
                continue
            target_id = str(edge.get("target_state_id") or "").strip()
            if target_id:
                grouped.setdefault(target_id, []).append(edge)
        for target_id, edges in grouped.items():
            sequence_edges = [
                edge
                for edge in edges
                if str(edge.get("source") or "").strip() == "source_sequence_contract"
            ]
            business_edges = [
                edge
                for edge in edges
                if str(edge.get("source") or "").strip() != "source_sequence_contract"
                and not _is_blackbox_condition(str(edge.get("condition") or ""))
            ]
            if not sequence_edges or not business_edges:
                continue
            defects.append(
                {
                    "code": "REDUNDANT_SAME_TARGET_SEQUENCE_TRANSITION",
                    "node_id": source_id,
                    "target_state_id": target_id,
                    "business_conditions": [
                        str(edge.get("condition") or "").strip()
                        for edge in business_edges
                    ],
                    "sequence_conditions": [
                        str(edge.get("condition") or "").strip()
                        for edge in sequence_edges
                    ],
                }
            )
    return defects


def prune_redundant_same_target_sequence_transitions(
    payload: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """删除已有具体业务条件覆盖的同目标 ``source_sequence_contract`` 边。"""

    out = dict(payload or {})
    field = _nodes_field(out)
    nodes = [dict(node) for node in (out.get(field) or []) if isinstance(node, dict)]
    notes: List[str] = []
    for node in nodes:
        source_id = _nid(node)
        transitions = [
            dict(edge)
            for edge in node.get("transitions") or []
            if isinstance(edge, dict)
        ]
        business_targets = {
            str(edge.get("target_state_id") or "").strip()
            for edge in transitions
            if str(edge.get("target_state_id") or "").strip()
            and str(edge.get("source") or "").strip() != "source_sequence_contract"
            and not _is_blackbox_condition(str(edge.get("condition") or ""))
        }
        kept: List[Dict[str, Any]] = []
        for edge in transitions:
            target_id = str(edge.get("target_state_id") or "").strip()
            if (
                target_id in business_targets
                and str(edge.get("source") or "").strip()
                == "source_sequence_contract"
            ):
                notes.append(f"prune_redundant_sequence:{source_id}->{target_id}")
                continue
            kept.append(edge)
        node["transitions"] = kept
    out[field] = nodes
    return out, notes


async def repair_transition_semantics(
    main_sop: Dict[str, Any],
    *,
    agent: Any,
    sop_text: str = "",
    context: Optional[Dict[str, Any]] = None,
    primary_language: str = "zh-CN",
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Repair duplicate or polarity-ambiguous conditions after connectivity closes."""
    current, deterministic_notes = _dedupe_identical_transition_edges(main_sop)
    before_defects = transition_semantic_defects(current)
    meta: Dict[str, Any] = {
        "attempted": False,
        "applied": bool(deterministic_notes),
        "deterministic_notes": deterministic_notes,
        "before_defects": before_defects,
        "after_defects": before_defects,
        "ops": [],
        "rejected": [],
        "transaction": {},
    }
    if not before_defects:
        meta["reason"] = "no_transition_semantic_defects"
        return current, meta
    if agent is None:
        meta["reason"] = "no_agent"
        return current, meta

    field = _nodes_field(current)
    nodes = [node for node in (current.get(field) or []) if isinstance(node, dict)]
    defective_ids = {
        str(item.get("node_id") or "").strip()
        for item in before_defects
        if str(item.get("node_id") or "").strip()
    }
    prompt = render_mining_prompt(
        "journey/step8_transition_semantics_prompt.txt",
        language_rule=_target_language_rule(primary_language),
        defects_json=json.dumps(before_defects, ensure_ascii=False, indent=2),
        graph_json=json.dumps(_snapshot(nodes), ensure_ascii=False, indent=2),
        sop_text=str(sop_text or "")[:6000],
    )
    meta["attempted"] = True
    accepted, rejected = await _call_ops_llm(
        agent,
        prompt,
        nodes=nodes,
        sop_text=sop_text,
        context={**(context or {}), "task": "repair_transition_semantics"},
        require_evidence=True,
        primary_language=primary_language,
    )
    accepted = [
        op
        for op in accepted
        if op.get("op") == "set_condition"
        and str(op.get("from_state_id") or "") in defective_ids
    ]
    meta["rejected"] = rejected[:24]
    if not accepted:
        meta["reason"] = "no_valid_semantic_ops"
        return current, meta

    candidate, applied, transaction = apply_graph_ops_transactionally(current, accepted)
    meta["transaction"] = transaction
    if transaction.get("rolled_back"):
        meta["reason"] = "structural_transaction_rollback"
        return current, meta

    candidate, candidate_dedupes = _dedupe_identical_transition_edges(candidate)
    after_defects = transition_semantic_defects(candidate)
    meta["after_defects"] = after_defects
    if len(after_defects) >= len(before_defects):
        meta["reason"] = "semantic_defects_not_reduced"
        return current, meta

    meta.update(
        {
            "applied": bool(applied or candidate_dedupes or deterministic_notes),
            "reason": "ok",
            "ops": applied,
            "deterministic_notes": deterministic_notes + candidate_dedupes,
        }
    )
    logger.info(
        "Step8 transition semantic repair: before={} ops={} deduped={} after={}",
        len(before_defects),
        applied,
        candidate_dedupes,
        len(after_defects),
    )
    return candidate, meta


async def repair_step8_graph_defects_combined(
    main_sop: Dict[str, Any],
    *,
    agent: Any,
    sop_text: str = "",
    context: Optional[Dict[str, Any]] = None,
    primary_language: str = "zh-CN",
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Repair Step8 connectivity and transition defects in one transaction."""

    current, deterministic_notes = _dedupe_identical_transition_edges(main_sop)
    health = graph_health_snapshot(current)
    semantic_defects = transition_semantic_defects(current)
    field = _nodes_field(current)
    nodes = [node for node in (current.get(field) or []) if isinstance(node, dict)]
    defects: List[Dict[str, Any]] = list(semantic_defects)
    defects.extend(
        {"code": "ORPHAN_NODE", "to_state_id": state_id}
        for state_id in health.get("unreachable_ids") or []
    )
    defects.extend(
        {"code": "DANGLING_EDGE", **dict(edge)}
        for edge in health.get("dangling_edges") or []
        if isinstance(edge, dict)
    )
    defects.extend(
        {"code": "TERMINAL_HAS_OUTBOUND", "from_state_id": state_id}
        for state_id in health.get("terminal_outbound_ids") or []
    )
    unreachable = set(health.get("unreachable_ids") or [])
    if unreachable:
        for index, node in enumerate(nodes[:-1]):
            if not _is_terminal(node):
                continue
            if any(_nid(later) in unreachable for later in nodes[index + 1 :]):
                defects.append(
                    {"code": "FALSE_TERMINAL", "from_state_id": _nid(node)}
                )

    meta: Dict[str, Any] = {
        "attempted": False,
        "reason": "no_graph_defects",
        "ops": [],
        "rejected": [],
        "deterministic_notes": deterministic_notes,
        "before_health": health,
        "before_defects": defects,
    }
    if not defects:
        return current, meta
    if agent is None:
        meta["reason"] = "no_agent"
        return current, meta

    prompt = (
        "Repair all listed journey graph defects in one operation batch. "
        "Keep the node set frozen. Return JSON only: {\"ops\": [...]}.\n"
        f"{_target_language_rule(primary_language)}"
        f"Defects:\n{json.dumps(defects, ensure_ascii=False, indent=2)}\n"
        f"Graph:\n{json.dumps(_snapshot(nodes), ensure_ascii=False, indent=2)}\n"
        f"Confirmed SOP:\n{str(sop_text or '')[:6000]}"
    )
    meta["attempted"] = True
    accepted, rejected = await _call_ops_llm(
        agent,
        prompt,
        nodes=nodes,
        sop_text=sop_text,
        context={
            **(context or {}),
            "task": "repair_step8_graph_defects_combined",
            "call_purpose": "api3.step8.graph.combined_repair",
        },
        require_evidence=True,
        primary_language=primary_language,
    )
    meta["rejected"] = rejected[:24]
    if not accepted:
        meta["reason"] = "no_valid_graph_ops"
        return current, meta

    candidate, applied, transaction = apply_graph_ops_transactionally(
        current, accepted
    )
    meta["transaction"] = transaction
    if transaction.get("rolled_back"):
        meta["reason"] = "transaction_rollback"
        return current, meta
    meta.update(
        {
            "reason": "ok",
            "ops": applied,
            "after_health": graph_health_snapshot(candidate),
            "after_defects": transition_semantic_defects(candidate),
        }
    )
    return candidate, meta


async def complete_locked_journey_graph(
    refined_sop: Dict[str, Any],
    *,
    agent: Any,
    sop_text: str = "",
    context: Optional[Dict[str, Any]] = None,
    inline_flow: bool = False,
    primary_language: str = "zh-CN",
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """G1 → G2 → G3. Skip inline_flow when configured. Never add/delete nodes."""
    settings = graph_completion_settings()
    meta: Dict[str, Any] = {
        "applied": False,
        "skipped": False,
        "g1_applied": [],
        "g3_applied": [],
        "defects": [],
        "rejected": [],
        "transactions": [],
    }
    def _finish(sop: Dict[str, Any], payload: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        sop, stripped = enforce_terminal_no_outbound(sop)
        if stripped:
            payload["stripped_terminal_outbound"] = stripped
        return sop, payload

    if not settings.get("enabled"):
        meta["skipped"] = True
        meta["reason"] = "disabled"
        return _finish(refined_sop, meta)
    if inline_flow and settings.get("skip_inline_flow"):
        meta["skipped"] = True
        meta["reason"] = "skip_inline_flow"
        return _finish(refined_sop, meta)
    nodes = [node for node in (refined_sop.get("main_sop_nodes") or []) if isinstance(node, dict)]
    if agent is None or len(nodes) < 2:
        meta["skipped"] = True
        meta["reason"] = "no_agent_or_nodes"
        return _finish(refined_sop, meta)

    initial_health = graph_health_snapshot(refined_sop)
    if initial_health.get("passed", False):
        meta.update(
            {
                "skipped": True,
                "reason": "deterministic_graph_health_passed",
                "critic_skipped": "deterministic_graph_health_passed",
                "graph_health_after_g1": initial_health,
            }
        )
        return _finish(refined_sop, meta)

    require_evidence = bool(settings.get("require_evidence", True))
    current = refined_sop
    if settings.get("whole_graph_batch", True):
        chunks = [[_nid(node) for node in nodes if _nid(node)]]
    else:
        chunks = parent_chunks(
            nodes, max_chunks=int(settings.get("max_parent_chunks") or 8)
        )
    g1_all: List[str] = []
    rejected: List[str] = []
    rework_defects = (
        (context or {}).get("journey_rework_defect_records")
        or (context or {}).get("journey_rework_defects")
        or []
    )
    for member_ids in chunks:
        snapshot = _snapshot(current.get("main_sop_nodes") or [], member_ids=set(member_ids))
        if len(snapshot) < 2:
            continue
        prompt = _g1_prompt(
            chunk=snapshot,
            sop_text=sop_text,
            primary_language=primary_language,
        )
        if isinstance(rework_defects, list) and rework_defects:
            prompt += (
                "\n\n【上一轮校验缺陷】\n"
                "优先修复下列结构化缺陷；仍须满足节点冻结和来源证据约束。\n"
                + json.dumps(rework_defects[:24], ensure_ascii=False, indent=2)
            )
        accepted, reject = await _call_ops_llm(
            agent,
            prompt,
            nodes=current.get("main_sop_nodes") or [],
            sop_text=sop_text,
            context=context,
            require_evidence=require_evidence,
            primary_language=primary_language,
        )
        rejected.extend(reject[:12])
        if not accepted:
            continue
        current, applied, transaction = apply_graph_ops_transactionally(
            current, accepted
        )
        meta["transactions"].append({"phase": "g1", **transaction})
        if transaction.get("rolled_back"):
            rejected.append(
                "g1_transaction_rollback:"
                + ",".join(transaction.get("regressed_metrics") or ["node_count"])
            )
        g1_all.extend(applied)
    meta["g1_applied"] = g1_all

    graph_health = graph_health_snapshot(current)
    meta["graph_health_after_g1"] = graph_health
    defects: List[Dict[str, Any]] = []
    should_run_critic = bool(settings.get("critic_pass")) and (
        not settings.get("critic_only_on_structural_issues", True)
        or not graph_health.get("passed", False)
    )
    if should_run_critic:
        try:
            raw = await agent.call_llm(
                _g2_prompt(
                    graph=_snapshot(current.get("main_sop_nodes") or []),
                    sop_text=sop_text,
                    primary_language=primary_language,
                ),
                context=context or {},
            )
            defects = _parse_defects(raw)
        except Exception as exc:
            logger.warning("step3 graph critic LLM failed: {}", exc)
            meta["critic_error"] = str(exc)
    elif settings.get("critic_pass"):
        meta["critic_skipped"] = (
            "single_pass_defect_closure"
            if g1_all
            else "deterministic_graph_health_passed"
        )
    meta["defects"] = defects

    g3_all: List[str] = []
    if defects:
        accepted, reject = await _call_ops_llm(
            agent,
            _g3_prompt(
                defects=defects,
                graph=_snapshot(current.get("main_sop_nodes") or []),
                sop_text=sop_text,
                primary_language=primary_language,
            ),
            nodes=current.get("main_sop_nodes") or [],
            sop_text=sop_text,
            context=context,
            require_evidence=require_evidence,
            primary_language=primary_language,
        )
        rejected.extend(reject[:12])
        if accepted:
            current, applied, transaction = apply_graph_ops_transactionally(
                current, accepted
            )
            meta["transactions"].append({"phase": "g3", **transaction})
            if transaction.get("rolled_back"):
                rejected.append(
                    "g3_transaction_rollback:"
                    + ",".join(
                        transaction.get("regressed_metrics") or ["node_count"]
                    )
                )
            g3_all.extend(applied)
    meta["g3_applied"] = g3_all
    meta["unresolved_defects"] = [
        defect
        for defect in defects
        if not any(
            str(
                defect.get("from_state_id")
                or defect.get("node_id")
                or ""
            ).strip()
            and str(
                defect.get("from_state_id")
                or defect.get("node_id")
                or ""
            ).strip()
            in applied_op
            for applied_op in g3_all
        )
    ]
    meta["rejected"] = rejected[:24]
    meta["applied"] = bool(g1_all or g3_all)
    meta["reason"] = "ok" if meta["applied"] else "no_valid_ops"
    logger.info(
        "Step3 graph completion: applied={} g1={} g3={} defects={} rejected={}",
        meta["applied"],
        g1_all[:8],
        g3_all[:8],
        [item.get("code") for item in defects[:8]],
        rejected[:8],
    )
    return _finish(current, meta)


def _fidelity_prompt(
    *, graph: List[Dict[str, Any]], sop_text: str, primary_language: str = "zh-CN"
) -> str:
    return render_mining_prompt(
        "journey/graph_fidelity_prompt.txt",
        language_rule=_target_language_rule(primary_language),
        graph_json=json.dumps(graph, ensure_ascii=False, indent=2),
        sop_text=str(sop_text or "")[:6000],
    )


async def review_assembled_journey_graph(
    main_sop: Dict[str, Any],
    *,
    agent: Any,
    sop_text: str = "",
    context: Optional[Dict[str, Any]] = None,
    inline_flow: bool = False,
    primary_language: str = "zh-CN",
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Post-Step8 fidelity + source restore + reasoned polish. L0 last."""
    from .step8_graph_polish import apply_source_restore_and_diagnose, polish_prompt

    settings = graph_completion_settings()
    meta: Dict[str, Any] = {
        "applied": False,
        "skipped": False,
        "ops": [],
        "rejected": [],
        "stripped_terminal_outbound": [],
        "restored_ids": [],
        "defects": [],
        "unresolved_defects": [],
        "transaction": {},
        "suppressed_container_edges": [],
    }
    current = dict(main_sop or {})
    if inline_flow and settings.get("skip_inline_flow"):
        meta["skipped"] = True
        meta["reason"] = "skip_inline_flow"
        current, stripped = enforce_terminal_no_outbound(current)
        meta["stripped_terminal_outbound"] = stripped
        return current, meta
    if not settings.get("enabled") or not settings.get("post_assembly_review"):
        meta["skipped"] = True
        meta["reason"] = "disabled"
        current, stripped = enforce_terminal_no_outbound(current)
        meta["stripped_terminal_outbound"] = stripped
        return current, meta
    current, polish_meta = apply_source_restore_and_diagnose(current, sop_text)
    meta["restored_ids"] = polish_meta.get("restored_ids") or []
    meta["defects"] = polish_meta.get("defects") or []
    field = _nodes_field(current)
    nodes = [node for node in (current.get(field) or []) if isinstance(node, dict)]
    if agent is None or len(nodes) < 2:
        meta["skipped"] = True
        meta["reason"] = "no_agent_or_nodes"
        current, stripped = enforce_terminal_no_outbound(current)
        meta["stripped_terminal_outbound"] = stripped
        return current, meta
    current, stripped = enforce_terminal_no_outbound(current)
    if stripped:
        meta["stripped_terminal_outbound"] = stripped
    health = graph_health_snapshot(current)
    meta["graph_health"] = health
    audit_only_defects = bool(meta["defects"]) and all(
        str(item.get("code") or "") == "MISSING_SOURCE_UNIT"
        for item in meta["defects"]
        if isinstance(item, dict)
    )
    meta["audit_only_defects"] = meta["defects"] if audit_only_defects else []
    if (
        settings.get("post_assembly_review_only_on_defects", True)
        and (not meta["defects"] or audit_only_defects)
        and health.get("passed", False)
    ):
        meta["skipped"] = True
        meta["applied"] = bool(meta["restored_ids"] or stripped)
        meta["reason"] = (
            "audit_only_source_defects"
            if audit_only_defects
            else "deterministic_checks_passed"
        )
        logger.info(
            "Step8 graph polish skipped: deterministic checks passed, restored={} stripped={}",
            meta["restored_ids"][:8],
            stripped[:8],
        )
        return current, meta
    prompt = polish_prompt(
        graph=_snapshot(nodes),
        sop_text=sop_text,
        defects=meta["defects"],
        restored_ids=meta["restored_ids"],
    ) + _target_language_rule(primary_language) if settings.get("post_assembly_polish", True) else _fidelity_prompt(
        graph=_snapshot(nodes),
        sop_text=sop_text,
        primary_language=primary_language,
    )
    accepted, rejected = await _call_ops_llm(
        agent,
        prompt,
        nodes=nodes,
        sop_text=sop_text,
        context=context,
        require_evidence=bool(settings.get("require_evidence", True)),
        primary_language=primary_language,
    )
    meta["rejected"] = rejected[:24]
    if accepted:
        current, applied, transaction = apply_graph_ops_transactionally(
            current, accepted
        )
        meta["transaction"] = transaction
        meta["ops"] = applied
        meta["applied"] = bool(applied) or bool(meta["restored_ids"])
        if transaction.get("rolled_back"):
            meta["rejected"].append(
                "transaction_rollback:"
                + ",".join(transaction.get("regressed_metrics") or ["node_count"])
            )
        else:
            applied_set = set(applied)
            meta["suppressed_container_edges"] = [
                [
                    str(op.get("from_state_id") or "").strip(),
                    str(op.get("to_state_id") or "").strip(),
                ]
                for op in accepted
                if op.get("op") == "drop_edge"
                and (
                    "drop_edge:"
                    + str(op.get("from_state_id") or "").strip()
                    + "->"
                    + str(op.get("to_state_id") or "").strip()
                ) in applied_set
            ]
    elif meta["restored_ids"]:
        meta["applied"] = True
    current, stripped = enforce_terminal_no_outbound(
        current,
        restore_container_edges=False,
    )
    meta["stripped_terminal_outbound"] = stripped
    applied_ops = [str(item) for item in (meta.get("ops") or [])]
    meta["unresolved_defects"] = [
        defect
        for defect in (meta.get("defects") or [])
        if isinstance(defect, dict)
        and not any(
            str(
                defect.get("from_state_id")
                or defect.get("node_id")
                or ""
            ).strip()
            and str(
                defect.get("from_state_id")
                or defect.get("node_id")
                or ""
            ).strip()
            in applied_op
            for applied_op in applied_ops
        )
    ]
    meta["reason"] = "ok"
    logger.info(
        "Step8 graph polish: restored={} defects={} ops={} stripped={} rejected={}",
        meta["restored_ids"][:8],
        [item.get("code") for item in (meta["defects"] or [])[:8]],
        (meta.get("ops") or [])[:8],
        stripped[:8],
        rejected[:8],
    )
    return current, meta
