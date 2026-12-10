"""Post-assembly graph polish: diagnose, restore SOP source units, then LLM rewire.

Does not invent stage names. Restored nodes must come from numbered SOP units
or an explicit 若/如果 negative clause in those units. L0 still last-writes.
"""

from __future__ import annotations

import re
import json
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .business_text_utils import shorten_node_display_name
from .context_signal_catalog import render_mining_prompt
from .journey_quality_config import graph_completion_settings
from .logger import logger
from .sop_document_parser import (
    extract_hierarchy_source_units,
    extract_sop_source_units,
)

_KEEP_TOKEN_RE = re.compile(r"(留痕|审计|失败|升级|未登录|结束|挂机|收尾|转人工)")
_IF_THEN_RE = re.compile(
    r"(?:若|如果)(?P<cond>[^，,。；;]{2,40}?)(?:时|后)?(?:，|,|则)(?P<act>[^。；;]{2,80})"
)
_POS_RE = re.compile(r"(通过|成功|已登录|匹配成功|同意)")
_NEG_RE = re.compile(r"(失败|未通过|未登录|拒绝|不匹配|不完整)")
_DECISION_NAME_RE = re.compile(r"(判断|是否已登录|是否登录|查询客户)")
_MAX_RESTORES = 6
_STAY_IN_NODE_RE = re.compile(
    r"(?P<condition>客户[^。；;\n]{2,40}?)\s*→\s*"
    r"(?P<action>留在本节点[^。；;\n]{0,20})"
)


def _negative_action_is_terminal(action: str) -> bool:
    """Return whether a negative branch explicitly blocks this service turn."""

    text = str(action or "")
    if re.search(r"(转人工|结束|终止|挂机|再见)", text):
        return True
    return bool(
        re.search(
            r"(?:先|完成).{0,24}(?:登录|认证|操作).{0,20}"
            r"(?:才能|后再).{0,24}(?:进入|继续|办理)",
            text,
        )
    )


def _compact(text: str) -> str:
    return re.sub(r"[\s，,。；;：:、（）()“”\"'‘’]+", "", str(text or "")).lower()


def _nid(node: Dict[str, Any]) -> str:
    return str(node.get("node_id") or node.get("state_id") or "").strip()


def _nodes_field(payload: Dict[str, Any]) -> str:
    if isinstance(payload.get("sop_states"), list):
        return "sop_states"
    return "main_sop_nodes"


def _name_of(node: Dict[str, Any]) -> str:
    return str(node.get("node_name") or node.get("state_name") or "").strip()


def _blob(node: Dict[str, Any]) -> str:
    return " ".join(
        str(node.get(key) or "")
        for key in (
            "node_name",
            "state_name",
            "instruction",
            "node_key_info",
            "source_body",
            "section_path",
        )
    )


def _title_core(text: str) -> str:
    clause = re.split(r"[，,。；;：:]", str(text or ""), maxsplit=1)[0].strip()
    short = shorten_node_display_name(clause) or clause
    return _compact(short)[:24]


def _cjk_words(text: str) -> Set[str]:
    compact = re.sub(r"[^\u4e00-\u9fff]", "", str(text or ""))
    return {compact[i : i + 2] for i in range(max(0, len(compact) - 1))}


def _unit_covered_by_node(
    unit: Dict[str, Any],
    node: Dict[str, Any],
    *,
    longer_cores: Sequence[str],
) -> bool:
    path = str(unit.get("section_path") or "").strip()
    node_path = str(node.get("section_path") or "").strip()
    if path and node_path and path == node_path:
        return True
    blob = _compact(_blob(node))
    core = _title_core(str(unit.get("title") or unit.get("body") or ""))
    if core and len(core) >= 4 and core in blob:
        if any(item and item != core and core in item and item in blob for item in longer_cores):
            return False
        return True
    unit_words = _cjk_words(str(unit.get("title") or ""))
    node_words = _cjk_words(_name_of(node))
    shared = unit_words & node_words
    keep = {m.group(0) for m in _KEEP_TOKEN_RE.finditer(str(unit.get("title") or unit.get("body") or ""))}
    if keep and (keep & set(_KEEP_TOKEN_RE.findall(_name_of(node) + _blob(node)))):
        if len(shared) >= 1 or (keep & node_words):
            if any(item and item != core and core in item and item in blob for item in longer_cores):
                return False
            return True
    if len(shared) >= 2:
        return True
    return False


def _longer_cores(units: Sequence[Dict[str, Any]], unit: Dict[str, Any]) -> List[str]:
    core = _title_core(str(unit.get("title") or unit.get("body") or ""))
    if not core:
        return []
    out: List[str] = []
    for other in units:
        if other is unit:
            continue
        other_core = _title_core(str(other.get("title") or other.get("body") or ""))
        if other_core and core in other_core and len(other_core) > len(core):
            out.append(other_core)
    return out


def missing_source_units(
    nodes: Sequence[Dict[str, Any]],
    sop_text: str,
) -> List[Dict[str, Any]]:
    units = extract_sop_source_units(sop_text)
    items = [node for node in nodes if isinstance(node, dict) and _nid(node)]
    missing: List[Dict[str, Any]] = []
    for unit in units:
        longer = _longer_cores(units, unit)
        if any(_unit_covered_by_node(unit, node, longer_cores=longer) for node in items):
            continue
        missing.append(unit)
    return missing


def _polarity(text: str) -> str:
    blob = str(text or "")
    neg = bool(_NEG_RE.search(blob))
    pos = bool(_POS_RE.search(blob))
    if neg and not pos:
        return "neg"
    if pos and not neg:
        return "pos"
    return ""


def _add_edge(node: Dict[str, Any], target: str, condition: str) -> None:
    if not target or target == _nid(node):
        return
    edges = [
        dict(edge)
        for edge in (node.get("transitions") or [])
        if isinstance(edge, dict)
    ]
    if any(str(edge.get("target_state_id") or "") == target for edge in edges):
        node["transitions"] = edges
        return
    edges.append(
        {
            "target_state_id": target,
            "condition": condition[:160],
            "source": "source_unit_restore",
        }
    )
    node["transitions"] = edges


def _restore_mixed_terminal_exit(payload: Dict[str, Any], sop_text: str) -> List[str]:
    """Materialize a source-backed refusal exit from a mixed terminal statement."""
    source = str(sop_text or "")
    if not re.search(r"拒绝信号.{0,30}流程完成状态|流程完成状态.{0,30}拒绝信号", source):
        return []
    field = _nodes_field(payload)
    nodes = [node for node in (payload.get(field) or []) if isinstance(node, dict)]
    by_id = {_nid(node): node for node in nodes if _nid(node)}
    patches: List[str] = []
    for node in nodes:
        source_id = _nid(node)
        if not source_id or node.get("is_end_state") is True:
            continue
        blob = _blob(node)
        if not re.search(r"(留下联系方式|留联系方式|留资|预约体验|预约|转化)", blob):
            continue
        edges = [edge for edge in (node.get("transitions") or []) if isinstance(edge, dict)]
        terminal_targets = [
            str(edge.get("target_state_id") or edge.get("to") or "").strip()
            for edge in edges
            if str(edge.get("target_state_id") or edge.get("to") or "").strip()
            and by_id.get(str(edge.get("target_state_id") or edge.get("to") or "").strip(), {}).get("is_end_state") is True
        ]
        if len(set(terminal_targets)) != 1:
            continue
        target_id = terminal_targets[0]
        if any(re.search(r"(拒绝|不愿|不想|不需要).{0,20}(联系|留资|预约|体验)", str(edge.get("condition") or "")) for edge in edges):
            continue
        condition = "用户拒绝留下联系方式或拒绝预约体验"
        node["transitions"] = [*edges, {
            "target_state_id": target_id,
            "condition": condition,
            "source": "source_mixed_terminal_contract",
            "evidence": "拒绝信号或流程完成状态，礼貌结束对话并记录结果",
        }]
        patches.append(f"{source_id}->{target_id}")
    return patches
    node["is_end_state"] = False


def _next_node_id(nodes: Sequence[Dict[str, Any]]) -> str:
    numbers = [
        int(match.group(1))
        for node in nodes
        for match in [re.fullmatch(r"node_(\d+)", _nid(node))]
        if match
    ]
    return f"node_{max(numbers, default=0) + 1:03d}"


def _parent_section(path: str) -> str:
    parts = [part for part in str(path or "").split(".") if part]
    if len(parts) <= 1:
        return ""
    return ".".join(parts[:-1])


def _resolve_parent_id(
    unit: Dict[str, Any],
    nodes: Sequence[Dict[str, Any]],
) -> str:
    parent_path = _parent_section(str(unit.get("section_path") or ""))
    if not parent_path:
        return ""
    for node in nodes:
        if str(node.get("section_path") or "").strip() == parent_path:
            return _nid(node)
    return ""


def _negative_pattern() -> re.Pattern[str]:
    raw = graph_completion_settings().get("negative_exit_pattern") or (
        r"(失败|未通过|不匹配|不完整|拒绝|婉拒|升级|未收到|报错|核验失败|多次|未登录)"
    )
    try:
        return re.compile(str(raw))
    except re.error:
        return re.compile(r"(失败|未登录|拒绝)")


def _negative_clauses(body: str) -> List[Dict[str, str]]:
    pattern = _negative_pattern()
    found: List[Dict[str, str]] = []
    for match in _IF_THEN_RE.finditer(str(body or "")):
        cond = match.group("cond").strip()
        act = match.group("act").strip(" ，,、；;")
        if not pattern.search(cond):
            continue
        found.append({"condition": cond, "action": act, "evidence": match.group(0)[:180]})
    return found


def _preserve_explicit_stay_actions(payload: Dict[str, Any], sop_text: str) -> List[str]:
    added: List[str] = []
    for node in payload.get(_nodes_field(payload)) or []:
        if not isinstance(node, dict):
            continue
        for match in _STAY_IN_NODE_RE.finditer(str(node.get("node_key_info") or "")):
            condition = match.group("condition").strip()
            action = match.group("action").strip()
            if _compact(match.group(0)) not in _compact(sop_text):
                continue
            sentence = f"{condition}时{action}。"
            for field in ("instruction", "chat_state"):
                value = node.get(field)
                if not isinstance(value, str) or (
                    condition in value and "留在本节点" in value
                ):
                    continue
                if "固定话术" in value:
                    node[field] = value.replace("固定话术", sentence + "\n固定话术", 1)
                else:
                    node[field] = value.rstrip() + "\n" + sentence
                added.append(f"{_nid(node)}:{field}:{condition}")
    return added


def diagnose_assembled_graph(
    payload: Dict[str, Any],
    sop_text: str = "",
) -> List[Dict[str, str]]:
    """Deterministic defects for the polish LLM. No business-name tables."""
    field = _nodes_field(payload)
    nodes = [node for node in (payload.get(field) or []) if isinstance(node, dict)]
    ids = [_nid(node) for node in nodes if _nid(node)]
    id_set = set(ids)
    defects: List[Dict[str, str]] = []
    edges: Dict[str, List[str]] = {}
    children: Dict[str, List[str]] = {}
    for node in nodes:
        sid = _nid(node)
        pid = str(node.get("parent_node_id") or "").strip()
        if sid and pid and pid in id_set:
            children.setdefault(pid, []).append(sid)
        outs: List[str] = []
        for edge in node.get("transitions") or []:
            if not isinstance(edge, dict):
                continue
            tgt = str(edge.get("target_state_id") or "").strip()
            if tgt:
                outs.append(tgt)
        edges[sid] = outs
        if node.get("is_end_state") is True and children.get(sid):
            defects.append(
                {
                    "code": "FALSE_TERMINAL",
                    "node_id": sid,
                    "detail": f"{_name_of(node)} 有编号子节点，不应标终态",
                }
            )
        conds = " ".join(
            str(edge.get("condition") or "")
            for edge in (node.get("transitions") or [])
            if isinstance(edge, dict)
        )
        if conds.strip() in {"进入下一阶段", "安全收尾", "礼貌收尾", "已完成处理"}:
            defects.append(
                {
                    "code": "BLACKBOX_CONDITION",
                    "node_id": sid,
                    "detail": conds[:80],
                }
            )
        name = _name_of(node)
        if re.search(r"(拒绝)", name) and re.search(r"(完成|已解决)", name) and node.get("is_end_state") is True:
            defects.append(
                {
                    "code": "MIXED_EXIT_COLLAPSED",
                    "node_id": sid,
                    "detail": name,
                }
            )
    start = ids[0] if ids else ""
    seen: Set[str] = set()
    stack = [start] if start else []
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(edges.get(cur) or [])
    for sid in ids:
        if sid not in seen:
            defects.append({"code": "UNREACHABLE", "node_id": sid, "detail": _name_of(
                next(n for n in nodes if _nid(n) == sid)
            )})
        node = next(n for n in nodes if _nid(n) == sid)
        if node.get("is_end_state") is not True and not (edges.get(sid) or []) and sid != start:
            defects.append({"code": "DEAD_END", "node_id": sid, "detail": _name_of(node)})

    for unit in missing_source_units(nodes, sop_text):
        defects.append(
            {
                "code": "MISSING_SOURCE_UNIT",
                "node_id": "",
                "detail": f"{unit.get('section_path')} {unit.get('title')}".strip(),
            }
        )

    units = extract_hierarchy_source_units(sop_text)
    pattern = _negative_pattern()
    for unit in units:
        longer = _longer_cores(units, unit)
        covers = [
            node
            for node in nodes
            if _unit_covered_by_node(unit, node, longer_cores=longer)
        ]
        if not covers:
            continue
        if not pattern.search(str(unit.get("body") or "")):
            continue
        for clause in _negative_clauses(str(unit.get("body") or "")):
            cond_c = _compact(clause["condition"])
            covered_exit = False
            for node in covers:
                conds = " ".join(
                    str(edge.get("condition") or "")
                    for edge in (node.get("transitions") or [])
                    if isinstance(edge, dict)
                )
                if cond_c and cond_c in _compact(conds):
                    covered_exit = True
                    break
                for other in nodes:
                    if cond_c and cond_c in _compact(_name_of(other)):
                        if _nid(other) in {
                            str(edge.get("target_state_id") or "")
                            for edge in (node.get("transitions") or [])
                            if isinstance(edge, dict)
                        }:
                            covered_exit = True
                            break
            if not covered_exit:
                defects.append(
                    {
                        "code": "MISSING_NEGATIVE_EXIT",
                        "node_id": _nid(covers[0]),
                        "detail": clause["evidence"][:120],
                    }
                )
    return defects[:24]


def restore_missing_source_nodes(
    payload: Dict[str, Any],
    sop_text: str,
    *,
    max_restores: int = _MAX_RESTORES,
) -> Tuple[Dict[str, Any], List[str]]:
    """Insert numbered SOP units (and their uncovered 若-negative clauses) as nodes."""
    out = dict(payload or {})
    field = _nodes_field(out)
    nodes = [dict(node) for node in (out.get(field) or []) if isinstance(node, dict)]
    restored: List[str] = []
    budget = max(0, int(max_restores or 0))

    def _append(unit: Dict[str, Any], *, parent_id: str = "") -> str:
        nonlocal nodes, restored, budget
        if budget <= 0:
            return ""
        name = shorten_node_display_name(str(unit.get("title") or unit.get("body") or "")) or str(
            unit.get("title") or "业务处理"
        )
        nid = _next_node_id(nodes)
        body = str(unit.get("body") or name)
        parent_id = parent_id or _resolve_parent_id(unit, nodes)
        is_terminal = unit.get("is_end_state") is True
        # sop_states 走 Step9 字段白名单；main_sop_nodes 可保留源单元投影字段。
        if field == "sop_states":
            node = {
                "state_id": nid,
                "state_name": name,
                "state_type": "chat",
                "instruction": body,
                "node_key_info": body,
                "section_path": str(unit.get("section_path") or ""),
                "level": int(unit.get("level") or 1),
                "parent_node_id": parent_id,
                "hierarchy_kind": "source_unit_restore",
                "is_end_state": is_terminal,
                "transitions": [],
            }
        else:
            node = {
                "node_id": nid,
                "state_id": nid,
                "node_name": name,
                "state_name": name,
                "title": name,
                "instruction": body,
                "node_key_info": body,
                "source_body": body,
                "section_path": str(unit.get("section_path") or ""),
                "level": int(unit.get("level") or 1),
                "parent_node_id": parent_id,
                "hierarchy_kind": "source_unit_restore",
                "synthetic_source_backed": True,
                "is_end_state": is_terminal,
                "transitions": [],
            }
        if parent_id:
            for item in nodes:
                if _nid(item) != parent_id:
                    continue
                item["is_end_state"] = False
                edges = [
                    dict(edge)
                    for edge in (item.get("transitions") or [])
                    if isinstance(edge, dict)
                ]
                if not any(str(edge.get("target_state_id") or "") == nid for edge in edges):
                    edge = {
                        "target_state_id": nid,
                        "condition": str(unit.get("condition") or f"进入「{name}」"),
                    }
                    if field != "sop_states":
                        edge["source"] = "source_unit_restore"
                    edges.append(edge)
                    item["transitions"] = edges
                break
        nodes.append(node)
        restored.append(nid)
        budget -= 1
        return nid

    # Numbered units are authoritative stage declarations.  Flat clauses are
    # coverage evidence only: silently turning every sentence into a node at
    # Step8 would hide a Step3 planning omission and produce a disconnected tail.
    for unit in missing_source_units(nodes, sop_text):
        if str(unit.get("kind") or "") == "flat_clause":
            continue
        _append(unit)

    units = extract_hierarchy_source_units(sop_text)
    by_path = {
        str(node.get("section_path") or "").strip(): node
        for node in nodes
        if str(node.get("section_path") or "").strip()
    }
    restored_set = set(restored)
    for index, unit in enumerate(units):
        path = str(unit.get("section_path") or "").strip()
        node = by_path.get(path)
        if node is None or _nid(node) not in restored_set or index < 2:
            continue
        prev = units[index - 1]
        if int(prev.get("level") or 1) != int(unit.get("level") or 1):
            continue
        if _parent_section(path) != _parent_section(str(prev.get("section_path") or "")):
            continue
        if _polarity(str(unit.get("title") or "")) != "neg":
            continue
        if _polarity(str(prev.get("title") or "")) != "pos":
            continue
        src_unit = units[index - 2]
        src = by_path.get(str(src_unit.get("section_path") or "").strip())
        if src is None:
            continue
        _add_edge(src, _nid(node), str(unit.get("title") or _name_of(node)))

    for unit in units:
        if budget <= 0:
            break
        longer = _longer_cores(units, unit)
        covers = [
            node
            for node in nodes
            if _unit_covered_by_node(unit, node, longer_cores=longer)
        ]
        if not covers:
            continue
        parent = covers[0]
        if not _DECISION_NAME_RE.search(_name_of(parent)):
            continue
        for clause in _negative_clauses(str(unit.get("body") or "")):
            if budget <= 0:
                break
            cond_c = _compact(clause["condition"])
            already = any(cond_c and cond_c in _compact(_name_of(node) + _blob(node)) for node in nodes)
            if already:
                conds = " ".join(
                    str(edge.get("condition") or "")
                    for edge in (parent.get("transitions") or [])
                    if isinstance(edge, dict)
                )
                if cond_c in _compact(conds):
                    continue
            leaf = {
                "section_path": "",
                "level": int(parent.get("level") or 1) + 1,
                "title": clause["condition"][:24],
                "body": clause["evidence"],
                "condition": clause["condition"][:160],
                "is_end_state": _negative_action_is_terminal(clause["action"]),
            }
            if any(
                _compact(clause["condition"]) in _compact(_name_of(node))
                for node in nodes
            ):
                continue
            _append(leaf, parent_id=_nid(parent))

    out[field] = nodes
    if restored:
        logger.info("graph_polish: restored source nodes={}", restored)
    return out, restored


def polish_prompt(
    *,
    graph: List[Dict[str, Any]],
    sop_text: str,
    defects: Sequence[Dict[str, str]],
    restored_ids: Sequence[str],
) -> str:
    restored = "、".join(restored_ids) or "无"
    return render_mining_prompt(
        "journey/step8_polish_prompt.txt",
        restored=restored,
        defects_json=json.dumps(list(defects), ensure_ascii=False, indent=2),
        graph_json=json.dumps(graph, ensure_ascii=False, indent=2),
        sop_text=str(sop_text or "")[:6000],
    )


def apply_source_restore_and_diagnose(
    payload: Dict[str, Any],
    sop_text: str,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    settings = graph_completion_settings()
    current = dict(payload or {})
    restored: List[str] = []
    if settings.get("post_assembly_polish", True):
        current, restored = restore_missing_source_nodes(
            current,
            sop_text,
            max_restores=int(settings.get("max_source_restores") or _MAX_RESTORES),
        )
    mixed_terminal_patches = _restore_mixed_terminal_exit(current, sop_text)
    stay_actions = _preserve_explicit_stay_actions(current, sop_text)
    defects = diagnose_assembled_graph(current, sop_text)
    return current, {
        "restored_ids": restored,
        "mixed_terminal_patches": mixed_terminal_patches,
        "stay_actions": stay_actions,
        "defects": defects,
    }
