"""有格式（层级）主 SOP：确定性构图。

规则：
- 父节点 → 各子节点（分流）
- 显式引用与来源条件结果优先于文档顺序
- 叶子仅在存在顺序/推进证据时进入下一阶段
- 显式终态叶子 → 无出边
- LLM 已规划且目标合法的边：保留 condition 文案，拓扑以层级为准

配置：``system_config.main_journey_hierarchy_graph``（经 journey_quality_config）。
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any, Dict, List, Optional, Set, Tuple

from .business_text_utils import (
    node_allows_p0_close,
    normalize_planned_transitions,
    upsert_planned_transition,
)
from .logger import logger

_HIER_KINDS = frozenset(
    {
        "dotted_numeric",
        "single_numeric",
        "cn_chapter",
        "cn_paren",
        "step_marker",
        "letter",
        "circled",
        "bullet_indent",
        "markdown_heading",
    }
)


def hierarchy_graph_settings() -> Dict[str, Any]:
    try:
        from .journey_quality_config import main_journey_hierarchy_graph_settings

        return main_journey_hierarchy_graph_settings()
    except Exception:
        return {"enabled": True, "min_nodes": 4, "min_parent_links": 2}


def is_hierarchical_main_sop(
    nodes: List[dict] | None,
    *,
    structure_mode: str = "auto",
) -> bool:
    """是否应按层级确定性构图（相对扁平 LLM skeleton）。"""
    items = [n for n in (nodes or []) if isinstance(n, dict)]
    resolved_mode = str(structure_mode or "auto").strip().lower()
    if resolved_mode == "flat":
        return False
    if resolved_mode == "hierarchy":
        return bool(items)
    if resolved_mode != "auto":
        raise ValueError("structure_mode must be one of: auto, flat, hierarchy")
    from .sop_document_parser import classify_sop_structure

    return classify_sop_structure(items) == "hierarchy"


def _nid(n: dict) -> str:
    return str(n.get("node_id") or n.get("state_id") or "").strip()


_ROUTE_TRAIL_RE = re.compile(
    r"\s*(?:→|->|=>|进入(?:节点|第|「)|返回(?:节点|第|「)|go to|proceed to|return to)\s*.*$",
    re.IGNORECASE,
)
_SCRIPT_PREFIX_RE = re.compile(r"^\s*(?:话术|script)\s*[:：]\s*", re.IGNORECASE)
_LOW_SIGNAL_TRANSITION_RE = re.compile(
    r"(?:^本(?:节点|分支)处理完成|^进入[「节点第]|^返回[「节点第]|当前分支.*完成|"
    r"branch is complete|action is complete|proceed to)",
    re.IGNORECASE,
)
_ROUTE_ONLY_CONDITION_RE = re.compile(
    r"^(?:进入|返回|回到|转入|跳转到?)?[「『\"]?[^」』\"]{1,40}"
    r"(?:流程|阶段|环节|节点|操作|解释|绑定)[」』\"]?$",
    re.IGNORECASE,
)
_OBSERVABLE_ACTOR_RE = re.compile(
    r"(?:客户|用户|商家|商户|接听人|系统|页面|查询结果|系统结果|已|未|存在|不存在|"
    r"customer|user|merchant|system|page|result)",
    re.IGNORECASE,
)
_OBSERVABLE_PREFIXES = (
    "若客户",
    "若用户",
    "若商家",
    "若商户",
    "如果客户",
    "如果用户",
    "如果商家",
    "如果商户",
    "当客户",
    "当用户",
    "当商家",
    "当商户",
    "客户",
    "用户",
    "商家",
    "商户",
    "系统",
    "页面",
    "查询结果",
    "系统结果",
    "已",
    "未",
    "存在",
    "不存在",
)


def _strip_route_tail(text: str) -> str:
    value = str(text or "").strip(" ，,、：:|-")
    value = _SCRIPT_PREFIX_RE.sub("", value).strip()
    value = _ROUTE_TRAIL_RE.sub("", value).strip(" ，,、：:|-")
    return value


def _split_top_level_clauses(source: str) -> List[str]:
    """Split prose without cutting punctuation inside quotes or parentheses."""

    quote_pairs = {"“": "”", "‘": "’", "「": "」", "『": "』", '"': '"', "'": "'"}
    closing = {right: left for left, right in quote_pairs.items()}
    stack: List[str] = []
    paren_depth = 0
    start = 0
    output: List[str] = []
    for index, char in enumerate(str(source or "")):
        if char in quote_pairs:
            if char in {'"', "'"} and stack and stack[-1] == char:
                stack.pop()
            else:
                stack.append(char)
            continue
        if char in closing and stack and stack[-1] == closing[char]:
            stack.pop()
            continue
        if stack:
            continue
        if char in "（(":
            paren_depth += 1
            continue
        if char in "）)":
            paren_depth = max(0, paren_depth - 1)
            continue
        if paren_depth == 0 and char in "；;。\n":
            value = str(source or "")[start:index].strip()
            if value:
                output.append(value)
            start = index + 1
    tail = str(source or "")[start:].strip()
    if tail:
        output.append(tail)
    return output


def _observable_clause_from_text(text: str) -> str:
    source = str(text or "")
    for seg in _split_top_level_clauses(source):
        clause = _strip_route_tail(seg)
        if not clause:
            continue
        if clause.startswith(_OBSERVABLE_PREFIXES) or re.match(
            r"(?:if|when|unless|the customer|the merchant|the user|the system)\b",
            clause,
            re.IGNORECASE,
        ):
            return clause[:160]
    return ""


def _completion_condition_from_node(node: dict) -> str:
    source = " ".join(
        str(node.get(key) or "")
        for key in ("source_body", "node_key_info", "instruction", "node_name")
    )
    if re.search(r"(点好|点完|点了|好了|完成|确认|已开通|已开启|已找到|已勾选)", source):
        return "客户确认已完成当前节点提示的操作"
    if re.search(r"(?:信息|资料).{0,8}(?:补充|补齐)|(?:补充|补齐).{0,8}(?:信息|资料)", source):
        return "客户已补充当前节点要求的信息"
    if re.search(r"(?:信息|资料).{0,8}(?:完整|齐全)", source):
        return "系统或客户确认所需信息已完整"
    if re.search(r"(显示|检测到|系统)", source):
        return "系统显示当前节点要求的状态已满足"
    if re.search(r"(无回复|超时|未确认|未响应)", source):
        return "客户未在当前节点给出有效确认"
    return ""


def _is_low_signal_transition_condition(condition: str) -> bool:
    value = str(condition or "").strip()
    if not value:
        return True
    return bool(_LOW_SIGNAL_TRANSITION_RE.search(value))


def _has_balanced_condition_delimiters(value: str) -> bool:
    pairs = (("“", "”"), ("‘", "’"), ("（", "）"), ("(", ")"), ("「", "」"))
    return all(value.count(left) == value.count(right) for left, right in pairs)


def _is_invalid_transition_condition(condition: Any) -> bool:
    value = str(condition or "").strip()
    if _is_low_signal_transition_condition(value):
        return True
    if not _has_balanced_condition_delimiters(value):
        return True
    if _ROUTE_ONLY_CONDITION_RE.fullmatch(value) and not _OBSERVABLE_ACTOR_RE.search(value):
        return True
    if not _OBSERVABLE_ACTOR_RE.search(value):
        return True
    return False


def _container_children_route_each_other(
    kids: List[str],
    *,
    by_id: Dict[str, dict],
    by_section: Dict[str, dict],
) -> bool:
    """Detect a workflow container whose first child owns sibling routing."""

    kid_set = set(kids)
    if len(kids) < 2:
        return False
    for child_id in kids:
        child = by_id.get(child_id) or {}
        for ref in child.get("reference_edges") or []:
            if not isinstance(ref, dict):
                continue
            target = by_section.get(str(ref.get("target_section_path") or "")) or {}
            if _nid(target) in kid_set and _nid(target) != child_id:
                return True
    return False


def _repair_source_transition_condition(
    condition: Any,
    *,
    source_node: Dict[str, Any],
    target_node: Dict[str, Any],
) -> str:
    value = str(condition or "").strip(" ，,：:")
    value = re.split(r"(?:->|→)", value, maxsplit=1)[0].strip(" ，,：:")
    if not _is_invalid_transition_condition(value):
        return value
    source = " ".join(
        str(source_node.get(key) or "")
        for key in ("source_body", "node_key_info", "instruction", "node_name")
    )
    if re.search(r"(?:话术|告知|说明|解释|澄清)", source):
        return "客户听取当前说明后继续反馈办理意向或问题"
    completion = _completion_condition_from_node(source_node)
    if completion:
        return completion
    target_name = str(target_node.get("node_name") or "下一状态").strip()
    return f"客户或系统给出可继续进入「{target_name}」的明确结果"


def _children_map(nodes: List[dict]) -> Dict[str, List[str]]:
    by_parent: Dict[str, List[str]] = {}
    id_set = {_nid(n) for n in nodes if _nid(n)}
    for n in nodes:
        cid = _nid(n)
        pid = str(n.get("parent_node_id") or "").strip()
        if not cid or not pid or pid not in id_set:
            continue
        by_parent.setdefault(pid, []).append(cid)
    return by_parent


def _level1_ids(nodes: List[dict]) -> List[str]:
    """主阶段序列：level==1 或无父节点，保持原序。"""
    out: List[str] = []
    for n in nodes:
        sid = _nid(n)
        if not sid:
            continue
        if str(n.get("hierarchy_kind") or "").startswith("semantic_"):
            continue
        level = int(n.get("level") or 1)
        parent = str(n.get("parent_node_id") or "").strip()
        if level <= 1 or not parent:
            out.append(sid)
    # 去重保序
    seen: Set[str] = set()
    ordered: List[str] = []
    for sid in out:
        if sid not in seen:
            seen.add(sid)
            ordered.append(sid)
    return ordered


def _root_stage_id(sid: str, parent_of: Dict[str, str]) -> str:
    cur = sid
    guard = 0
    while parent_of.get(cur) and guard < 32:
        cur = parent_of[cur]
        guard += 1
    return cur


def _derive_branch_condition(child: dict) -> str:
    sources = [
        str(child.get("source_body") or ""),
        str(child.get("node_key_info") or ""),
        str(child.get("instruction") or ""),
        str(child.get("node_name") or ""),
    ]
    for source in sources:
        s = _observable_clause_from_text(source)
        if s:
            return s[:160]
    name = str(child.get("node_name") or "").strip()
    short = re.split(r"[，,。：:]", name, maxsplit=1)[0].strip()[:28]
    if short:
        if re.search(r"[A-Za-z]", short) and not re.search(r"[\u4e00-\u9fff]", short):
            return f'The customer or system matches "{short}".'
        return short
    return "客户或系统结果匹配当前分支"


def _ensure_numbered_children_inbound(
    nodes: List[dict],
    *,
    children: Dict[str, List[str]],
    by_id: Dict[str, dict],
    prior_cond: Dict[str, Dict[str, List[str]]],
) -> List[dict]:
    """Guarantee every numbered child has an inbound edge from its parent.

    Sequence mode only wires parent→first child; if continuation from the
    previous sibling is blocked (explicit end / reference to another stage),
    later siblings become orphans. Parent→child is always source-backed.
    """
    inbound: Set[str] = set()
    for node in nodes:
        for transition in node.get("transitions") or []:
            if not isinstance(transition, dict):
                continue
            target = str(transition.get("target_state_id") or "").strip()
            if target:
                inbound.add(target)
    if nodes:
        inbound.add(_nid(nodes[0]))
    patched = 0
    for parent_id, kids in children.items():
        parent = by_id.get(parent_id) or {}
        if not parent:
            continue
        # Parent text often mentions child terminals (进入结束对话流程); that
        # must not block inbound edges to numbered siblings.
        parent_edges = [
            dict(item)
            for item in (parent.get("transitions") or [])
            if isinstance(item, dict)
        ]
        existing = {
            str(item.get("target_state_id") or "").strip()
            for item in parent_edges
        }
        parent_patched = False
        for kid in kids:
            if not kid or kid in inbound:
                continue
            child = by_id.get(kid) or {}
            prior_conditions = prior_cond.get(parent_id, {}).get(kid) or []
            condition = next(iter(prior_conditions), "") or _derive_branch_condition(child)
            if kid not in existing:
                parent_edges = upsert_planned_transition(
                    parent_edges,
                    target=kid,
                    condition=condition,
                )
                existing.add(kid)
            inbound.add(kid)
            parent_patched = True
            patched += 1
        if parent_patched:
            parent["transitions"] = [
                {
                    **edge,
                    "source": edge.get("source") or "hierarchy_child_inbound",
                }
                for edge in parent_edges
            ]
    if patched:
        logger.info("hierarchy_graph: patched numbered-child inbound edges=%s", patched)
    return nodes


def restore_numbered_child_edges_on_states(
    states: List[dict],
    backbone_nodes: List[dict] | None = None,
    *,
    excluded_edges: Set[Tuple[str, str]] | None = None,
) -> Tuple[List[dict], int]:
    """Re-apply parent→numbered-child edges after contract/align may have stripped them."""
    items = [state for state in (states or []) if isinstance(state, dict)]
    backbone = [node for node in (backbone_nodes or []) if isinstance(node, dict)]
    if not items or not backbone:
        return states, 0
    children = _children_map(backbone)
    if not children:
        return states, 0
    by_id = {
        str(state.get("state_id") or "").strip(): state
        for state in items
        if str(state.get("state_id") or "").strip()
    }
    backbone_by_id = {_nid(node): node for node in backbone if _nid(node)}
    excluded = set(excluded_edges or set())
    patched = 0
    for parent_id, kids in children.items():
        parent = by_id.get(parent_id)
        if not parent:
            continue
        edges = [
            dict(item)
            for item in (parent.get("transitions") or [])
            if isinstance(item, dict)
        ]
        existing = {
            str(item.get("target_state_id") or "").strip()
            for item in edges
        }
        relation = str((backbone_by_id.get(parent_id) or {}).get("child_relation") or "branch")
        # sequence 父节点只允许第一条子边；把全部编号子节点扇出是 SEQUENCE_FANOUT。
        restore_kids = kids[:1] if relation == "sequence" else kids
        parent_patched = False
        for kid in restore_kids:
            if (
                not kid
                or kid not in by_id
                or kid in existing
                or (parent_id, kid) in excluded
            ):
                continue
            child = backbone_by_id.get(kid) or by_id.get(kid) or {}
            edges = upsert_planned_transition(
                edges,
                target=kid,
                condition=_derive_branch_condition(child),
            )
            existing.add(kid)
            parent_patched = True
            patched += 1
        if parent_patched:
            parent["transitions"] = [
                {
                    **edge,
                    "source": edge.get("source") or "hierarchy_child_restore",
                }
                for edge in edges
            ]
    if patched:
        logger.info("hierarchy_graph: restored numbered-child edges on states=%s", patched)
    return items, patched


def node_is_explicit_end(node: dict) -> bool:
    """显式终态：收口名 / 话术含挂机再见且无继续提示。"""
    from .journey_quality_config import p0_close_name_re, p0_continue_hint_re

    # Explicit source routing is stronger evidence than a stale terminal flag
    # or a local word such as "挂机" inside one branch description.
    if node.get("reference_edges") or node.get("reference_section_paths"):
        return False
    if any(
        isinstance(edge, dict)
        and str(edge.get("target_state_id") or edge.get("to") or "").strip()
        for edge in (node.get("transitions") or [])
    ):
        return False
    if node.get("is_end_state") is True:
        return True
    name = str(node.get("node_name") or node.get("state_name") or "")
    blob = "\n".join(
        [
            name,
            str(node.get("node_key_info") or ""),
            str(node.get("instruction") or ""),
        ]
    )
    semantic_role = str(node.get("semantic_role") or "").strip()
    if semantic_role == "terminal":
        return True
    # A node with a conditional terminal branch can still have other outcomes.
    if node.get("terminal_branches") and semantic_role != "terminal":
        return False
    close_re = p0_close_name_re()
    if close_re and close_re.search(name):
        return True
    continue_re = p0_continue_hint_re()
    if continue_re and continue_re.search(blob):
        return False
    if re.search(r"(再见|挂机|先不打扰|结束对话|礼貌结束)", blob):
        # 正文已含道别/挂机，且上面未命中继续提示 → 视为出口
        return True
    return False


def _next_hub_id(
    sid: str,
    *,
    parent_of: Dict[str, str],
    level1: List[str],
    by_id: Dict[str, dict],
    children: Dict[str, List[str]],
) -> str:
    root = _root_stage_id(sid, parent_of)
    if root in level1:
        idx = level1.index(root)
        for nxt in level1[idx + 1 :]:
            # 跳过纯收口壳（无子且显式结束的主阶段可作 hub；有子的主阶段优先）
            if nxt == sid:
                continue
            return nxt
    # 回退：第一个显式终态叶子
    for nid, n in by_id.items():
        if nid in children:
            continue
        if node_is_explicit_end(n):
            return nid
    # 最后：level1 末节点
    return level1[-1] if level1 else ""


def _condition_for_continue(hub: dict) -> str:
    condition = _derive_branch_condition(hub)
    if condition and condition != "客户或系统结果匹配当前分支":
        return condition
    return "系统已满足继续推进到下一状态的条件"


_PROGRESS_EVIDENCE_RE = re.compile(
    r"(?:进一步|继续|进入|引导|询问|请问|确认|补充|补齐|待客户|预约|介绍|回答|推荐|挽留|了解|提供.{0,12}(?:信息|地址|城市|区县)|"
    r"proceed|continue|guide|ask|confirm|schedule|introduce|answer|recommend|retain|provide)",
    re.IGNORECASE,
)
_STOP_EVIDENCE_RE = re.compile(
    r"(?:不再继续|无需|不需要|只能(?:办理|支持)|仅支持|未查询到|不存在.{0,16}(?:合同|记录|信息)|"
    r"只有.{0,24}(?:APP|联系电话|合作方)|告知.{0,30}(?:无需|不需要|请到|联系)|"
    r"do not continue|no need|only (?:supports?|has)|no valid .{0,20}(?:contract|record|information)|"
    r"go to .{0,20}app|contact .{0,20}(?:number|partner))",
    re.IGNORECASE,
)


def _allows_implicit_continue(
    node: dict,
    hub: str,
    *,
    parent_of: Dict[str, str],
    children: Dict[str, List[str]],
    by_id: Dict[str, dict],
) -> bool:
    """Allow document-order continuation only when source structure supports it."""
    if str(node.get("hierarchy_kind") or "").strip().lower() == "bracketed_node":
        return False
    if (
        str(node.get("hierarchy_kind") or "").strip().lower()
        == "source_completion"
    ):
        return False
    sid = _nid(node)
    parent_id = parent_of.get(sid, "")
    source = " ".join(
        str(node.get(key) or "")
        for key in ("source_body", "node_key_info", "instruction", "node_name")
    )
    if _STOP_EVIDENCE_RE.search(source):
        return False
    if parent_id and parent_of.get(hub, "") == parent_id:
        parent = by_id.get(parent_id) or {}
        if str(parent.get("child_relation") or "") == "sequence":
            return True
    if not parent_id and not parent_of.get(hub, ""):
        return True
    target = by_id.get(hub) or {}
    if node_is_explicit_end(target):
        return True
    return bool(_PROGRESS_EVIDENCE_RE.search(source))


def _implicit_continue_condition(node: dict, hub: dict) -> str:
    if node_is_explicit_end(hub):
        condition = _derive_branch_condition(node)
        if condition and condition != "客户或系统结果匹配当前分支":
            return condition
        completion = _completion_condition_from_node(node)
        return completion or "系统已满足当前流程的收尾条件"
    completion = _completion_condition_from_node(node)
    if completion:
        return completion
    condition = _derive_branch_condition(hub)
    if condition and condition != "客户或系统结果匹配当前分支":
        return condition
    return "系统已满足继续推进到下一状态的条件"


def _condition_key(value: Any) -> str:
    return re.sub(r"[\s，,。；;：:（）()‘’“”'\"]+", "", str(value or "")).lower()


def _next_hierarchy_continuation(
    sid: str,
    *,
    parent_of: Dict[str, str],
    children: Dict[str, List[str]],
    by_id: Dict[str, dict],
    level1: List[str],
) -> str:
    """Find the continuation after a leaf, respecting branch vs sequence groups."""
    current = sid
    guard = 0
    while guard < 32:
        guard += 1
        parent_id = parent_of.get(current, "")
        if not parent_id:
            if current in level1:
                index = level1.index(current)
                return level1[index + 1] if index + 1 < len(level1) else ""
            return ""
        siblings = children.get(parent_id) or []
        parent = by_id.get(parent_id) or {}
        relation = str(parent.get("child_relation") or "branch")
        if relation == "sequence" and current in siblings:
            index = siblings.index(current)
            if index + 1 < len(siblings):
                return siblings[index + 1]
        current = parent_id
    return ""


def _ensure_source_terminal_sinks(
    nodes: List[dict],
) -> Tuple[List[dict], Dict[str, str]]:
    """Materialize source-backed sinks for inline end/handoff outcomes."""
    required: Dict[str, List[str]] = {}
    for node in nodes:
        reference_conditions = {
            _condition_key(edge.get("condition"))
            for edge in node.get("reference_edges") or []
            if isinstance(edge, dict)
        }
        for branch in node.get("terminal_branches") or []:
            if not isinstance(branch, dict):
                continue
            if _condition_key(branch.get("condition")) in reference_conditions:
                continue
            terminal_class = str(branch.get("terminal_class") or "").strip()
            if terminal_class in {"end", "handoff"}:
                required.setdefault(terminal_class, []).append(
                    str(branch.get("evidence") or branch.get("condition") or "").strip()
                )

    sinks: Dict[str, str] = {}
    for node in nodes:
        if str(node.get("hierarchy_kind") or "") not in {
            "semantic_terminal",
            "source_terminal",
        }:
            continue
        terminal_class = str(node.get("semantic_terminal_class") or "").strip()
        if not terminal_class:
            blob = " ".join(
                str(node.get(key) or "") for key in ("node_name", "instruction", "source_body")
            )
            terminal_class = "handoff" if re.search(r"转(?:接)?人工|人工处理", blob) else "end"
        if terminal_class in required:
            sinks[terminal_class] = _nid(node)

    numeric_ids = [
        int(match.group(1))
        for node in nodes
        for match in [re.fullmatch(r"node_(\d+)", _nid(node))]
        if match
    ]
    next_number = max(numeric_ids, default=0) + 1
    for terminal_class in ("handoff", "end"):
        if terminal_class not in required or terminal_class in sinks:
            continue
        node_id = f"node_{next_number:03d}"
        next_number += 1
        evidence = "；".join(item for item in required[terminal_class] if item)[:500]
        if terminal_class == "handoff":
            name = "条件分支转人工处理"
            instruction = "命中原 SOP 的转人工条件时，执行转人工处理并呈现原节点规定的提示话术。"
        else:
            name = "条件分支礼貌结束"
            instruction = "命中原 SOP 的结束条件时，播报原节点规定的结束话术并结束本轮对话。"
        nodes.append(
            {
                "node_id": node_id,
                "node_name": name,
                "title": name,
                "node_key_info": evidence or instruction,
                "instruction": instruction,
                "source_body": evidence or instruction,
                "section_path": f"semantic_terminal_{terminal_class}",
                "level": 1,
                "hierarchy_kind": "semantic_terminal",
                "semantic_role": "terminal",
                "semantic_terminal_class": terminal_class,
                "synthetic_source_backed": True,
                "is_end_state": True,
                "transitions": [],
            }
        )
        sinks[terminal_class] = node_id
    return nodes, sinks


def _ensure_source_outcome_sinks(
    nodes: List[dict],
) -> Tuple[List[dict], Dict[Tuple[str, str], str]]:
    """Materialize source-backed stop/external outcomes owned by mixed states."""
    required: List[Tuple[dict, dict]] = []
    for node in nodes:
        outcomes = [
            item for item in (node.get("branch_outcomes") or []) if isinstance(item, dict)
        ]
        has_other_path = bool(node.get("reference_edges") or node.get("terminal_branches")) or any(
            str(item.get("outcome_type") or "") == "continue" for item in outcomes
        )
        if not has_other_path:
            continue
        for outcome in outcomes:
            if str(outcome.get("outcome_type") or "") in {"stop", "external"}:
                required.append((node, outcome))

    numeric_ids = [
        int(match.group(1))
        for node in nodes
        for match in [re.fullmatch(r"node_(\d+)", _nid(node))]
        if match
    ]
    next_number = max(numeric_ids, default=0) + 1
    sinks: Dict[Tuple[str, str], str] = {}
    for source_node, outcome in required:
        source_id = _nid(source_node)
        outcome_id = str(outcome.get("outcome_id") or "").strip()
        key = (source_id, outcome_id)
        existing = next(
            (
                node
                for node in nodes
                if str(node.get("source_outcome_id") or "").strip() == outcome_id
                and str(node.get("source_outcome_node_id") or "").strip() == source_id
            ),
            None,
        )
        if existing:
            sinks[key] = _nid(existing)
            continue
        node_id = f"node_{next_number:03d}"
        next_number += 1
        condition = str(outcome.get("condition") or "").strip()
        action = str(outcome.get("action") or "").strip()
        short_condition = re.sub(r"^(?:若|如果|如|当)\s*", "", condition).strip()
        short_condition = re.split(r"[，,。；;：:]", short_condition, maxsplit=1)[0][:28]
        name = f"{short_condition or '来源分支'}处理结果"
        instruction = action or "执行来源明确的分支动作后停止当前业务路径。"
        nodes.append(
            {
                "node_id": node_id,
                "node_name": name,
                "title": name,
                "node_key_info": str(outcome.get("evidence") or instruction),
                "instruction": instruction,
                "source_body": str(outcome.get("evidence") or instruction),
                "section_path": f"semantic_outcome_{node_id}",
                "level": 1,
                "hierarchy_kind": "semantic_outcome_terminal",
                "semantic_role": "terminal",
                "semantic_terminal_class": str(outcome.get("outcome_type") or "stop"),
                "source_outcome_id": outcome_id,
                "source_outcome_node_id": source_id,
                "synthetic_source_backed": True,
                "is_end_state": True,
                "transitions": [],
            }
        )
        sinks[key] = node_id
    return nodes, sinks


def _has_explicit_branch_list_topology(nodes: List[dict]) -> bool:
    if not nodes or not any(node.get("transitions") for node in nodes):
        return False
    ids = {_nid(node) for node in nodes}
    if len(ids) != len(nodes) or not all(
        str(node.get("hierarchy_kind") or "") == "bracketed_node" for node in nodes
    ):
        return False
    return all(
        isinstance(edge, dict)
        and str(edge.get("target_state_id") or edge.get("to") or "") in ids
        for node in nodes for edge in (node.get("transitions") or [])
    )


def apply_deterministic_hierarchy_transitions(
    refined_sop: Dict[str, Any],
    *,
    structure_mode: str = "auto",
) -> Dict[str, Any]:
    """对层级主 SOP 写入确定性 transitions；非层级原样返回。"""
    if not isinstance(refined_sop, dict):
        return refined_sop
    settings = hierarchy_graph_settings()
    if not bool(settings.get("enabled", True)):
        return refined_sop
    out = dict(refined_sop)
    nodes = [dict(n) for n in (out.get("main_sop_nodes") or []) if isinstance(n, dict)]
    if _has_explicit_branch_list_topology(nodes):
        out["main_sop_nodes"] = nodes
        return out
    if not is_hierarchical_main_sop(nodes, structure_mode=structure_mode):
        return refined_sop
    parser_edge_sources = {"sop_explicit_prose_route", "sop_explicit_branch_list"}
    source_contract_edges = {
        _nid(node): [
            dict(edge)
            for edge in (node.get("transitions") or [])
            if isinstance(edge, dict)
            and (
                str(edge.get("source") or "") == "source_contract"
                or (
                    str(edge.get("source") or "") in parser_edge_sources
                    and str(edge.get("evidence") or "").strip()
                )
            )
        ]
        for node in nodes
        if _nid(node)
    }

    from .sop_hierarchy_semantics import annotate_hierarchy_semantics

    nodes, semantic_diagnostics = annotate_hierarchy_semantics(nodes)
    nodes, terminal_sinks = _ensure_source_terminal_sinks(nodes)
    nodes, outcome_sinks = _ensure_source_outcome_sinks(nodes)

    by_id = {_nid(n): n for n in nodes if _nid(n)}
    by_section = {
        str(n.get("section_path") or "").strip(): n
        for n in nodes
        if str(n.get("section_path") or "").strip()
    }
    valid_ids = set(by_id)
    children = _children_map(nodes)
    parent_of = {
        cid: pid for pid, kids in children.items() for cid in kids if cid in valid_ids
    }
    level1 = _level1_ids(nodes)
    if not level1:
        level1 = [_nid(n) for n in nodes if _nid(n)]

    # Keep prior conditions as a set per target. A single target may represent
    # several distinct customer outcomes and must not collapse those branches.
    prior_cond: Dict[str, Dict[str, List[str]]] = {}
    for n in nodes:
        sid = _nid(n)
        for t in normalize_planned_transitions(
            n.get("transitions"), valid_ids=valid_ids, self_id=sid
        ):
            if _is_invalid_transition_condition(t.get("condition")):
                continue
            bucket = prior_cond.setdefault(sid, {}).setdefault(
                t["target_state_id"],
                [],
            )
            if t["condition"] not in bucket:
                bucket.append(t["condition"])

    for n in nodes:
        sid = _nid(n)
        if not sid:
            continue
        kids = children.get(sid) or []
        reference_edges: List[Dict[str, str]] = []
        for ref in n.get("reference_edges") or []:
            if not isinstance(ref, dict):
                continue
            target_section = str(ref.get("target_section_path") or "").strip()
            target_node = by_section.get(target_section) or {}
            target_id = _nid(target_node)
            if not target_id or target_id == sid:
                continue
            source_condition = str(ref.get("condition") or "").strip()
            prior_conditions = prior_cond.get(sid, {}).get(target_id) or []
            condition = source_condition
            if _is_invalid_transition_condition(condition):
                condition = next(
                    (
                        value
                        for value in prior_conditions
                        if not _is_invalid_transition_condition(value)
                    ),
                    "",
                )
            if not condition:
                condition = _condition_for_continue(target_node)
            condition = _repair_source_transition_condition(
                condition,
                source_node=n,
                target_node=target_node,
            )
            reference_edges = upsert_planned_transition(
                reference_edges,
                target=target_id,
                condition=condition,
            )
        reference_edges = [
            {**edge, "source": "semantic_explicit_reference"}
            for edge in reference_edges
        ]
        terminal_edges: List[Dict[str, str]] = []
        reference_conditions = {
            _condition_key(edge.get("condition")) for edge in reference_edges
        }
        for branch in n.get("terminal_branches") or []:
            if not isinstance(branch, dict):
                continue
            terminal_class = str(branch.get("terminal_class") or "").strip()
            target_id = terminal_sinks.get(terminal_class, "")
            condition = str(branch.get("condition") or "").strip()
            if not target_id or not condition:
                continue
            # An explicit "进入结束流程" reference is not an immediate sink.
            if _condition_key(condition) in reference_conditions:
                continue
            if str((by_id.get(target_id) or {}).get("hierarchy_kind") or "") == "source_terminal":
                condition = next(
                    iter(prior_cond.get(sid, {}).get(target_id) or []),
                    condition,
                )
            if not any(
                str(edge.get("target_state_id") or "") == target_id
                and _condition_key(edge.get("condition")) == _condition_key(condition)
                for edge in terminal_edges
            ):
                terminal_edges.append(
                    {
                        "target_state_id": target_id,
                        "condition": condition,
                        "source": "semantic_terminal_branch",
                    }
                )
        outcome_edges: List[Dict[str, str]] = []
        for outcome in n.get("branch_outcomes") or []:
            if not isinstance(outcome, dict):
                continue
            outcome_type = str(outcome.get("outcome_type") or "").strip()
            condition = str(outcome.get("condition") or "").strip()
            outcome_id = str(outcome.get("outcome_id") or "").strip()
            target_id = ""
            if outcome_type == "continue":
                target_id = _next_hierarchy_continuation(
                    sid,
                    parent_of=parent_of,
                    children=children,
                    by_id=by_id,
                    level1=level1,
                )
            elif outcome_type in {"stop", "external"}:
                target_id = outcome_sinks.get((sid, outcome_id), "")
            if target_id and target_id != sid and target_id in valid_ids and condition:
                outcome_edges.append(
                    {
                        "target_state_id": target_id,
                        "condition": condition,
                        "source": f"semantic_outcome_{outcome_type}",
                    }
                )
        if kids:
            n["is_end_state"] = False
            edges: List[Dict[str, str]] = []
            relation = str(n.get("child_relation") or "branch")
            child_owned_routing = _container_children_route_each_other(
                kids,
                by_id=by_id,
                by_section=by_section,
            )
            selected_kids = (
                kids[:1]
                if relation == "sequence" or child_owned_routing
                else kids
            )
            for kid in selected_kids:
                child = by_id.get(kid) or {}
                prior_conditions = prior_cond.get(sid, {}).get(kid) or []
                child_name = str(child.get("node_name") or "").strip()
                cond = next(
                    (value for value in prior_conditions if child_name and child_name in value),
                    next(iter(prior_conditions), ""),
                )
                if not cond:
                    cond = (
                        _condition_for_continue(child)
                        if relation == "sequence" or child_owned_routing
                        else _derive_branch_condition(child)
                    )
                edges = upsert_planned_transition(edges, target=kid, condition=cond)
            for edge in [*reference_edges, *terminal_edges, *outcome_edges]:
                edges = upsert_planned_transition(
                    edges,
                    target=str(edge.get("target_state_id") or ""),
                    condition=str(edge.get("condition") or ""),
                )
            n["transitions"] = [
                {
                    **e,
                    "source": (
                        "semantic_terminal_branch"
                        if any(
                            str(ref.get("target_state_id") or "")
                            == str(e.get("target_state_id") or "")
                            for ref in terminal_edges
                        )
                        else (
                            "semantic_explicit_reference"
                            if any(
                                str(ref.get("target_state_id") or "")
                                == str(e.get("target_state_id") or "")
                                for ref in reference_edges
                            )
                            else (
                                next(
                                    (
                                        str(ref.get("source") or "")
                                        for ref in outcome_edges
                                        if str(ref.get("target_state_id") or "")
                                        == str(e.get("target_state_id") or "")
                                    ),
                                    "",
                                )
                                or e.get("source")
                                or "hierarchy_branch"
                            )
                        )
                    ),
                }
                for e in edges
            ]
            continue

        # Explicit declaration/reference evidence always wins over document order.
        if reference_edges or terminal_edges or outcome_edges:
            combined_edges = [*reference_edges, *terminal_edges, *outcome_edges]
            if (
                terminal_edges
                and not reference_edges
                and not node_is_explicit_end(n)
                and str(n.get("hierarchy_kind") or "").strip().lower()
                != "source_completion"
            ):
                hub = _next_hierarchy_continuation(
                    sid,
                    parent_of=parent_of,
                    children=children,
                    by_id=by_id,
                    level1=level1,
                )
                if hub and hub != sid and hub in valid_ids:
                    condition = next(
                        iter(prior_cond.get(sid, {}).get(hub) or []),
                        "",
                    )
                    if not condition:
                        terminal_text = " ".join(
                            str(edge.get("condition") or "") for edge in terminal_edges
                        )
                        if "无进一步" in terminal_text:
                            condition = "客户有进一步询问或愿意继续沟通"
                        else:
                            condition = f"未命中终止条件，继续进入「{str((by_id.get(hub) or {}).get('node_name') or hub)}」"
                    combined_edges.append(
                        {
                            "target_state_id": hub,
                            "condition": condition,
                            "source": "semantic_terminal_complement",
                        }
                    )
            n["transitions"] = combined_edges
            continue

        if any(
            str(edge.get("source") or "") in parser_edge_sources
            for edge in source_contract_edges.get(sid) or []
        ):
            n["transitions"] = []
            continue

        # 叶子
        if node_is_explicit_end(n):
            # 真出口：无出边（多终态合法）；软收口留给 P0
            n["transitions"] = []
            continue

        hub = _next_hierarchy_continuation(
            sid,
            parent_of=parent_of,
            children=children,
            by_id=by_id,
            level1=level1,
        )
        if not hub or hub == sid or hub not in valid_ids:
            n["transitions"] = []
            continue
        if not _allows_implicit_continue(
            n,
            hub,
            parent_of=parent_of,
            children=children,
            by_id=by_id,
        ):
            n["transitions"] = []
            continue
        hub_prior_conditions = prior_cond.get(sid, {}).get(hub) or []
        cond = next(iter(hub_prior_conditions), "") or _condition_for_continue(
            by_id.get(hub) or {}
        )
        implicit_condition = False
        if parent_of.get(hub) and parent_of.get(hub) == parent_of.get(sid):
            parent = by_id.get(parent_of.get(sid)) or {}
            if str(parent.get("child_relation") or "") == "sequence":
                # A prior LLM edge may have used this target for a different
                # branch. Ordered siblings derive their condition from source.
                cond = _derive_branch_condition(by_id.get(hub) or {})
        elif not hub_prior_conditions:
            cond = _implicit_continue_condition(n, by_id.get(hub) or {})
            implicit_condition = True
            semantic_diagnostics.append(
                {
                    "code": "IMPLICIT_CONTINUE_CONDITION",
                    "severity": "advisory",
                    "source_node_id": sid,
                    "target_node_id": hub,
                    "condition": cond,
                    "message": "来源只证明阶段顺序，未证明具体客户回应；使用动作完成型中性条件。",
                }
            )
        n["transitions"] = [
            {
                "target_state_id": hub,
                "condition": cond,
                "source": (
                    "hierarchy_implicit_continue"
                    if implicit_condition
                    else "hierarchy_continue"
                ),
            }
        ]

    for node in nodes:
        sid = _nid(node)
        if node.get("is_end_state") is True:
            continue
        edges = [dict(edge) for edge in (node.get("transitions") or []) if isinstance(edge, dict)]
        for protected in source_contract_edges.get(sid) or []:
            target = str(protected.get("target_state_id") or "").strip()
            condition = str(protected.get("condition") or "").strip()
            if target not in valid_ids or target == sid or _is_invalid_transition_condition(condition):
                continue
            if not any(
                str(edge.get("target_state_id") or "") == target
                and _condition_key(edge.get("condition")) == _condition_key(condition)
                for edge in edges
            ):
                edges.append(protected)
        node["transitions"] = edges

    # Parser-confirmed routes are authoritative even when semantic annotation
    # did not materialize a matching reference edge. Preserve them after all
    # implicit continuation decisions have been compiled.
    for node in nodes:
        sid = _nid(node)
        if not sid:
            continue
        preserved = source_contract_edges.get(sid) or []
        if not preserved:
            continue
        edges = [
            dict(edge)
            for edge in (node.get("transitions") or [])
            if isinstance(edge, dict)
        ]
        for edge in preserved:
            target = str(edge.get("target_state_id") or "")
            condition = str(edge.get("condition") or "")
            if not target or not condition:
                continue
            if not any(
                str(existing.get("target_state_id") or "") == target
                and _condition_key(existing.get("condition")) == _condition_key(condition)
                for existing in edges
            ):
                edges.append(dict(edge))
        node["transitions"] = edges

    nodes = _ensure_numbered_children_inbound(
        nodes,
        children=children,
        by_id=by_id,
        prior_cond=prior_cond,
    )

    # 主阶段若只有子分流、自身不应再被当成终态清空——已处理
    out["main_sop_nodes"] = nodes
    out["semantic_diagnostics"] = semantic_diagnostics
    notes = list(out.get("assembly_notes") or []) if isinstance(out.get("assembly_notes"), list) else []
    notes.append("hierarchy_deterministic_graph:applied")
    notes.append("hierarchy_semantic_compiler:v1")
    out["assembly_notes"] = notes
    logger.info(
        "hierarchy_graph: applied deterministic transitions nodes=%s level1=%s",
        len(nodes),
        len(level1),
    )
    return out


def lock_hierarchy_transitions_onto_states(
    states: List[dict],
    backbone_nodes: List[dict] | None = None,
    *,
    structure_mode: str = "auto",
) -> Tuple[List[dict], Dict[str, Any]]:
    """写盘前最终加锁：用确定性层级拓扑覆盖 states 出边，保留同目标 condition 文案。

    Returns:
        (states, meta) meta 含 applied/changed/reachable 等。
    """
    meta: Dict[str, Any] = {"applied": False, "changed": 0}
    items = [deepcopy(s) for s in (states or []) if isinstance(s, dict)]
    if not items:
        return states, meta
    original_items = deepcopy(items)

    bb = [n for n in (backbone_nodes or []) if isinstance(n, dict)]
    bb_by_id = {_nid(n): n for n in bb if _nid(n)}
    if _has_explicit_branch_list_topology(bb):
        changed = 0
        for state in items:
            source = bb_by_id.get(_nid(state))
            if source is None:
                continue
            edges = [deepcopy(edge) for edge in (source.get("transitions") or [])]
            if state.get("transitions") != edges:
                changed += 1
            state["transitions"] = edges
            state["is_end_state"] = source.get("is_end_state") is True
        meta.update({"applied": True, "changed": changed, "reason": "explicit_branch_list"})
        return items, meta

    # Recompile from the immutable source backbone when available. Rebuilding
    # from sanitized states loses semantic terminal metadata and used to create
    # a new sink id that was then dropped as dangling.
    if is_hierarchical_main_sop(bb, structure_mode=structure_mode):
        nodes = [dict(node) for node in bb]
        # The backbone owns topology, but Step3/Step8 may already have
        # supplied source-backed condition repairs on the runtime states.
        # Carry those contracts into the deterministic recompilation instead
        # of silently replacing them with a child-name sequence condition.
        state_by_id = {
            str(item.get("state_id") or item.get("node_id") or "").strip(): item
            for item in items
            if isinstance(item, dict)
            and str(item.get("state_id") or item.get("node_id") or "").strip()
        }
        confirmed_parser_sources = {
            "sop_explicit_prose_route",
            "sop_explicit_branch_list",
        }
        confirmed_branch_parents = {
            _nid(node)
            for node in nodes
            if sum(
                1
                for edge in node.get("transitions") or []
                if isinstance(edge, dict)
                and edge.get("source") == "sop_explicit_branch_list"
                and str(edge.get("evidence") or "").strip()
            ) >= 2
        }
        sibling_ids_by_parent: Dict[str, set[str]] = {}
        for node in nodes:
            parent_id = str(node.get("parent_node_id") or "")
            if parent_id in confirmed_branch_parents:
                sibling_ids_by_parent.setdefault(parent_id, set()).add(_nid(node))
        for node in nodes:
            state = state_by_id.get(_nid(node))
            if not state:
                continue
            confirmed = [
                dict(edge)
                for edge in node.get("transitions") or []
                if isinstance(edge, dict)
                and str(edge.get("source") or "") in confirmed_parser_sources
                and str(edge.get("evidence") or "").strip()
            ]
            repaired = [
                dict(edge)
                for edge in (state.get("transitions") or [])
                if isinstance(edge, dict)
            ]
            if repaired:
                confirmed_targets = {
                    str(edge.get("target_state_id") or "") for edge in confirmed
                }
                parent_id = str(node.get("parent_node_id") or "")
                sibling_ids = sibling_ids_by_parent.get(parent_id, set())
                node["transitions"] = confirmed + [
                    edge
                    for edge in repaired
                    if str(edge.get("target_state_id") or "") not in confirmed_targets
                    and not (
                        str(edge.get("target_state_id") or "") in sibling_ids
                        and str(edge.get("source") or "")
                        in {"hierarchy_continue", "hierarchy_implicit_continue"}
                    )
                ]
    else:
        nodes = []
        for st in items:
            sid = str(st.get("state_id") or st.get("node_id") or "").strip()
            if not sid:
                continue
            seed = dict(bb_by_id.get(sid) or {})
            node = {
                **seed,
                "node_id": sid,
                "node_name": st.get("state_name") or seed.get("node_name") or sid,
                "state_name": st.get("state_name") or seed.get("node_name") or sid,
                "instruction": st.get("instruction") or seed.get("instruction") or "",
                "node_key_info": st.get("node_key_info") or seed.get("node_key_info") or "",
                "exit_condition": st.get("exit_condition") or seed.get("exit_condition") or "",
                "transitions": list(st.get("transitions") or []),
            }
            for key in ("parent_node_id", "section_path", "level", "hierarchy_kind"):
                if st.get(key) not in (None, "") and not node.get(key):
                    node[key] = st.get(key)
            nodes.append(node)

    if not is_hierarchical_main_sop(nodes, structure_mode=structure_mode):
        meta["reason"] = "not_hierarchical"
        return states, meta

    refined = apply_deterministic_hierarchy_transitions(
        {"main_sop_nodes": nodes},
        structure_mode=structure_mode,
    )
    refined_nodes = [
        node for node in (refined.get("main_sop_nodes") or []) if isinstance(node, dict)
    ]
    item_ids = {
        str(item.get("state_id") or item.get("node_id") or "").strip()
        for item in items
        if str(item.get("state_id") or item.get("node_id") or "").strip()
    }
    added_synthetic: List[str] = []
    for node in refined_nodes:
        sid = _nid(node)
        if sid in item_ids or not str(node.get("hierarchy_kind") or "").startswith("semantic_"):
            continue
        items.append(
            {
                "state_id": sid,
                "state_name": str(node.get("node_name") or sid),
                "instruction": str(node.get("instruction") or node.get("node_key_info") or ""),
                "node_key_info": str(node.get("node_key_info") or node.get("instruction") or ""),
                "description": "",
                "exit_condition": "",
                "transitions": [],
                "is_end_state": True,
            }
        )
        item_ids.add(sid)
        added_synthetic.append(sid)
    refined_ids = {_nid(node) for node in refined_nodes if _nid(node)}
    locked = {
        _nid(n): normalize_planned_transitions(
            n.get("transitions"),
            valid_ids=refined_ids,
            self_id=_nid(n),
        )
        for n in refined_nodes
        if _nid(n)
    }
    changed = 0
    audit_edges: List[Dict[str, Any]] = []
    child_parents = {
        str(node.get("parent_node_id") or "").strip()
        for node in refined_nodes
        if str(node.get("parent_node_id") or "").strip()
    }
    child_parents.update(
        str(item.get("parent_node_id") or "").strip()
        for item in items
        if str(item.get("parent_node_id") or "").strip()
    )
    for st in items:
        sid = str(st.get("state_id") or "").strip()
        if sid not in locked:
            continue
        before = normalize_planned_transitions(
            st.get("transitions"),
            valid_ids=set(locked.keys()),
            self_id=sid,
        )
        after = [dict(edge) for edge in locked[sid]]
        dropped_targets = {
            str(value)
            for value in (st.get("_graph_completion_dropped_targets") or [])
            if str(value)
        }
        if dropped_targets:
            after = [
                edge
                for edge in after
                if str(edge.get("target_state_id") or "") not in dropped_targets
            ]
        protected_sources = {
            "step3_graph_completion",
            "step8_graph_polish",
            "source_contract",
            "source_contract_condition_lock",
            "target_state_semantics",
            "sop_explicit_prose_route",
            "sop_explicit_branch_list",
        }
        for prior in before:
            if str(prior.get("source") or "") not in protected_sources:
                continue
            if (
                str(prior.get("source") or "") == "source_contract_condition_lock"
                and not str(prior.get("evidence") or "").strip()
            ):
                continue
            if _is_invalid_transition_condition(prior.get("condition")):
                continue
            target = str(prior.get("target_state_id") or "")
            if not target or target in dropped_targets:
                continue
            prior_condition_key = _condition_key(prior.get("condition"))
            matched = False
            for edge in after:
                if str(edge.get("target_state_id") or "") != target:
                    continue
                if _condition_key(edge.get("condition")) != prior_condition_key:
                    continue
                edge["source"] = str(prior.get("source") or edge.get("source") or "")
                matched = True
                break
            if not matched:
                after.append(dict(prior))
        if st.get("_graph_completion_terminal_override") is True:
            after = []
        before_tgts = {t.get("target_state_id") for t in before}
        after_tgts = {t.get("target_state_id") for t in after}
        if before_tgts != after_tgts or len(before) != len(after):
            changed += 1
        # 补 source 标记，便于审计
        stamped = []
        for t in after:
            e = dict(t)
            if not e.get("source"):
                e["source"] = "hierarchy_lock"
            stamped.append(e)
            audit_edges.append(
                {
                    "from_state_id": sid,
                    "target_state_id": str(e.get("target_state_id") or ""),
                    "condition": str(e.get("condition") or ""),
                    "source": str(e.get("source") or "hierarchy_lock"),
                    "evidence": "source_hierarchy",
                    "applied": True,
                }
            )
        st["transitions"] = stamped
        # 多终态：显式终态不要被标成唯一 is_end；有编号子节点的父级不是终态
        if st.get("_graph_completion_terminal_override") is True:
            st["is_end_state"] = True
        elif sid in child_parents or st.get("_graph_completion_terminal_override") is False:
            st["is_end_state"] = False
        elif not stamped:
            st["is_end_state"] = True
        elif st.get("is_end_state") and stamped:
            st.pop("is_end_state", None)
        st.pop("_graph_completion_dropped_targets", None)
        st.pop("_graph_completion_terminal_override", None)

    conn = validate_main_journey_connectivity(items, id_key="state_id")
    if not conn.get("passed"):
        # A separate orphan can reject the whole topology rewrite. Preserve
        # independently evidenced source routes on the original healthy graph.
        original_conn = validate_main_journey_connectivity(original_items, id_key="state_id")
        if original_conn.get("passed"):
            fallback = deepcopy(original_items)
            fallback_by_id = {
                str(state.get("state_id") or ""): state for state in fallback
            }
            source_edges = []
            for node in bb:
                source_id = _nid(node)
                state = fallback_by_id.get(source_id)
                if not state or state.get("is_end_state") is True:
                    continue
                for edge in node.get("transitions") or []:
                    if not isinstance(edge, dict) or str(edge.get("source") or "") not in {
                        "sop_explicit_prose_route", "sop_explicit_branch_list"
                    } or not str(edge.get("evidence") or "").strip():
                        continue
                    target = str(edge.get("target_state_id") or "").strip()
                    condition = str(edge.get("condition") or "").strip()
                    if (
                        target not in fallback_by_id
                        or target == source_id
                        or _is_low_signal_transition_condition(condition)
                        or not _has_balanced_condition_delimiters(condition)
                        or bool(_ROUTE_ONLY_CONDITION_RE.fullmatch(condition))
                    ):
                        continue
                    existing = state.get("transitions") or []
                    condition_key = _condition_key(condition)
                    if any(
                        _condition_key(item.get("condition")) == condition_key
                        for item in existing if isinstance(item, dict)
                    ):
                        continue
                    state.setdefault("transitions", []).append(dict(edge))
                    source_edges.append({
                        "from_state_id": source_id,
                        "target_state_id": target,
                        "condition": condition,
                        "source": edge["source"],
                        "evidence": "source_hierarchy",
                        "source_quote": edge["evidence"],
                        "applied": True,
                    })
            fallback_conn = validate_main_journey_connectivity(fallback, id_key="state_id")
            if source_edges and fallback_conn.get("passed"):
                meta.update({
                    "applied": True,
                    "attempted": True,
                    "changed": len({edge["from_state_id"] for edge in source_edges}),
                    "reason": "source_routes_preserved_after_connectivity_regression",
                    "connectivity_passed": True,
                    "reachable_ratio": fallback_conn.get("reachable_ratio"),
                    "connectivity_issues": [],
                    "edges": source_edges,
                })
                return fallback, meta
        meta.update(
            {
                "applied": False,
                "attempted": True,
                "changed": changed,
                "reason": "connectivity_regression",
                "added_synthetic": added_synthetic,
                "reachable_ratio": conn.get("reachable_ratio"),
                "connectivity_passed": False,
                "connectivity_issues": conn.get("issues") or [],
                "attempted_edges": audit_edges,
            }
        )
        for item in original_items:
            item.pop("_graph_completion_dropped_targets", None)
            item.pop("_graph_completion_terminal_override", None)
        return original_items, meta
    meta.update(
        {
            "applied": True,
            "changed": changed,
            "added_synthetic": added_synthetic,
            "reachable_ratio": conn.get("reachable_ratio"),
            "connectivity_passed": conn.get("passed"),
            "connectivity_issues": conn.get("issues") or [],
            "edges": audit_edges,
        }
    )
    logger.info(
        "hierarchy_lock: changed=%s reachable=%s/%s passed=%s",
        changed,
        conn.get("reachable"),
        conn.get("total"),
        conn.get("passed"),
    )
    return items, meta


def validate_main_journey_connectivity(
    states_or_nodes: List[dict],
    *,
    id_key: str = "state_id",
) -> Dict[str, Any]:
    """统一连通性校验：可达率、非终态出度、伪终态吸边。"""
    items = [s for s in (states_or_nodes or []) if isinstance(s, dict)]
    if not items:
        return {"passed": False, "issues": ["empty_states"], "reachable_ratio": 0.0}

    def _id(s: dict) -> str:
        return str(s.get(id_key) or s.get("node_id") or s.get("state_id") or "").strip()

    ids = [_id(s) for s in items if _id(s)]
    id_set = set(ids)
    entry = ids[0] if ids else ""
    outs: Dict[str, List[str]] = {i: [] for i in ids}
    indeg: Dict[str, int] = {i: 0 for i in ids}
    for s in items:
        sid = _id(s)
        for t in s.get("transitions") or []:
            if not isinstance(t, dict):
                continue
            tgt = str(
                t.get("target_state_id") or t.get("target") or t.get("to") or ""
            ).strip()
            if not tgt or tgt not in id_set:
                continue
            outs[sid].append(tgt)
            indeg[tgt] = indeg.get(tgt, 0) + 1

    seen: Set[str] = set()
    stack = [entry] if entry else []
    while stack:
        u = stack.pop()
        if u in seen:
            continue
        seen.add(u)
        stack.extend(outs.get(u) or [])

    issues: List[str] = []
    unreachable = sorted(id_set - seen)
    if unreachable:
        issues.append(f"unreachable:{','.join(unreachable[:16])}")

    empty_mid: List[str] = []
    for s in items:
        sid = _id(s)
        if sid == entry:
            continue
        if not outs.get(sid):
            if node_is_explicit_end(s) or node_allows_p0_close(s):
                continue
            # 列表最后一项允许无出边
            if sid == ids[-1]:
                continue
            empty_mid.append(sid)
    if empty_mid:
        issues.append(f"nonterminal_empty_out:{','.join(empty_mid[:12])}")

    total_edges = sum(len(v) for v in outs.values())
    if total_edges >= 6:
        sink_id, sink_in = max(indeg.items(), key=lambda x: x[1])
        if sink_in >= max(5, int(total_edges * 0.45)):
            issues.append(f"universal_sink:{sink_id}:indeg={sink_in}/edges={total_edges}")

    ratio = (len(seen) / len(id_set)) if id_set else 0.0
    return {
        "passed": not issues,
        "issues": issues,
        "reachable_ratio": round(ratio, 3),
        "reachable": len(seen),
        "total": len(id_set),
        "unreachable": unreachable,
    }
