"""Align branch skeleton sop_title / sop_description with main-side activation (Step5)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from .parlant_journey_shape import (
    _first_sentence,
    _summarize_llm_condition_themes,
    _truncate_at_boundary,
)

_BRANCH_TITLE_MAX_LEN = 28
_NODE_SHORT_MAX_LEN = 10
_THEME_SHORT_MAX_LEN = 14


def _node_short_label(node_name: str, node_id: str = "", *, max_len: int = _NODE_SHORT_MAX_LEN) -> str:
    name = str(node_name or "").strip()
    for sep in ("，", ",", "：", ":", "、"):
        if sep in name:
            name = name.split(sep, 1)[0].strip()
            break
    label = _truncate_at_boundary(name, max_len)
    return label or str(node_id or "主节点").strip() or "主节点"


def _activation_theme_short(main_activation_condition: str, *, max_len: int = _THEME_SHORT_MAX_LEN) -> str:
    text = str(main_activation_condition or "").strip()
    if not text:
        return "分支场景"
    parts = [p.strip() for p in re.split(r"[；;]", text) if p.strip()]
    raw = _summarize_llm_condition_themes(parts[:4]) if parts else text
    raw = re.split(r"[，,]?如", str(raw or "").strip(), maxsplit=1)[0].strip()
    raw = _truncate_at_boundary(raw, max_len)
    return raw or "分支场景"


def compose_branch_sop_title(
    *,
    node_name: str,
    node_id: str = "",
    main_activation_condition: str,
    max_len: int = _BRANCH_TITLE_MAX_LEN,
) -> str:
    node_s = _node_short_label(node_name, node_id)
    theme_s = _activation_theme_short(main_activation_condition)
    title = f"{node_s}·{theme_s}"
    if len(title) <= max_len:
        return title
    theme_trimmed = _truncate_at_boundary(theme_s, max(6, max_len - len(node_s) - 1))
    title = f"{node_s}·{theme_trimmed}"
    if len(title) <= max_len:
        return title
    return _truncate_at_boundary(title, max_len)


def compose_branch_sop_description(
    *,
    node_name: str,
    node_id: str = "",
    main_activation_condition: str,
    llm_description: str = "",
) -> str:
    act = str(main_activation_condition or "").strip()
    if not act:
        return str(llm_description or "").strip()
    act_summary = _truncate_at_boundary(
        _summarize_llm_condition_themes([act]) or act,
        160,
    )
    node_label = _node_short_label(node_name, node_id, max_len=24)
    head = f"激活条件：{act_summary}。"
    anchor = f"本 branch 挂载于主节点「{node_label}」（{node_id or '—'}）。"
    body = str(llm_description or "").strip()
    if body.startswith("激活条件：") or (act_summary[:24] and act_summary[:24] in body[:100]):
        return body
    if body:
        return f"{head}{anchor}{body}"
    return (
        f"{head}{anchor}"
        "进入分支后按 sop_states 完成澄清、分流、处置，并在末态 return_to_parent 回归主流程。"
    )


def align_branch_skeleton_title_description(
    skeleton: Dict[str, Any],
    *,
    node_name: str,
    node_id: str = "",
    main_activation_condition: str,
) -> Tuple[Dict[str, Any], List[str]]:
    """Rewrite skeleton sop_title/sop_description to anchor on prescribed activation."""
    out = dict(skeleton or {})
    act = str(main_activation_condition or "").strip()
    if not act or out.get("need_branch") is False:
        return out, []

    old_title = str(out.get("sop_title") or "").strip()
    old_desc = str(out.get("sop_description") or "").strip()
    new_title = compose_branch_sop_title(
        node_name=node_name,
        node_id=node_id,
        main_activation_condition=act,
    )
    new_desc = compose_branch_sop_description(
        node_name=node_name,
        node_id=node_id,
        main_activation_condition=act,
        llm_description=old_desc,
    )
    patches: List[str] = []
    if new_title and new_title != old_title:
        out["sop_title"] = new_title
        patches.append("align_sop_title_to_activation")
    if new_desc and new_desc != old_desc:
        out["sop_description"] = new_desc
        patches.append("align_sop_description_to_activation")
    return out, patches
