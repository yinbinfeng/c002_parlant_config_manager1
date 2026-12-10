"""Parse compact one-line flow notation into source-backed units.

The parser recognizes syntax, not business vocabulary: top-level ``|`` branches,
``->``/``→`` chains, leading ``label:`` declarations and bracketed runtime
directives.  Ambiguous branch ownership is retained for the planner instead of
being guessed or collapsed into sentence-based flat stages.
"""

from __future__ import annotations

import re
import json
from typing import Any, Dict, List, Sequence, Tuple

from json_repair import repair_json

from .context_signal_catalog import render_mining_prompt
from .journey_quality_config import hierarchy_semantic_pattern


_ARROW_RE = re.compile(r"\s*(?:->|→)\s*")
_LEADING_MARKERS_RE = re.compile(r"^[\s\W_]+", re.UNICODE)
_LEADING_BRANCH_MARKER_RE = re.compile(r"^(?P<marker>[^\w\u4e00-\u9fff<【]+)", re.UNICODE)
_RUNTIME_DIRECTIVE_RE = re.compile(r"【(?P<value>[^【】]{1,80})】")


def _configured_control_pattern(key: str, *, flags: int = 0) -> re.Pattern[str] | None:
    pattern = hierarchy_semantic_pattern(key, "")
    if not pattern:
        return None
    try:
        return re.compile(pattern, flags)
    except re.error:
        return None


_TERMINAL_DIRECTIVE_RE = _configured_control_pattern("end_pattern")
_HANDOFF_DIRECTIVE_RE = _configured_control_pattern("handoff_pattern", flags=re.I)
_SUBFLOW_DIRECTIVE_RE = _configured_control_pattern("subflow_pattern")


def _compact(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or ""))


def _item_id(item: Dict[str, Any]) -> str:
    return str(item.get("node_id") or item.get("state_id") or "").strip()


def _split_top_level(text: str, separator: str) -> List[Tuple[str, int, int]]:
    """Split on one separator while preserving bracketed/quoted text."""
    source = str(text or "")
    pairs = {"【": "】", "[": "]", "（": "）", "(": ")", "<": ">", "《": "》"}
    quotes = {"“": "”", "‘": "’", '"': '"', "'": "'"}
    stack: List[str] = []
    start = 0
    output: List[Tuple[str, int, int]] = []
    for index, char in enumerate(source):
        if stack and char == stack[-1]:
            stack.pop()
            continue
        if char in pairs:
            stack.append(pairs[char])
            continue
        if char in quotes:
            if stack and stack[-1] == quotes[char]:
                stack.pop()
            elif not stack:
                stack.append(quotes[char])
            continue
        if char == separator and not stack:
            value = source[start:index].strip()
            if value:
                left = start + len(source[start:index]) - len(source[start:index].lstrip())
                output.append((value, left, index))
            start = index + 1
    value = source[start:].strip()
    if value:
        left = start + len(source[start:]) - len(source[start:].lstrip())
        output.append((value, left, len(source)))
    return output


def looks_like_inline_flow(text: str) -> bool:
    """High-precision detector for compact branch-flow notation."""
    source = str(text or "")
    pipe_count = len(_split_top_level(source, "|")) - 1
    arrow_count = len(_ARROW_RE.findall(source))
    label_count = len(re.findall(r"(?:^|\| |→ |-> )[^|→\n]{1,50}[：:]", source))
    directive_count = len(_RUNTIME_DIRECTIVE_RE.findall(source))
    return (
        pipe_count >= 3
        and arrow_count >= 1
        and label_count >= 4
        and (directive_count >= 1 or pipe_count >= 6)
    )


def _strip_marker_prefix(value: str) -> str:
    text = str(value or "").strip()
    text = _LEADING_MARKERS_RE.sub("", text).strip()
    return text


def _leading_branch_marker(value: str) -> str:
    match = _LEADING_BRANCH_MARKER_RE.match(str(value or "").strip())
    return match.group("marker").strip() if match else ""


def _split_label_body(text: str, fallback: str) -> Tuple[str, str]:
    value = str(text or "").strip()
    match = re.match(r"^(?P<label>[^：:\n]{1,64})[：:](?P<body>[\s\S]*)$", value)
    if match:
        label = _strip_marker_prefix(match.group("label"))
        label = label.strip("【】[] ")
        body = match.group("body").strip()
        if label:
            return label[:48], body
    bracket = re.match(r"^【(?P<label>[^【】]{1,48})】\s*(?P<body>[\s\S]*)$", value)
    if bracket:
        return bracket.group("label").strip()[:48], bracket.group("body").strip()
    first = re.split(r"[，,。！？!?；;]", value, maxsplit=1)[0].strip()
    first = _strip_marker_prefix(first)
    return (first[:36] or fallback), value


def lock_inline_flow_transitions_onto_states(
    states: Sequence[Dict[str, Any]],
    *,
    backbone_nodes: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Restore source-authoritative inline-flow topology after LLM enrichment."""
    output = [dict(state) for state in states if isinstance(state, dict)]
    backbone = [dict(node) for node in backbone_nodes if isinstance(node, dict)]
    if not backbone or not any(node.get("source_unit_ids") for node in backbone):
        return output, {"applied": False, "reason": "inline_flow_backbone_missing"}
    by_id = {
        str(state.get("state_id") or state.get("node_id") or ""): state
        for state in output
    }
    valid_ids = set(by_id)
    changed = 0
    for node in backbone:
        node_id = str(node.get("node_id") or "")
        state = by_id.get(node_id)
        if not state:
            continue
        transitions = [
            {
                "target_state_id": str(edge.get("target_state_id") or ""),
                "condition": str(edge.get("condition") or ""),
                "source": str(edge.get("source") or "inline_flow_source_lock"),
            }
            for edge in (node.get("transitions") or [])
            if isinstance(edge, dict)
            and str(edge.get("target_state_id") or "") in valid_ids
            and str(edge.get("target_state_id") or "") != node_id
            and str(edge.get("condition") or "").strip()
        ]
        if state.get("transitions") != transitions:
            state["transitions"] = transitions
            changed += 1
        if node.get("is_end_state") is True:
            state["is_end_state"] = True
            state["transitions"] = []
        else:
            state.pop("is_end_state", None)
    preferred_parent_by_node = {
        str(node.get("node_id") or ""): str(node.get("parent_node_id") or "")
        for node in backbone
        if str(node.get("node_id") or "")
        and str(node.get("parent_node_id") or "")
    }
    output, finalization = finalize_inline_flow_structure(
        output,
        preferred_parent_by_node=preferred_parent_by_node,
    )
    topology = inline_flow_topology_status(output)
    hierarchy = inline_flow_hierarchy_status(output)
    return output, {
        "applied": True,
        "changed": changed,
        "topology": topology,
        "hierarchy": hierarchy,
        "projection": finalization.get("projection") or {},
        "name_disambiguation": finalization.get("name_disambiguation") or {},
        "connectivity_passed": bool(
            topology.get("passed") and hierarchy.get("passed")
        ),
    }


def _runtime_semantics(text: str) -> Dict[str, str]:
    directives = [match.group("value").strip() for match in _RUNTIME_DIRECTIVE_RE.finditer(text)]
    if not directives:
        return {}
    directive = directives[-1]
    result: Dict[str, str] = {"runtime_directive": directive}
    if _TERMINAL_DIRECTIVE_RE and _TERMINAL_DIRECTIVE_RE.search(directive):
        result.update({"control_type": "terminal", "runtime_action": "end"})
    elif _HANDOFF_DIRECTIVE_RE and _HANDOFF_DIRECTIVE_RE.search(directive):
        if _SUBFLOW_DIRECTIVE_RE and _SUBFLOW_DIRECTIVE_RE.search(directive):
            result.update({"control_type": "subflow", "runtime_action": "enter"})
        else:
            result.update({"control_type": "handoff", "runtime_action": "handoff"})
    elif _SUBFLOW_DIRECTIVE_RE and _SUBFLOW_DIRECTIVE_RE.search(directive):
        result.update({"control_type": "subflow", "runtime_action": "enter"})
    else:
        result.update({"control_type": "unclassified"})
    prefix = text[: text.rfind(f"【{directive}】")].rstrip()
    outcome = re.split(r"[。！？!?；;：:]", prefix)[-1].strip(" ，,、")
    if outcome and len(outcome) <= 48:
        result["business_outcome"] = outcome
    return result


def parse_inline_flow(text: str) -> Dict[str, Any]:
    """Return lossless source units and only syntax-explicit chain edges."""
    source = str(text or "").strip()
    branches = _split_top_level(source, "|")
    units: List[Dict[str, Any]] = []
    explicit_edges: List[Dict[str, str]] = []
    branch_unit_ids: List[List[str]] = []
    for branch_index, (branch, start, end) in enumerate(branches, start=1):
        atoms = [part.strip() for part in _ARROW_RE.split(branch) if part.strip()]
        current_ids: List[str] = []
        search_from = start
        for atom_index, atom in enumerate(atoms, start=1):
            unit_id = f"inline_{branch_index:03d}_{atom_index:02d}"
            relative = source.find(atom, search_from, end)
            atom_start = relative if relative >= 0 else search_from
            atom_end = atom_start + len(atom)
            search_from = atom_end
            label, body = _split_label_body(atom, f"流程单元{branch_index}.{atom_index}")
            semantics = _runtime_semantics(body or atom)
            unit = {
                "source_unit_id": unit_id,
                "branch_index": branch_index,
                "chain_index": atom_index,
                "label": label,
                "body": body or atom,
                "source_text": atom,
                "source_span": {"start": atom_start, "end": atom_end},
                "branch_marker": _leading_branch_marker(atom),
                **semantics,
            }
            units.append(unit)
            current_ids.append(unit_id)
            if len(current_ids) > 1:
                explicit_edges.append(
                    {
                        "from_source_unit_id": current_ids[-2],
                        "to_source_unit_id": current_ids[-1],
                        "condition": f"来源箭头进入「{label}」",
                        "evidence": f"{atoms[atom_index - 2]} → {atom}",
                    }
                )
        branch_unit_ids.append(current_ids)

    ambiguous = [ids[0] for ids in branch_unit_ids[1:] if ids]
    return {
        "version": "1.0",
        "structure_mode": "inline_flow",
        "units": units,
        "explicit_edges": explicit_edges,
        "branch_unit_ids": branch_unit_ids,
        "unresolved_branch_owners": ambiguous,
        "source_unit_count": len(units),
        "source_coverage": 1.0 if units else 0.0,
    }


def project_inline_flow_hierarchy(
    nodes: Sequence[Dict[str, Any]],
    *,
    preferred_parent_by_node: Dict[str, str] | None = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Project a directed flow graph to a display tree without changing graph edges.

    The first edge that discovers a node becomes its display parent. Additional
    inbound edges remain transitions and are reported as cross edges. A
    disconnected partial graph becomes a forest, which is useful before the
    topology planner has resolved top-level branch ownership.
    """
    output = [dict(node) for node in nodes if isinstance(node, dict)]
    ordered_ids = [_item_id(node) for node in output]
    valid_ids = {node_id for node_id in ordered_ids if node_id}
    order = {node_id: index for index, node_id in enumerate(ordered_ids)}
    adjacency: Dict[str, List[str]] = {node_id: [] for node_id in ordered_ids}
    graph_edges: List[Tuple[str, str]] = []
    invalid_edges: List[Dict[str, str]] = []
    for node in output:
        source_id = _item_id(node)
        for edge in node.get("transitions") or []:
            if not isinstance(edge, dict):
                continue
            target_id = str(edge.get("target_state_id") or "")
            if source_id in valid_ids and target_id in valid_ids and source_id != target_id:
                if target_id not in adjacency[source_id]:
                    adjacency[source_id].append(target_id)
                    graph_edges.append((source_id, target_id))
            else:
                invalid_edges.append(
                    {"from_node_id": source_id, "target_state_id": target_id}
                )

    parent_of: Dict[str, str] = {}
    visited: set[str] = set()
    roots: List[str] = []
    candidates = ordered_ids[:1] + [
        node_id for node_id in ordered_ids[1:] if node_id not in visited
    ]
    for candidate in candidates:
        if not candidate or candidate in visited:
            continue
        roots.append(candidate)
        visited.add(candidate)
        queue = [candidate]
        while queue:
            current = queue.pop(0)
            for target in adjacency.get(current, []):
                if target in visited:
                    continue
                visited.add(target)
                parent_of[target] = current
                queue.append(target)

    preferred_applied: List[Dict[str, str]] = []
    preferred_rejected: List[Dict[str, str]] = []
    for child_id, parent_id in (preferred_parent_by_node or {}).items():
        if (
            child_id not in valid_ids
            or parent_id not in valid_ids
            or child_id == ordered_ids[0]
            or (parent_id, child_id) not in set(graph_edges)
        ):
            preferred_rejected.append(
                {"node_id": child_id, "parent_node_id": parent_id}
            )
            continue
        cursor = parent_id
        seen = {child_id}
        creates_cycle = False
        while cursor:
            if cursor in seen:
                creates_cycle = True
                break
            seen.add(cursor)
            cursor = parent_of.get(cursor, "")
        if creates_cycle:
            preferred_rejected.append(
                {"node_id": child_id, "parent_node_id": parent_id}
            )
            continue
        parent_of[child_id] = parent_id
        preferred_applied.append(
            {"node_id": child_id, "parent_node_id": parent_id}
        )

    roots = [node_id for node_id in ordered_ids if node_id not in parent_of]

    children: Dict[str, List[str]] = {node_id: [] for node_id in ordered_ids}
    for child_id, parent_id in parent_of.items():
        children.setdefault(parent_id, []).append(child_id)
    for child_ids in children.values():
        child_ids.sort(key=lambda node_id: order.get(node_id, len(order)))

    section_paths: Dict[str, str] = {}
    levels: Dict[str, int] = {}

    def assign(node_id: str, path: str, level: int) -> None:
        section_paths[node_id] = path
        levels[node_id] = level
        for child_index, child_id in enumerate(children.get(node_id, []), start=1):
            assign(child_id, f"{path}.{child_index}", level + 1)

    for root_index, root_id in enumerate(roots, start=1):
        assign(root_id, str(root_index), 1)

    tree_edges = {(parent_id, child_id) for child_id, parent_id in parent_of.items()}
    cross_edges = [
        {"from_node_id": source_id, "target_state_id": target_id}
        for source_id, target_id in graph_edges
        if (source_id, target_id) not in tree_edges
    ]
    by_id = {_item_id(node): node for node in output}
    for node_id in ordered_ids:
        node = by_id.get(node_id)
        if not node:
            continue
        parent_id = parent_of.get(node_id, "")
        if parent_id:
            node["parent_node_id"] = parent_id
        else:
            node.pop("parent_node_id", None)
        node["level"] = levels.get(node_id, 1)
        node["section_path"] = section_paths.get(node_id, str(order.get(node_id, 0) + 1))
        node["hierarchy_kind"] = "inline_flow_tree"

    return output, {
        "applied": bool(output),
        "root_node_ids": roots,
        "tree_edge_count": len(tree_edges),
        "cross_edges": cross_edges,
        "invalid_edges": invalid_edges,
        "preferred_parents_applied": preferred_applied,
        "preferred_parents_rejected": preferred_rejected,
        "connected_tree": len(roots) == 1 and len(visited) == len(ordered_ids),
    }


def inline_flow_hierarchy_status(nodes: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Validate that hierarchy metadata is a lossless projection of graph edges."""
    items = [node for node in nodes if isinstance(node, dict)]
    ids = {str(node.get("node_id") or node.get("state_id") or "") for node in items}
    edges = {
        (
            str(node.get("node_id") or node.get("state_id") or ""),
            str(edge.get("target_state_id") or ""),
        )
        for node in items
        for edge in (node.get("transitions") or [])
        if isinstance(edge, dict)
    }
    parent_of: Dict[str, str] = {}
    invalid_parents: List[Dict[str, str]] = []
    level_mismatches: List[str] = []
    roots: List[str] = []
    for node in items:
        node_id = str(node.get("node_id") or node.get("state_id") or "")
        parent_id = str(node.get("parent_node_id") or "")
        if not parent_id:
            roots.append(node_id)
            continue
        parent_of[node_id] = parent_id
        if parent_id not in ids or (parent_id, node_id) not in edges:
            invalid_parents.append(
                {"node_id": node_id, "parent_node_id": parent_id}
            )

    cycles: List[str] = []
    for node_id in ids:
        seen: set[str] = set()
        current = node_id
        while parent_of.get(current):
            if current in seen:
                cycles.append(node_id)
                break
            seen.add(current)
            current = parent_of[current]

    for node in items:
        node_id = str(node.get("node_id") or node.get("state_id") or "")
        expected_level = 1
        current = node_id
        seen: set[str] = set()
        while parent_of.get(current) and current not in seen:
            seen.add(current)
            expected_level += 1
            current = parent_of[current]
        try:
            actual_level = int(node.get("level") or 1)
        except Exception:
            actual_level = 1
        if actual_level != expected_level:
            level_mismatches.append(node_id)
    return {
        "passed": bool(items)
        and len(roots) == 1
        and not invalid_parents
        and not cycles
        and not level_mismatches,
        "root_node_ids": roots,
        "invalid_parents": invalid_parents,
        "cycles": sorted(set(cycles)),
        "level_mismatches": level_mismatches,
    }


def _normalized_display_name(value: Any) -> str:
    return re.sub(r"[\s，,。；;：:（）()\[\]{}]+", "", str(value or "")).lower()


def disambiguate_inline_flow_node_names(
    nodes: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Make repeated branch labels unique by their graph/display-tree scope.

    Compact callflows commonly repeat labels such as ``忙线`` or ``拒绝`` in
    different subflows.  Those are distinct states, so use the nearest display
    ancestor as a stable qualifier.  Section path is only a collision fallback;
    no business vocabulary or node id is special-cased.
    """
    from .business_text_utils import NODE_DISPLAY_NAME_MAX_LEN

    output = [dict(node) for node in nodes if isinstance(node, dict)]
    by_id = {_item_id(node): node for node in output if _item_id(node)}

    def display_name(node: Dict[str, Any]) -> str:
        return str(node.get("state_name") or node.get("node_name") or "").strip()

    groups: Dict[str, List[Dict[str, Any]]] = {}
    for node in output:
        normalized = _normalized_display_name(display_name(node))
        if normalized:
            groups.setdefault(normalized, []).append(node)

    used = {
        normalized
        for normalized, members in groups.items()
        if len(members) == 1
    }
    renamed: List[Dict[str, str]] = []

    def ancestor_scopes(node: Dict[str, Any]) -> List[str]:
        scopes: List[str] = []
        current = str(node.get("parent_node_id") or "")
        seen: set[str] = set()
        while current and current not in seen:
            seen.add(current)
            parent = by_id.get(current)
            if not parent:
                break
            name = display_name(parent)
            if name and name not in scopes:
                scopes.append(name)
            current = str(parent.get("parent_node_id") or "")
        return scopes

    def qualified(base: str, scope: str) -> str:
        suffix = f"（{scope}）"
        budget = max(1, NODE_DISPLAY_NAME_MAX_LEN - len(suffix))
        return f"{base[:budget]}{suffix}"[:NODE_DISPLAY_NAME_MAX_LEN]

    for members in groups.values():
        if len(members) < 2:
            continue
        for node in members:
            base = display_name(node)
            path = str(node.get("section_path") or "").strip()
            scopes = ancestor_scopes(node)
            candidates = [qualified(base, scope) for scope in scopes]
            if scopes and path:
                candidates.append(qualified(base, f"{scopes[0]} {path}"))
            if path:
                candidates.append(qualified(base, path))
            candidates.append(qualified(base, _item_id(node)))
            candidate = next(
                (
                    value
                    for value in candidates
                    if _normalized_display_name(value)
                    and _normalized_display_name(value) not in used
                ),
                candidates[-1],
            )
            used.add(_normalized_display_name(candidate))
            if "state_name" in node:
                node["state_name"] = candidate
            if "node_name" in node or "state_name" not in node:
                node["node_name"] = candidate
            if "title" in node and str(node.get("title") or "").strip() == base:
                node["title"] = candidate
            renamed.append(
                {
                    "node_id": _item_id(node),
                    "old_name": base,
                    "new_name": candidate,
                }
            )
    return output, {"applied": bool(renamed), "renamed": renamed}


def finalize_inline_flow_structure(
    nodes: Sequence[Dict[str, Any]],
    *,
    preferred_parent_by_node: Dict[str, str] | None = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Finalize display-only structure without changing the execution edges."""
    before_targets = {
        _item_id(node): sorted(
            str(edge.get("target_state_id") or "")
            for edge in (node.get("transitions") or [])
            if isinstance(edge, dict)
        )
        for node in nodes
        if isinstance(node, dict) and _item_id(node)
    }
    projected, projection = project_inline_flow_hierarchy(
        nodes,
        preferred_parent_by_node=preferred_parent_by_node,
    )
    finalized, name_meta = disambiguate_inline_flow_node_names(projected)
    after_targets = {
        _item_id(node): sorted(
            str(edge.get("target_state_id") or "")
            for edge in (node.get("transitions") or [])
            if isinstance(edge, dict)
        )
        for node in finalized
        if _item_id(node)
    }
    return finalized, {
        "projection": projection,
        "name_disambiguation": name_meta,
        "topology_unchanged": before_targets == after_targets,
        "hierarchy": inline_flow_hierarchy_status(finalized),
    }


def inline_flow_nodes(flow_ir: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Build a lossless fallback node set; explicit arrows remain explicit edges."""
    units = [unit for unit in (flow_ir.get("units") or []) if isinstance(unit, dict)]
    unit_to_node = {
        str(unit.get("source_unit_id") or ""): f"node_{index:03d}"
        for index, unit in enumerate(units, start=1)
    }
    edges_by_source: Dict[str, List[Dict[str, str]]] = {}
    for edge in flow_ir.get("explicit_edges") or []:
        if not isinstance(edge, dict):
            continue
        source_id = str(edge.get("from_source_unit_id") or "")
        target_id = unit_to_node.get(str(edge.get("to_source_unit_id") or ""), "")
        if source_id and target_id:
            edges_by_source.setdefault(source_id, []).append(
                {
                    "target_state_id": target_id,
                    "condition": str(edge.get("condition") or "来源箭头跳转"),
                    "source": "inline_flow_explicit_arrow",
                }
            )
    nodes: List[Dict[str, Any]] = []
    for index, unit in enumerate(units, start=1):
        source_unit_id = str(unit.get("source_unit_id") or "")
        runtime_action = str(unit.get("runtime_action") or "")
        control_type = str(unit.get("control_type") or "")
        node = {
            "node_id": f"node_{index:03d}",
            "node_name": str(unit.get("label") or f"流程单元{index}"),
            "title": str(unit.get("label") or f"流程单元{index}"),
            "node_key_info": str(unit.get("source_text") or unit.get("body") or ""),
            "instruction": str(unit.get("body") or unit.get("source_text") or ""),
            "level": 1,
            "section_path": str(index),
            "hierarchy_kind": "inline_flow",
            "semantic_role": "terminal" if control_type in {"terminal", "handoff"} else "branch_action",
            "source_unit_ids": [source_unit_id],
            "source_span": dict(unit.get("source_span") or {}),
            "branch_marker": str(unit.get("branch_marker") or ""),
            "runtime_action": runtime_action,
            "runtime_directive": str(unit.get("runtime_directive") or ""),
            "business_outcome": str(unit.get("business_outcome") or ""),
            "control_type": control_type,
            "transitions": edges_by_source.get(source_unit_id, []),
        }
        if control_type in {"terminal", "handoff"}:
            node["is_end_state"] = True
            node["semantic_terminal_class"] = "handoff" if control_type == "handoff" else "end"
        nodes.append(node)
    projected, _ = project_inline_flow_hierarchy(nodes)
    return projected


def inline_flow_planner_hint(flow_ir: Dict[str, Any]) -> str:
    """Render a compact, source-ID based constraint block for LLM planning."""
    lines = [
        "【Inline Flow 来源单元（每个 source_unit_id 必须且只能归属一个输出阶段）】",
        "`|` 是并列分支，箭头链是显式跳转；不得按话术句号拆节点。",
    ]
    explicit_by_source: Dict[str, List[str]] = {}
    for edge in flow_ir.get("explicit_edges") or []:
        if isinstance(edge, dict):
            explicit_by_source.setdefault(str(edge.get("from_source_unit_id") or ""), []).append(
                str(edge.get("to_source_unit_id") or "")
            )
    for unit in flow_ir.get("units") or []:
        if not isinstance(unit, dict):
            continue
        uid = str(unit.get("source_unit_id") or "")
        suffix: List[str] = []
        if explicit_by_source.get(uid):
            suffix.append("arrow_to=" + ",".join(explicit_by_source[uid]))
        if unit.get("runtime_directive"):
            suffix.append("directive=" + str(unit.get("runtime_directive")))
        meta = f" [{' ; '.join(suffix)}]" if suffix else ""
        lines.append(f"- {uid} | {unit.get('label')}{meta}: {str(unit.get('source_text') or '')[:260]}")
    lines.extend(
        [
            "输出每个 stage 时必须给 source_unit_ids；transitions 使用 target_source_unit_id 指向目标来源单元。",
            "无法确认父分支时保留独立阶段并写 unresolved_parent=true，禁止猜测或遗漏。",
        ]
    )
    return "\n".join(lines) + "\n"


def source_unit_coverage(nodes: Sequence[Dict[str, Any]], flow_ir: Dict[str, Any]) -> Dict[str, Any]:
    expected = {
        str(unit.get("source_unit_id") or "")
        for unit in (flow_ir.get("units") or [])
        if isinstance(unit, dict) and str(unit.get("source_unit_id") or "")
    }
    counts: Dict[str, int] = {}
    for node in nodes:
        if not isinstance(node, dict):
            continue
        for unit_id in node.get("source_unit_ids") or []:
            key = str(unit_id or "").strip()
            if key:
                counts[key] = counts.get(key, 0) + 1
    missing = sorted(expected - set(counts))
    duplicates = sorted(key for key, count in counts.items() if key in expected and count > 1)
    unknown = sorted(set(counts) - expected)
    return {
        "expected": len(expected),
        "covered": len(expected) - len(missing),
        "coverage": (len(expected) - len(missing)) / max(1, len(expected)),
        "missing": missing,
        "duplicates": duplicates,
        "unknown": unknown,
        "passed": not missing and not duplicates and not unknown,
    }


def inline_flow_topology_status(nodes: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    ids = [_item_id(node) for node in nodes if isinstance(node, dict)]
    if not ids:
        return {"passed": False, "reachable": [], "unreachable": []}
    adjacency: Dict[str, List[str]] = {node_id: [] for node_id in ids}
    inbound: Dict[str, int] = {node_id: 0 for node_id in ids}
    invalid_edges: List[Dict[str, str]] = []
    terminal_outbound: List[str] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        source_id = _item_id(node)
        transitions = list(node.get("transitions") or [])
        if node.get("is_end_state") is True and transitions:
            terminal_outbound.append(source_id)
        for edge in transitions:
            if not isinstance(edge, dict):
                continue
            target_id = str(edge.get("target_state_id") or "")
            if source_id in adjacency and target_id in adjacency and target_id != source_id:
                adjacency[source_id].append(target_id)
                inbound[target_id] += 1
            else:
                invalid_edges.append(
                    {"from_node_id": source_id, "target_state_id": target_id}
                )
    visited: set[str] = set()
    stack = [ids[0]]
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        stack.extend(adjacency.get(current, []))
    unreachable = [node_id for node_id in ids if node_id not in visited]
    missing_out = [
        _item_id(node)
        for node in nodes
        if isinstance(node, dict)
        and node.get("is_end_state") is not True
        and not list(node.get("transitions") or [])
    ]
    orphaned = [node_id for node_id in ids[1:] if inbound.get(node_id, 0) == 0]
    entry_inbound = inbound.get(ids[0], 0)
    return {
        "passed": not (
            unreachable
            or missing_out
            or orphaned
            or terminal_outbound
            or invalid_edges
            or entry_inbound
        ),
        "reachable": sorted(visited),
        "unreachable": unreachable,
        "missing_out": missing_out,
        "orphaned": orphaned,
        "terminal_outbound": terminal_outbound,
        "invalid_edges": invalid_edges,
        "entry_inbound": entry_inbound,
        "reachable_ratio": len(visited) / max(1, len(ids)),
    }


async def plan_inline_flow_topology_via_llm(
    flow_ir: Dict[str, Any],
    *,
    agent: Any,
    business_desc: str = "",
    business_scenario: str = "",
    context: Dict[str, Any] | None = None,
    _repair_feedback: Dict[str, Any] | None = None,
    _attempt: int = 0,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Ask the model only for ambiguous edges; source units remain immutable."""
    base_nodes = inline_flow_nodes(flow_ir)
    if agent is None or not base_nodes:
        return base_nodes, {"applied": False, "reason": "agent_or_units_missing"}
    units = [unit for unit in (flow_ir.get("units") or []) if isinstance(unit, dict)]
    unclassified = [
        str(unit.get("source_unit_id") or "")
        for unit in units
        if unit.get("runtime_directive")
        and str(unit.get("control_type") or "") == "unclassified"
    ]
    if unclassified:
        return base_nodes, {
            "applied": False,
            "reason": "runtime_directive_unclassified",
            "source_unit_ids": unclassified,
        }
    explicit_edges = [
        edge
        for edge in (flow_ir.get("explicit_edges") or [])
        if isinstance(edge, dict)
    ]
    explicit_inbound = {
        str(edge.get("to_source_unit_id") or "").strip()
        for edge in explicit_edges
    }
    explicit_outbound = {
        str(edge.get("from_source_unit_id") or "").strip()
        for edge in explicit_edges
    }
    unit_payload = [
        {
            "source_unit_id": unit.get("source_unit_id"),
            "label": unit.get("label"),
            "source_text": unit.get("source_text"),
            "control_type": unit.get("control_type", ""),
            "runtime_directive": unit.get("runtime_directive", ""),
            "edge_obligation": {
                "must_have_inbound": index > 0,
                "must_have_outbound": str(unit.get("control_type") or "")
                not in {"terminal", "handoff"},
                "must_not_have_outbound": str(unit.get("control_type") or "")
                in {"terminal", "handoff"},
                "explicit_inbound_present": str(unit.get("source_unit_id") or "")
                in explicit_inbound,
                "explicit_outbound_present": str(unit.get("source_unit_id") or "")
                in explicit_outbound,
            },
        }
        for index, unit in enumerate(units)
    ]
    repair_feedback_block = (
        "\n\n上轮程序独立校验失败。必须修复以下精确缺陷并重新输出完整 edges，"
        "不得只输出增量边或修改 audit：\n"
        + json.dumps(_repair_feedback, ensure_ascii=False, indent=2)
        if _repair_feedback
        else ""
    )
    prompt = render_mining_prompt(
        "journey/inline_topology_planner_prompt.txt",
        business_desc=str(business_desc or "")[:500],
        business_scenario=str(business_scenario or "")[:500],
        unit_payload=json.dumps(unit_payload, ensure_ascii=False, indent=2),
        explicit_edges=json.dumps(explicit_edges, ensure_ascii=False, indent=2),
        repair_feedback_block=repair_feedback_block,
    )
    try:
        raw = await agent.call_llm(prompt, context=context or {})
        parsed = repair_json(str(raw or ""), return_objects=True)
    except Exception as exc:
        return base_nodes, {
            "applied": False,
            "reason": "planner_call_failed",
            "error": f"{type(exc).__name__}: {exc}",
        }
    raw_edges = parsed.get("edges") if isinstance(parsed, dict) else []
    if not isinstance(raw_edges, list):
        return base_nodes, {"applied": False, "reason": "planner_edges_missing"}
    raw_display_parents = (
        parsed.get("display_parents") if isinstance(parsed, dict) else []
    )
    if not isinstance(raw_display_parents, list):
        raw_display_parents = []

    unit_by_id = {
        str(unit.get("source_unit_id") or ""): unit
        for unit in units
        if str(unit.get("source_unit_id") or "")
    }
    unit_to_node = {
        str(node.get("source_unit_ids")[0]): str(node.get("node_id") or "")
        for node in base_nodes
        if node.get("source_unit_ids")
    }
    combined = explicit_edges + [edge for edge in raw_edges if isinstance(edge, dict)]
    accepted: List[Dict[str, str]] = []
    rejected: List[Dict[str, str]] = []
    seen: set[Tuple[str, str, str]] = set()
    for edge in combined:
        source_unit = str(edge.get("from_source_unit_id") or "").strip()
        target_unit = str(edge.get("to_source_unit_id") or "").strip()
        condition = str(edge.get("condition") or "").strip()
        source = unit_by_id.get(source_unit) or {}
        key = (source_unit, target_unit, _compact(condition))
        if (
            not source_unit
            or not target_unit
            or source_unit == target_unit
            or source_unit not in unit_by_id
            or target_unit not in unit_by_id
            or not condition
            or str(source.get("control_type") or "") in {"terminal", "handoff"}
            or key in seen
        ):
            rejected.append(
                {
                    "from_source_unit_id": source_unit,
                    "to_source_unit_id": target_unit,
                    "condition": condition,
                }
            )
            continue
        seen.add(key)
        accepted.append(
            {
                "from_source_unit_id": source_unit,
                "to_source_unit_id": target_unit,
                "condition": condition,
            }
        )

    nodes_by_id = {str(node.get("node_id") or ""): node for node in base_nodes}
    for node in base_nodes:
        node["transitions"] = []
    for edge in accepted:
        source_id = unit_to_node.get(edge["from_source_unit_id"], "")
        target_id = unit_to_node.get(edge["to_source_unit_id"], "")
        if source_id in nodes_by_id and target_id in nodes_by_id:
            nodes_by_id[source_id]["transitions"].append(
                {
                    "target_state_id": target_id,
                    "condition": edge["condition"],
                    "source": "inline_flow_topology_planner",
                }
            )
    preferred_parent_by_node: Dict[str, str] = {}
    for item in raw_display_parents:
        if not isinstance(item, dict):
            continue
        child_id = unit_to_node.get(str(item.get("source_unit_id") or ""), "")
        parent_id = unit_to_node.get(
            str(item.get("parent_source_unit_id") or ""), ""
        )
        if child_id and parent_id:
            preferred_parent_by_node[child_id] = parent_id
    base_nodes, projection = project_inline_flow_hierarchy(
        base_nodes,
        preferred_parent_by_node=preferred_parent_by_node,
    )
    topology = inline_flow_topology_status(base_nodes)
    hierarchy = inline_flow_hierarchy_status(base_nodes)
    node_to_unit = {node_id: unit_id for unit_id, node_id in unit_to_node.items()}
    coverage_diagnostics = {
        "entry_source_unit_id": str(units[0].get("source_unit_id") or "") if units else "",
        "missing_inbound_source_unit_ids": [
            node_to_unit.get(node_id, node_id)
            for node_id in (topology.get("orphaned") or [])
        ],
        "missing_outbound_source_unit_ids": [
            node_to_unit.get(node_id, node_id)
            for node_id in (topology.get("missing_out") or [])
        ],
        "unreachable_source_unit_ids": [
            node_to_unit.get(node_id, node_id)
            for node_id in (topology.get("unreachable") or [])
        ],
        "terminal_outbound_source_unit_ids": [
            node_to_unit.get(node_id, node_id)
            for node_id in (topology.get("terminal_outbound") or [])
        ],
    }
    if not topology.get("passed") or not hierarchy.get("passed"):
        if _attempt < 1:
            repaired_nodes, repair_meta = await plan_inline_flow_topology_via_llm(
                flow_ir,
                agent=agent,
                business_desc=business_desc,
                business_scenario=business_scenario,
                context=context,
                _repair_feedback={
                    "topology": topology,
                    "hierarchy": hierarchy,
                    "coverage_diagnostics": coverage_diagnostics,
                    "rejected_edges": rejected[:20],
                },
                _attempt=_attempt + 1,
            )
            repair_meta = dict(repair_meta or {})
            repair_meta["local_repair_attempted"] = True
            repair_meta["initial_failure"] = {
                "topology": topology,
                "hierarchy": hierarchy,
                "coverage_diagnostics": coverage_diagnostics,
            }
            return repaired_nodes, repair_meta
        return inline_flow_nodes(flow_ir), {
            "applied": False,
            "reason": "planner_topology_invalid",
            "topology": topology,
            "hierarchy": hierarchy,
            "projection": projection,
            "coverage_diagnostics": coverage_diagnostics,
            "accepted_edges": len(accepted),
            "rejected_edges": rejected,
            "planner_attempts": _attempt + 1,
        }
    return base_nodes, {
        "applied": True,
        "reason": "ok",
        "topology": topology,
        "hierarchy": hierarchy,
        "projection": projection,
        "coverage_diagnostics": coverage_diagnostics,
        "accepted_edges": len(accepted),
        "rejected_edges": rejected,
        "planner_attempts": _attempt + 1,
    }
