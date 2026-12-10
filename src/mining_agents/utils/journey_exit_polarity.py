"""Exclusive-exit and continue-edge repair for main journeys.

Structural only: polarity patterns come from ``journey_exit_polarity`` config.
Never invents nodes. Never branches on scene/agent names.
"""

from __future__ import annotations

import re
from collections import defaultdict
from copy import deepcopy
from typing import Any, Dict, Iterable, List, Sequence, Set, Tuple

from .business_text_utils import is_confirm_gate_name, main_sop_terminal_class
from .journey_quality_config import journey_exit_polarity_settings
from .logger import logger

_REPAIR_SOURCE = "exclusive_exit_repair"
_NEGATED_RESPONSE_SCOPE_RE = re.compile(
    r"(?:未|并未|没有|不曾|从未)\s*(?:明确|主动)?\s*"
    r"(?:表达|表示|提及|提到|选择|确认|提出|说出)"
)
_RESOLVED_AGENT_ACTION_RE = re.compile(
    r"(?:已|已经)?(?:答复|解释|说明|回应)(?:该|这一)?"
    r"(?:顾虑|疑虑|问题|费率|原因|利率|费用|相关费用|年化利率)?$"
)


def _settings() -> Dict[str, Any]:
    return journey_exit_polarity_settings()


def _compile(pattern: str) -> re.Pattern[str]:
    try:
        return re.compile(str(pattern or ""), re.IGNORECASE)
    except re.error:
        return re.compile(r"$^")


def condition_polarities(text: str) -> Set[str]:
    cfg = _settings()
    blob = str(text or "")
    found: Set[str] = set()
    if _compile(str(cfg["agree_pattern"])).search(blob):
        found.add("agree")
    if _compile(str(cfg["reject_stop_pattern"])).search(blob):
        found.add("reject_stop")
    if _compile(str(cfg["defer_pattern"])).search(blob):
        found.add("defer")
    return found


def condition_is_mixed_intent(text: str) -> bool:
    poles = condition_polarities(text)
    return "agree" in poles and ("reject_stop" in poles or "defer" in poles)


def complete_source_choice_to_end(
    journey: Dict[str, Any], manifest: Dict[str, Any] | None = None
) -> Tuple[Dict[str, Any], List[str]]:
    """Clarify a source-backed fulfillment choice on an existing completion edge."""
    out = deepcopy(journey)
    field = _nodes_field(out)
    states = [state for state in out.get(field) or [] if isinstance(state, dict)]
    by_id = {_node_id(state): state for state in states}
    patches: List[str] = []
    from .sop_requirement_manifest import SOURCE_CONTRACT_MATCH_THRESHOLD, _branch_condition_score

    for requirement in (manifest or {}).get("requirements") or []:
        if not isinstance(requirement, dict) or not requirement.get("mixed_completion_choice"):
            continue
        source_id = str(requirement.get("from_node_id") or "")
        source = by_id.get(source_id)
        if not source or source.get("is_end_state") is True:
            continue
        end_edges = [
            edge for edge in source.get("transitions") or []
            if isinstance(edge, dict)
            and main_sop_terminal_class(by_id.get(str(edge.get("target_state_id") or "")) or {}) == "end"
        ]
        source_condition = str(requirement.get("condition") or "")
        matching_edges = [
            edge for edge in end_edges
            if not re.search(r"拒绝|再考虑|犹豫|不需要", str(edge.get("condition") or ""))
            and _branch_condition_score(source_condition, str(edge.get("condition") or ""))
            >= SOURCE_CONTRACT_MATCH_THRESHOLD
        ]
        if len(matching_edges) == 1:
            edge = matching_edges[0]
        elif matching_edges:
            continue
        else:
            end_targets = [
                state for state in states
                if _node_id(state) != source_id
                and state.get("is_end_state") is True
                and main_sop_terminal_class(state) == "end"
            ]
            if len(end_targets) != 1:
                continue
            edge = {
                "target_state_id": _node_id(end_targets[0]),
                "condition": "",
                "source": "source_choice_completion",
                "evidence": str((requirement.get("source_ref") or {}).get("quote") or ""),
            }
            source.setdefault("transitions", []).append(edge)
        new_condition = (
            "客户同意办理并选择办理方式，且已按其选择完成转接人工，"
            "或客户明确同意接收办理链接且链接已发送"
        )
        edge["condition"] = new_condition
        outcomes = [
            str(item.get("condition") or "")
            for item in source.get("transitions") or [] if isinstance(item, dict)
        ]
        source["exit_condition"] = "已出现以下任一可观测路由结果：" + "；".join(outcomes) + "。"
        instruction = (
            "客户同意办理后，先询问选择人工办理还是接收办理链接；"
            "选择人工时完成转接；仅在客户明确同意接收链接后发送链接。"
        )
        for name in ("instruction", "chat_state"):
            value = str(source.get(name) or "")
            if "先询问选择人工办理还是接收办理链接" not in value:
                source[name] = value.rstrip() + ("；" if value else "") + instruction
        metadata = source.get("metadata")
        contract = metadata.get("source_contract") if isinstance(metadata, dict) else None
        if isinstance(contract, dict):
            contract["feedback_conditions"] = [
                {"condition": str(item.get("condition") or ""),
                 "target_state_id": str(item.get("target_state_id") or "")}
                for item in source.get("transitions") or [] if isinstance(item, dict)
            ]
        target = by_id[str(edge.get("target_state_id") or "")]
        handoff_guard = (
            "已转接人工时不再由机器人发送收尾话术或办理链接；"
            "办理链接已发送时不得重复发送。"
        )
        for name in ("instruction", "chat_state"):
            value = str(target.get(name) or "")
            if handoff_guard not in value:
                target[name] = value.rstrip() + ("；" if value else "") + handoff_guard
        patches.append(f"source_choice_completion:{source_id}->{_node_id(target)}")
    out[field] = states
    return out, patches


def repair_generic_close_exits(journey: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """Turn generated completion-to-close edges into observable customer exits."""
    out = deepcopy(journey)
    field = _nodes_field(out)
    states = [state for state in out.get(field) or [] if isinstance(state, dict)]
    by_id = {_node_id(state): state for state in states}
    patches: List[str] = []
    for state in states:
        changed = False
        for edge in state.get("transitions") or []:
            if not isinstance(edge, dict) or str(edge.get("source") or "") != "p0_close":
                continue
            target = by_id.get(str(edge.get("target_state_id") or "")) or {}
            condition = str(edge.get("condition") or "")
            if (
                main_sop_terminal_class(target) != "end"
                or not re.search(r"^已完成本节点.{0,60}(?:业务目标|处理目标).{0,30}收尾$", condition)
            ):
                continue
            edge["condition"] = "客户明确表示没有其他问题，结束本次咨询"
            changed = True
            patches.append(f"generic_close_exit:{_node_id(state)}->{_node_id(target)}")
        if changed:
            outcomes = [
                str(edge.get("condition") or "")
                for edge in state.get("transitions") or [] if isinstance(edge, dict)
            ]
            state["exit_condition"] = "已出现以下任一可观测路由结果：" + "；".join(outcomes) + "。"
            metadata = state.get("metadata")
            contract = metadata.get("source_contract") if isinstance(metadata, dict) else None
            if isinstance(contract, dict):
                contract["feedback_conditions"] = [
                    {"condition": str(edge.get("condition") or ""),
                     "target_state_id": str(edge.get("target_state_id") or "")}
                    for edge in state.get("transitions") or [] if isinstance(edge, dict)
                ]
    out[field] = states
    return out, patches


def repair_response_trigger_exits(
    journey: Dict[str, Any], manifest: Dict[str, Any] | None = None
) -> Tuple[Dict[str, Any], List[str]]:
    """Require a resolved outcome before a response-triggered issue can exit."""
    out = deepcopy(journey)
    field = _nodes_field(out)
    states = [state for state in out.get(field) or [] if isinstance(state, dict)]
    by_id = {_node_id(state): state for state in states}
    patches: List[str] = []

    def compact(value: str) -> str:
        return re.sub(r"[\s，,。；;：:“”\"'（）()\[\]【】]", "", value).lower()

    def guard_shared_close(value: str) -> str:
        clauses = re.split(r"([；;\n])", value)
        for index in range(0, len(clauses), 2):
            clause = clauses[index]
            prefix = "执行动作：" if clause.startswith("执行动作：") else ""
            action = clause[len(prefix):]
            if (
                re.search(r"稍后.{0,8}(?:短信发送|发送.{0,12}短信)", action)
                and "同意接收" not in action
            ):
                action = "仅在客户同意接收相应短信后，" + action
            elif (
                re.search(r"查收.{0,6}短信|请注意查收", action)
                and "已发送" not in action
                and not re.search(r"稍后.{0,8}(?:短信发送|发送.{0,12}短信)", action)
            ):
                action = "仅在短信已发送时，" + action
            elif (
                re.search(r"发送.{0,16}链接", action)
                and "同意接收" not in action
                and not re.search(r"不再|不得|无需", action)
            ):
                action = "仅在客户明确同意接收链接后，" + action
            elif re.search(r"跟进|回拨|培育池", action) and "同意" not in action:
                action = "仅在客户同意相应后续联系后，" + action
            clauses[index] = prefix + action
        return "".join(clauses)

    for state in states:
        state_id = _node_id(state)
        if not re.search(r"异议|疑虑|顾虑", _node_name(state)):
            continue
        cues = [
            match.group("cue").strip()
            for clause in re.split(r"[；;\n]", str(state.get("instruction") or ""))
            if (match := re.search(
                r"(?P<cue>[^：:；;\n]{2,40}?)时(?:使用|回复|播报|说出)(?:对应|固定)?话术",
                clause,
            ))
        ]
        if len(cues) < 2:
            continue
        for edge in state.get("transitions") or []:
            if not isinstance(edge, dict) or str(edge.get("source") or "") != "step3_graph_completion":
                continue
            target_id = str(edge.get("target_state_id") or "")
            if main_sop_terminal_class(by_id.get(target_id) or {}) != "end":
                continue
            condition = str(edge.get("condition") or "").strip()
            bare = re.sub(r"^(?:客户|用户|商家|接听方)(?:表示|说|反馈|提出|认为)?", "", compact(condition))
            if not any(
                bare == compact(cue)
                or (
                    bare.startswith(compact(cue))
                    and _RESOLVED_AGENT_ACTION_RE.fullmatch(bare[len(compact(cue)):])
                )
                for cue in cues
            ):
                continue
            if "reject_stop" in condition_polarities(condition):
                continue
            if any(
                isinstance(requirement, dict)
                and requirement.get("type") == "branch"
                and str(requirement.get("from_node_id") or "") == state_id
                and compact(str(requirement.get("condition") or "")) == compact(condition)
                and (
                    str(requirement.get("expected_target_node_id") or "") == target_id
                    or str(requirement.get("expected_terminal_class") or "") == "end"
                )
                for requirement in (manifest or {}).get("requirements") or []
            ):
                continue
            resolved = "客户明确表示没有其他异议，当前疑虑已处理完成"
            edge["condition"] = resolved
            state["exit_condition"] = f"已出现以下任一可观测路由结果：{resolved}。"
            metadata = state.get("metadata")
            contract = metadata.get("source_contract") if isinstance(metadata, dict) else None
            if isinstance(contract, dict):
                contract["feedback_conditions"] = [
                    {
                        "condition": str(item.get("condition") or ""),
                        "target_state_id": str(item.get("target_state_id") or ""),
                    }
                    for item in state.get("transitions") or [] if isinstance(item, dict)
                ]
            target = by_id[target_id]
            if any(
                re.search(r"发送.{0,16}链接|查收.{0,6}短信|请注意查收", str(target.get(field) or ""))
                for field in ("instruction", "chat_state")
            ):
                for field in ("instruction", "chat_state"):
                    original = str(target.get(field) or "")
                    revised = guard_shared_close(original)
                    if revised != original:
                        target[field] = revised
                target_metadata = dict(target.get("metadata") or {})
                target_metadata["link_delivery_guard"] = "customer_explicit_consent"
                target["metadata"] = target_metadata
            patches.append(f"response_trigger_exit:{state_id}->{target_id}")
    inbound_counts: Dict[str, int] = defaultdict(int)
    for state in states:
        for edge in state.get("transitions") or []:
            if isinstance(edge, dict):
                inbound_counts[str(edge.get("target_state_id") or "")] += 1
    for target in states:
        target_id = _node_id(target)
        if inbound_counts[target_id] < 2 or main_sop_terminal_class(target) != "end":
            continue
        if not any(
            re.search(
                r"发送.{0,16}链接|查收.{0,6}短信|请注意查收|回拨|培育池",
                str(target.get(field) or ""),
            )
            for field in ("instruction", "chat_state")
        ):
            continue
        changed = False
        for field in ("instruction", "chat_state"):
            original = str(target.get(field) or "")
            revised = guard_shared_close(original)
            if revised != original:
                target[field] = revised
                changed = True
        if changed:
            metadata = dict(target.get("metadata") or {})
            metadata["link_delivery_guard"] = "customer_explicit_consent"
            target["metadata"] = metadata
            patches.append(f"shared_close_guard:{target_id}")
    out[field] = states
    return out, patches


def _node_id(node: Dict[str, Any]) -> str:
    return str(node.get("state_id") or node.get("node_id") or "").strip()


def _node_name(node: Dict[str, Any]) -> str:
    return str(node.get("state_name") or node.get("node_name") or "").strip()


def _nodes_field(payload: Dict[str, Any]) -> str:
    if isinstance(payload.get("sop_states"), list):
        return "sop_states"
    return "main_sop_nodes"


def _target_kind(node: Dict[str, Any] | None) -> str:
    if not isinstance(node, dict):
        return "business"
    if is_confirm_gate_name(_node_name(node)):
        return "confirm"
    cls = main_sop_terminal_class(node)
    if cls in {"end", "reject"}:
        return "end"
    if cls == "handoff":
        return "handoff"
    if node.get("is_end_state") is True:
        return "end"
    return "business"


def _first_id(
    nodes: Sequence[Dict[str, Any]],
    kinds: Iterable[str],
    *,
    skip: str = "",
) -> str:
    wanted = {str(kind) for kind in kinds}
    for node in nodes:
        nid = _node_id(node)
        if not nid or nid == skip:
            continue
        if _target_kind(node) in wanted:
            return nid
    return ""


def _negative_landing_id(
    nodes: Sequence[Dict[str, Any]],
    source_id: str,
    id_set: Set[str],
) -> str:
    """Prefer an existing failure-named business node; else the first end."""
    fail_re = _compile(str(_settings()["failure_name_pattern"]))
    for node in nodes:
        nid = _node_id(node)
        if not nid or nid == source_id or nid not in id_set:
            continue
        if _target_kind(node) != "business":
            continue
        if fail_re.search(_node_name(node)):
            return nid
    return _first_id(nodes, {"end"}, skip=source_id)


def _next_business_id(
    nodes: Sequence[Dict[str, Any]],
    source_id: str,
    sibling_pairs: Set[Tuple[str, str]],
    id_set: Set[str],
) -> str:
    started = False
    for node in nodes:
        nid = _node_id(node)
        if nid == source_id:
            started = True
            continue
        if not started or not nid or nid not in id_set:
            continue
        if node.get("is_end_state") is True:
            continue
        if _target_kind(node) in {"end", "handoff", "confirm"}:
            continue
        if (source_id, nid) in sibling_pairs:
            continue
        if _is_outcome_pair(
            _node_name(next((item for item in nodes if _node_id(item) == source_id), {})),
            _node_name(node),
        ):
            continue
        return nid
    return ""


def _agree_landing_id(
    nodes: Sequence[Dict[str, Any]],
    *,
    source_id: str,
    original_target: str,
    target_kind: str,
    agree_text: str,
    sibling_pairs: Set[Tuple[str, str]],
    id_set: Set[str],
) -> str:
    cfg = _settings()
    if target_kind in {"business", "confirm", "handoff"} and original_target in id_set:
        return original_target
    if _compile(str(cfg["agree_handoff_pattern"])).search(agree_text or ""):
        return _first_id(nodes, {"confirm"}, skip=source_id) or _first_id(
            nodes, {"handoff"}, skip=source_id
        )
    if _compile(str(cfg["continue_agree_pattern"])).search(agree_text or ""):
        nxt = _next_business_id(nodes, source_id, sibling_pairs, id_set)
        if nxt:
            return nxt
    if original_target in id_set:
        return original_target
    return ""


def _split_clauses(text: str) -> List[str]:
    cfg = _settings()
    parts = [
        part.strip(" ，,、：:。；;")
        for part in re.split(str(cfg["clause_split_pattern"]), str(text or ""))
        if part and part.strip(" ，,、：:。；;")
    ]
    return parts if len(parts) >= 2 else [str(text or "").strip()]


def _upsert_edge(
    node: Dict[str, Any],
    target: str,
    condition: str,
    *,
    id_set: Set[str],
) -> bool:
    source_id = _node_id(node)
    if not target or target not in id_set or target == source_id:
        return False
    edges = [
        dict(item)
        for item in (node.get("transitions") or [])
        if isinstance(item, dict)
    ]
    if any(str(item.get("target_state_id") or "") == target for item in edges):
        node["transitions"] = edges
        return False
    edges.append(
        {
            "target_state_id": target,
            "condition": condition,
            "source": _REPAIR_SOURCE,
        }
    )
    node["transitions"] = edges
    return True


def _has_exclusive_children(node: Dict[str, Any], nodes: Sequence[Dict[str, Any]]) -> bool:
    nid = _node_id(node)
    if not nid:
        return False
    kids = [
        item
        for item in nodes
        if str(item.get("parent_node_id") or "").strip() == nid
    ]
    return len(kids) >= 2


def _fanout_sibling_pairs(nodes: Sequence[Dict[str, Any]]) -> Set[Tuple[str, str]]:
    """Pairs that share a predecessor or the same parent_node_id."""
    incoming: Dict[str, Set[str]] = defaultdict(set)
    by_parent: Dict[str, List[str]] = defaultdict(list)
    for node in nodes:
        sid = _node_id(node)
        if not sid:
            continue
        parent = str(node.get("parent_node_id") or "").strip()
        if parent:
            by_parent[parent].append(sid)
        for item in node.get("transitions") or []:
            if not isinstance(item, dict):
                continue
            tid = str(item.get("target_state_id") or "").strip()
            if tid:
                incoming[tid].add(sid)
    pairs: Set[Tuple[str, str]] = set()
    kids_by_pred: Dict[str, List[str]] = defaultdict(list)
    for tid, preds in incoming.items():
        for pred in preds:
            kids_by_pred[pred].append(tid)
    for group in list(kids_by_pred.values()) + list(by_parent.values()):
        unique = [item for item in dict.fromkeys(group) if item]
        if len(unique) < 2:
            continue
        for left in unique:
            for right in unique:
                if left != right:
                    pairs.add((left, right))
    return pairs


def is_outcome_pair(left_name: str, right_name: str) -> bool:
    """True when two names form a success/failure result pair, not a sequence."""
    cfg = _settings()
    success = _compile(str(cfg["success_name_pattern"]))
    failure = _compile(str(cfg["failure_name_pattern"]))
    left_ok = bool(success.search(left_name or ""))
    left_fail = bool(failure.search(left_name or ""))
    right_ok = bool(success.search(right_name or ""))
    right_fail = bool(failure.search(right_name or ""))
    return (left_ok and right_fail) or (left_fail and right_ok)


def _is_outcome_pair(left_name: str, right_name: str) -> bool:
    return is_outcome_pair(left_name, right_name)


def _is_default_close_edge(edge: Dict[str, Any]) -> bool:
    cfg = _settings()
    source = str(edge.get("source") or "").strip()
    if source in set(cfg.get("default_close_sources") or []):
        return True
    return bool(
        _compile(str(cfg["default_close_condition_pattern"])).search(
            str(edge.get("condition") or "")
        )
    )


def _strip_default_close_when_routed(node: Dict[str, Any]) -> List[str]:
    edges = [dict(item) for item in (node.get("transitions") or []) if isinstance(item, dict)]
    closes = [item for item in edges if _is_default_close_edge(item)]
    routed = [item for item in edges if not _is_default_close_edge(item)]
    if not closes or not routed:
        return []
    node["transitions"] = routed
    return [f"drop_default_close:{_node_id(node)}"]


def _has_success_or_business_out(
    node: Dict[str, Any],
    by_id: Dict[str, Dict[str, Any]],
) -> bool:
    for item in node.get("transitions") or []:
        if not isinstance(item, dict):
            continue
        tid = str(item.get("target_state_id") or "").strip()
        kind = _target_kind(by_id.get(tid))
        poles = condition_polarities(str(item.get("condition") or ""))
        if kind == "business":
            return True
        if "agree" in poles and "reject_stop" not in poles:
            return True
        if kind in {"end", "confirm"} and "reject_stop" not in poles and "defer" not in poles:
            return True
    return False


def _has_negative_only_outs(
    node: Dict[str, Any],
    by_id: Dict[str, Dict[str, Any]],
) -> bool:
    if _has_success_or_business_out(node, by_id):
        return False
    negative = 0
    for item in node.get("transitions") or []:
        if not isinstance(item, dict):
            continue
        tid = str(item.get("target_state_id") or "").strip()
        kind = _target_kind(by_id.get(tid))
        poles = condition_polarities(str(item.get("condition") or ""))
        if kind in {"end", "handoff"} and (
            "reject_stop" in poles or "defer" in poles
        ) and "agree" not in poles:
            negative += 1
        elif "reject_stop" in poles and "agree" not in poles:
            negative += 1
    return negative > 0


def _locked_hierarchy(nodes: Sequence[Dict[str, Any]]) -> bool:
    return any(
        str(node.get("hierarchy_kind") or "").strip().lower()
        in {"dotted_numeric", "inline_flow", "inline_flow_tree"}
        for node in nodes
        if isinstance(node, dict)
    )


def _split_mixed_edge(
    node: Dict[str, Any],
    edge: Dict[str, Any],
    nodes: Sequence[Dict[str, Any]],
    id_set: Set[str],
    sibling_pairs: Set[Tuple[str, str]],
) -> List[str]:
    notes: List[str] = []
    condition = str(edge.get("condition") or "").strip()
    target = str(edge.get("target_state_id") or "").strip()
    # Items after a negated response verb inherit that negation. Splitting the
    # list on commas or "or" would turn an excluded outcome into a positive route.
    if _NEGATED_RESPONSE_SCOPE_RE.search(condition):
        return notes
    by_id = {_node_id(item): item for item in nodes if _node_id(item)}
    target_kind = _target_kind(by_id.get(target))
    poles = condition_polarities(condition)
    if not condition_is_mixed_intent(condition) and not (
        "reject_stop" in poles and target_kind in {"handoff", "confirm"}
    ):
        return notes

    grouped: Dict[str, List[str]] = {"agree": [], "reject_stop": [], "defer": []}
    for part in _split_clauses(condition):
        part_poles = condition_polarities(part)
        if not part_poles:
            continue
        for pole in part_poles:
            grouped[pole].append(part)

    source_id = _node_id(node)
    reject_id = _negative_landing_id(nodes, source_id, id_set)
    agree_text = "；".join(grouped["agree"]) or condition
    agree_id = _agree_landing_id(
        nodes,
        source_id=source_id,
        original_target=target,
        target_kind=target_kind,
        agree_text=agree_text,
        sibling_pairs=sibling_pairs,
        id_set=id_set,
    )
    if target_kind in {"confirm", "handoff"} and "agree" in poles:
        agree_id = target

    kept: List[Dict[str, Any]] = []
    for item in node.get("transitions") or []:
        if not isinstance(item, dict):
            continue
        if item is edge or (
            str(item.get("target_state_id") or "") == target
            and str(item.get("condition") or "") == condition
        ):
            continue
        kept.append(dict(item))
    node["transitions"] = kept

    if grouped["reject_stop"] and reject_id:
        if _upsert_edge(node, reject_id, "；".join(grouped["reject_stop"])[:80], id_set=id_set):
            notes.append(f"split_reject:{source_id}->{reject_id}")
    elif "reject_stop" in poles and reject_id and target_kind in {"handoff", "confirm"}:
        if _upsert_edge(node, reject_id, condition, id_set=id_set):
            notes.append(f"retarget_reject_from_handoff:{source_id}->{reject_id}")

    if grouped["agree"] and agree_id and _target_kind(by_id.get(agree_id)) not in {"end"}:
        if _upsert_edge(node, agree_id, agree_text[:80], id_set=id_set):
            notes.append(f"split_agree:{source_id}->{agree_id}")
    elif target_kind in {"confirm", "handoff"} and "agree" in poles and not grouped["agree"]:
        if _upsert_edge(node, target, condition, id_set=id_set):
            notes.append(f"keep_agree:{source_id}->{target}")

    if grouped["defer"] and reject_id:
        if _upsert_edge(node, reject_id, "；".join(grouped["defer"])[:80], id_set=id_set):
            notes.append(f"split_defer:{source_id}->{reject_id}")
    return notes


def _ensure_continue_edge(
    node: Dict[str, Any],
    nodes: Sequence[Dict[str, Any]],
    index: int,
    id_set: Set[str],
    sibling_pairs: Set[Tuple[str, str]],
) -> List[str]:
    if node.get("is_end_state") is True:
        return []
    if _target_kind(node) in {"end", "handoff"}:
        return []
    if _has_exclusive_children(node, nodes):
        return []
    by_id = {_node_id(item): item for item in nodes if _node_id(item)}
    if not _has_negative_only_outs(node, by_id):
        return []
    nxt = None
    for later in nodes[index + 1 :]:
        if later.get("is_end_state") is True:
            continue
        if _target_kind(later) in {"end", "handoff", "confirm"}:
            continue
        nxt = later
        break
    if nxt is None:
        return []
    src_id = _node_id(node)
    dst_id = _node_id(nxt)
    if (src_id, dst_id) in sibling_pairs:
        return []
    if _is_outcome_pair(_node_name(node), _node_name(nxt)):
        return []
    cond = str(_settings()["continue_condition"])
    if _upsert_edge(node, dst_id, cond, id_set=id_set):
        return [f"continue:{src_id}->{dst_id}"]
    return []


def _ensure_confirm_decline(
    node: Dict[str, Any],
    nodes: Sequence[Dict[str, Any]],
    id_set: Set[str],
) -> List[str]:
    if not is_confirm_gate_name(_node_name(node)):
        return []
    if node.get("is_end_state") is True:
        return []
    if _has_exclusive_children(node, nodes):
        return []
    by_id = {_node_id(item): item for item in nodes if _node_id(item)}
    kinds = [
        _target_kind(by_id.get(str(item.get("target_state_id") or "").strip()))
        for item in (node.get("transitions") or [])
        if isinstance(item, dict)
    ]
    if "handoff" not in kinds or "end" in kinds:
        return []
    end_id = _first_id(nodes, {"end"})
    if not end_id:
        return []
    cond = str(_settings()["decline_condition"])
    if _upsert_edge(node, end_id, cond, id_set=id_set):
        return [f"confirm_decline:{_node_id(node)}->{end_id}"]
    return []


def repair_exclusive_exits_and_continue_edges(
    payload: Dict[str, Any],
    *,
    allow_sequential_continue: bool = True,
) -> Tuple[Dict[str, Any], List[str]]:
    """Split mixed-intent edges and add missing success/decline routes.

    Does not invent nodes. Hierarchy/inline trees skip sequential continue.
    """
    if not _settings().get("enabled", True):
        return payload, []
    out = dict(payload or {})
    field = _nodes_field(out)
    nodes = [dict(node) for node in (out.get(field) or []) if isinstance(node, dict)]
    if len(nodes) < 2:
        return payload, []
    id_set = {_node_id(node) for node in nodes if _node_id(node)}
    notes: List[str] = []
    sequential = bool(allow_sequential_continue) and not _locked_hierarchy(nodes)
    sibling_pairs = _fanout_sibling_pairs(nodes)

    for node in nodes:
        for edge in list(node.get("transitions") or []):
            if isinstance(edge, dict):
                notes.extend(
                    _split_mixed_edge(node, edge, nodes, id_set, sibling_pairs)
                )
        notes.extend(_ensure_confirm_decline(node, nodes, id_set))
        notes.extend(_strip_default_close_when_routed(node))

    if sequential:
        sibling_pairs = _fanout_sibling_pairs(nodes)
        for index, node in enumerate(nodes):
            notes.extend(
                _ensure_continue_edge(node, nodes, index, id_set, sibling_pairs)
            )

    out[field] = nodes
    if notes:
        logger.info("exclusive_exit_repair: %s", notes[:16])
    return out, notes


def should_skip_mixed_handoff_contract(condition: str, target_kind: str) -> bool:
    """True when a source-contract edge would glue reject/stop onto handoff."""
    if target_kind not in {"handoff", "confirm"}:
        return False
    return condition_is_mixed_intent(condition) or (
        "reject_stop" in condition_polarities(condition)
    )
