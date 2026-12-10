"""Avoid duplicating main-journey steps (e.g. identity verification) in child branch SOPs."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

_IDENTITY_PATTERN = re.compile(
    r"身份核验|身份验证|实名认证|强实名|服务密码|身份证后"
)


def _ensure_list(x: Any) -> List[Any]:
    if x is None:
        return []
    if isinstance(x, list):
        return x
    return [x]


def _node_text(node: dict) -> str:
    return " ".join(
        str(node.get(k) or "")
        for k in ("node_id", "node_name", "instruction", "exit_condition", "node_key_info")
    )


def upstream_main_nodes_before(
    main_sop_nodes: List[dict],
    parent_state_id: str,
) -> List[dict]:
    """Main backbone nodes strictly before parent_state_id (execution order)."""
    ordered = [n for n in main_sop_nodes if isinstance(n, dict) and str(n.get("node_id") or "").strip()]
    parent = str(parent_state_id or "").strip()
    if not parent:
        return ordered
    out: List[dict] = []
    for node in ordered:
        nid = str(node.get("node_id") or "").strip()
        if nid == parent:
            break
        out.append(node)
    return out


def upstream_main_covers_identity(
    main_sop_nodes: List[dict],
    parent_state_id: str,
) -> bool:
    if str(parent_state_id or "").strip() == "node_001":
        return False
    for node in upstream_main_nodes_before(main_sop_nodes, parent_state_id):
        if _IDENTITY_PATTERN.search(_node_text(node)):
            return True
    return False


def build_upstream_main_nodes_summary(
    main_sop_nodes: List[dict],
    parent_state_id: str,
    *,
    max_chars: int = 1200,
) -> str:
    prior = upstream_main_nodes_before(main_sop_nodes, parent_state_id)
    if not prior:
        return "（无上游主节点；本分支挂在流程起点）"
    lines: List[str] = []
    for node in prior:
        nid = str(node.get("node_id") or "").strip()
        name = str(node.get("node_name") or nid).strip()
        exit_c = str(node.get("exit_condition") or "").strip()
        line = f"- {nid} {name}"
        if exit_c:
            line += f"；离开条件：{exit_c[:120]}"
        lines.append(line)
    text = "\n".join(lines)
    if upstream_main_covers_identity(main_sop_nodes, parent_state_id):
        text += (
            "\n\n【重要】上游主节点已完成身份核验/问候；本子分支不得再设「身份核验」「服务密码」"
            "等重复态，只处理当前主节点特有问题（如意图澄清、多意图拆分、异议承接）。"
        )
    return text[:max_chars]


def parent_scope_hard_requirements(
    main_sop_nodes: List[dict],
    parent_state_id: str,
) -> List[str]:
    reqs: List[str] = []
    if upstream_main_covers_identity(main_sop_nodes, parent_state_id):
        reqs.append(
            "禁止重复主流程已完成的身份核验/问候：不得出现 state_name 含「身份核验」「身份验证」"
            "「实名认证」的状态；instruction 不得再要求提供服务密码或身份证号后六位（除非蓝图明确要求二次强认证）。"
        )
        reqs.append(
            "子分支入口应直接承接「当前主节点」业务（如意图澄清、多意图拆分、信息确认），"
            "默认假定用户已在主流程 node_001 完成核验。"
        )
    summary = build_upstream_main_nodes_summary(main_sop_nodes, parent_state_id, max_chars=400)
    if summary and "无上游" not in summary:
        reqs.append("须与下列上游主节点职责衔接、不重复：" + summary.replace("\n", " ")[:500])
    return reqs


def _is_redundant_identity_branch_state(state: dict) -> bool:
    if not isinstance(state, dict):
        return False
    if state.get("is_end_state") is True:
        return False
    blob = f"{state.get('state_name') or ''} {state.get('state_role') or ''}"
    return bool(_IDENTITY_PATTERN.search(blob))


def _renumber_branch_states(skeleton: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(skeleton)
    states = [dict(s) for s in _ensure_list(out.get("states")) if isinstance(s, dict)]
    if not states:
        return out
    old_to_new: Dict[str, str] = {}
    for i, st in enumerate(states):
        old = str(st.get("state_id") or f"branch_state_{i:03d}").strip()
        new = f"branch_state_{i:03d}"
        old_to_new[old] = new
        st["state_id"] = new
    edges: List[dict] = []
    for edge in _ensure_list(out.get("edges")):
        if not isinstance(edge, dict):
            continue
        e = dict(edge)
        e["from"] = old_to_new.get(str(e.get("from") or "").strip(), e.get("from"))
        e["to"] = old_to_new.get(str(e.get("to") or "").strip(), e.get("to"))
        edges.append(e)
    forks = [
        old_to_new.get(str(x).strip(), str(x).strip())
        for x in _ensure_list(out.get("fork_state_ids"))
        if str(x).strip()
    ]
    out["states"] = states
    out["edges"] = edges
    out["fork_state_ids"] = forks
    return out


def prune_redundant_identity_from_skeleton(
    skeleton: Dict[str, Any],
    *,
    main_sop_nodes: List[dict],
    parent_state_id: str,
) -> Tuple[Dict[str, Any], bool]:
    """Drop identity-verification states when upstream main journey already did them."""
    if not upstream_main_covers_identity(main_sop_nodes, parent_state_id):
        return skeleton, False
    states = [dict(s) for s in _ensure_list(skeleton.get("states")) if isinstance(s, dict)]
    if len(states) < 3:
        return skeleton, False
    remove_ids = {
        str(s.get("state_id") or "").strip()
        for s in states
        if _is_redundant_identity_branch_state(s)
    }
    remove_ids.discard("")
    if not remove_ids:
        return skeleton, False
    kept = [s for s in states if str(s.get("state_id") or "").strip() not in remove_ids]
    if len(kept) < 3:
        return skeleton, False
    out = dict(skeleton)
    out["states"] = kept
    edges = [
        dict(e)
        for e in _ensure_list(out.get("edges"))
        if isinstance(e, dict)
        and str(e.get("from") or "").strip() not in remove_ids
        and str(e.get("to") or "").strip() not in remove_ids
    ]
    # bridge edges across removed nodes
    kept_ids = [str(s.get("state_id") or "").strip() for s in kept]
    id_set = set(kept_ids)
    for rid in remove_ids:
        preds = [
            str(e.get("from") or "").strip()
            for e in _ensure_list(skeleton.get("edges"))
            if isinstance(e, dict) and str(e.get("to") or "").strip() == rid
        ]
        succs = [
            str(e.get("to") or "").strip()
            for e in _ensure_list(skeleton.get("edges"))
            if isinstance(e, dict) and str(e.get("from") or "").strip() == rid
        ]
        for fr in preds:
            for to in succs:
                if fr in id_set and to in id_set and fr != to:
                    if not any(
                        str(e.get("from") or "").strip() == fr and str(e.get("to") or "").strip() == to
                        for e in edges
                    ):
                        edges.append(
                            {
                                "from": fr,
                                "to": to,
                                "edge_kind": "happy",
                                "condition_hint": "已完成上一处理步骤，进入下一环节",
                            }
                        )
    out["edges"] = edges
    out["fork_state_ids"] = [
        str(x).strip()
        for x in _ensure_list(out.get("fork_state_ids"))
        if str(x).strip() in id_set
    ]
    out = _renumber_branch_states(out)
    return out, True
