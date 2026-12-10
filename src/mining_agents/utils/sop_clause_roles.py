"""High-precision clause roles for flat SOP planning.

The classifier deliberately handles only strong signals. Ambiguous clauses stay
as flow steps so existing Journey coverage is preserved.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence


_CLAUSE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_GLOBAL_PREFIX_RE = re.compile(
    r"^(?:全局|全过程|全流程|所有环节|各环节|任何情况下|统一要求|通用要求)"
)
_CONSTRAINT_PREDICATE_RE = re.compile(
    r"(必须|须|不得|禁止|严禁|务必|应当|确保|只允许|不允许|不可)"
)
_FLOW_ACTION_RE = re.compile(
    r"(问候|确认|询问|探询|收集|核验|校验|检索|匹配|推荐|介绍|解释|说明|输出|告知|"
    r"引导|预约|申请|办理|提交|登记|记录|创建工单|转人工|转接|处理|排查|"
    r"人工升级|工单创建|判断|选择|领取|结束|收尾|解答|澄清|挽留|唤醒|回呼)"
)
_CONDITIONAL_RE = re.compile(
    r"(?:^|[\s，,；;。])(?:若|如果|如|当|对于)|否则|分别|并列|分支|"
    r"不同(?:情况|类型)|对应(?:渠道|情况|类型|路径|处理)"
)
_SEQUENCE_INVARIANT_RE = re.compile(
    r"(?:严格)?按.{0,60}(?:顺序|依次).{0,30}(?:执行|进行)|不得跳步|禁止跳步"
)
_DEDICATED_TERMINAL_ACTION_RE = re.compile(
    r"(转人工|人工转接|人工服务|人工客服|工单创建|创建工单|拒绝办理|不再联系)"
)
_HANDOFF_CONSTRAINT_RE = re.compile(
    r"(?:转人工|转接人工|人工服务).{0,20}(?:必须|须|不得|创建工单|记录|可追溯)"
)


def split_flat_clauses(text: str) -> List[str]:
    return [
        part.strip(" ，,、")
        for part in _CLAUSE_SPLIT_RE.split(str(text or ""))
        if len(re.sub(r"\s+", "", part or "")) >= 4
    ]


def classify_sop_clause(text: str) -> Dict[str, Any]:
    """Classify one clause without guessing ambiguous business semantics."""
    value = str(text or "").strip(" ，,、：:。；;")
    global_prefix = bool(_GLOBAL_PREFIX_RE.search(value))
    has_constraint = bool(_CONSTRAINT_PREDICATE_RE.search(value))
    has_flow_action = bool(_FLOW_ACTION_RE.search(value))

    if _SEQUENCE_INVARIANT_RE.search(value):
        return {
            "role": "JOURNEY_CONSTRAINT",
            "confidence": "high",
            "reason": "explicit_sequence_invariant",
            "text": value,
        }
    if _HANDOFF_CONSTRAINT_RE.search(value) and has_constraint:
        return {
            "role": "JOURNEY_CONSTRAINT",
            "confidence": "high",
            "reason": "handoff_action_constraint",
            "text": value,
        }
    if global_prefix and has_constraint:
        return {
            "role": "GLOBAL_GUIDELINE",
            "confidence": "high",
            "reason": "global_prefix_with_constraint",
            "text": value,
        }
    if has_constraint and not has_flow_action:
        return {
            "role": "GLOBAL_GUIDELINE",
            "confidence": "high",
            "reason": "constraint_without_flow_action",
            "text": value,
        }
    return {
        "role": "FLOW_STEP",
        "confidence": "high" if has_flow_action else "medium",
        "reason": "observable_flow_action" if has_flow_action else "ambiguous_preserve_as_flow",
        "text": value,
    }


def classify_flat_procedure(text: str) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for index, clause in enumerate(split_flat_clauses(text), start=1):
        item = classify_sop_clause(clause)
        item["clause_id"] = f"clause_{index:03d}"
        item["source_order"] = index
        items.append(item)
    return items


def expand_constraint_guidelines(text: str) -> List[Dict[str, Any]]:
    """Split one excluded rule block into independently scoped constraints."""
    value = str(text or "").strip()
    fragments = [
        part.strip(" ，,、：:。；;")
        for part in re.split(r"[，,；;。]+", value)
        if part.strip(" ，,、：:。；;")
    ]
    rules: List[Dict[str, Any]] = []
    for fragment in fragments:
        result = classify_sop_clause(fragment)
        if (
            result.get("role") in {"GLOBAL_GUIDELINE", "JOURNEY_CONSTRAINT"}
            and result.get("confidence") == "high"
        ):
            rules.append(result)
    return rules or [classify_sop_clause(value)]


def is_constraint_only_node(node: Dict[str, Any]) -> bool:
    """Return True only for a high-confidence rule-only Journey candidate."""
    name = str(node.get("node_name") or node.get("state_name") or "").strip()
    body = str(
        node.get("node_key_info")
        or node.get("instruction")
        or node.get("body")
        or name
    ).strip()
    combined = f"{name}；{body}" if name and body != name else body
    result = classify_sop_clause(combined)
    if result["role"] not in {"GLOBAL_GUIDELINE", "JOURNEY_CONSTRAINT"}:
        return False
    # A specifically named action stage remains a state even if its body also
    # carries a rule (for example "转人工与工单创建").
    if _FLOW_ACTION_RE.search(name) and not _GLOBAL_PREFIX_RE.search(name):
        return False
    return True


def filter_constraint_nodes(
    nodes: Sequence[Dict[str, Any]],
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    kept: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        if is_constraint_only_node(node):
            text = str(
                node.get("node_key_info")
                or node.get("instruction")
                or node.get("node_name")
                or ""
            ).strip()
            excluded.append(
                {
                    "node_id": str(node.get("node_id") or ""),
                    "node_name": str(node.get("node_name") or ""),
                    **classify_sop_clause(text),
                }
            )
            continue
        kept.append(dict(node))
    return kept, excluded


def flat_nodes_are_strict_sequence(nodes: Sequence[Dict[str, Any]]) -> bool:
    """Recognize only an unambiguous, level-1, non-branch flat sequence."""
    items = [node for node in nodes if isinstance(node, dict)]
    if len(items) < 2:
        return False
    for node in items:
        if int(node.get("level") or 1) != 1:
            return False
        if str(node.get("parent_node_id") or "").strip():
            return False
        role = str(node.get("semantic_role") or "").strip().lower()
        if role in {"business_branch", "branch_outcome", "classification"}:
            return False
        text = " ".join(
            str(node.get(key) or "")
            for key in ("node_name", "node_key_info", "instruction")
        )
        if _CONDITIONAL_RE.search(text):
            return False
        if _DEDICATED_TERMINAL_ACTION_RE.search(
            str(node.get("node_name") or "")
        ):
            return False
        if is_constraint_only_node(node):
            return False
    return True


def flat_sequence_pairs(
    nodes: Sequence[Dict[str, Any]],
) -> List[tuple[Dict[str, Any], Dict[str, Any]]]:
    """Return source-backed main-path pairs without serializing branch siblings."""
    items = [node for node in nodes if isinstance(node, dict)]
    sibling_pairs: set[frozenset[str]] = set()
    for source in items:
        targets = [
            str(edge.get("target_state_id") or "").strip()
            for edge in source.get("transitions") or []
            if isinstance(edge, dict) and str(edge.get("target_state_id") or "").strip()
        ]
        for index, left in enumerate(targets):
            for right in targets[index + 1 :]:
                sibling_pairs.add(frozenset((left, right)))
    if flat_nodes_are_strict_sequence(items):
        return _drop_outcome_sequence_pairs(
            list(zip(items, items[1:])), sibling_pairs=sibling_pairs
        )

    # Interface2 llm_skeleton uses level/parent metadata for semantic grouping,
    # while the level-1 nodes remain an ordered main path. Local "若" clauses
    # inside those stages describe exits and must not erase the main sequence.
    kinds = {
        str(node.get("hierarchy_kind") or "").strip().lower()
        for node in items
        if str(node.get("hierarchy_kind") or "").strip()
    }
    if (
        not kinds
        or not kinds <= {"llm_skeleton", "flat", "flat_stage_compiler"}
        or not kinds.intersection({"llm_skeleton", "flat_stage_compiler"})
    ):
        return []
    ordered_main = [
        node
        for node in items
        if str(node.get("semantic_role") or "").strip().lower()
        not in {"business_branch", "branch_outcome", "classification", "terminal"}
        and not is_constraint_only_node(node)
        and not _DEDICATED_TERMINAL_ACTION_RE.search(
            str(node.get("node_name") or "")
        )
    ]

    # A classified flat skeleton is a tree encoded in source order.  Global
    # adjacency across that list does not imply execution order: the tail of
    # one business branch is commonly followed by the head of another branch.
    # Preserve sequence contracts only for siblings that share an explicit
    # parent.  Inputs without branch roles keep the legacy ordered-main path.
    has_branch_structure = any(
        str(node.get("semantic_role") or "").strip().lower()
        in {"business_branch", "branch_outcome", "classification"}
        for node in items
    )
    if has_branch_structure:
        pairs: List[tuple[Dict[str, Any], Dict[str, Any]]] = []
        siblings_by_parent: Dict[str, List[Dict[str, Any]]] = {}
        for node in ordered_main:
            parent_id = str(node.get("parent_node_id") or "").strip()
            if parent_id:
                siblings_by_parent.setdefault(parent_id, []).append(node)
        for siblings in siblings_by_parent.values():
            if len(siblings) >= 2:
                pairs.extend(zip(siblings, siblings[1:]))
        return _drop_outcome_sequence_pairs(pairs, sibling_pairs=sibling_pairs)

    pairs = list(zip(ordered_main, ordered_main[1:])) if len(ordered_main) >= 2 else []
    return _drop_outcome_sequence_pairs(pairs, sibling_pairs=sibling_pairs)


def _drop_outcome_sequence_pairs(
    pairs: List[tuple[Dict[str, Any], Dict[str, Any]]],
    *,
    sibling_pairs: set[frozenset[str]] | None = None,
) -> List[tuple[Dict[str, Any], Dict[str, Any]]]:
    """Keep adjacent main-path hops; never serialize a success/failure pair."""
    from .journey_exit_polarity import is_outcome_pair

    kept: List[tuple[Dict[str, Any], Dict[str, Any]]] = []
    for current, following in pairs:
        if current.get("is_end_state") is True:
            continue
        current_id = str(current.get("node_id") or "").strip()
        following_id = str(following.get("node_id") or "").strip()
        if frozenset((current_id, following_id)) in (sibling_pairs or set()):
            continue
        left = str(current.get("node_name") or current.get("title") or "")
        right = str(following.get("node_name") or following.get("title") or "")
        if is_outcome_pair(left, right):
            continue
        kept.append((current, following))
    return kept
