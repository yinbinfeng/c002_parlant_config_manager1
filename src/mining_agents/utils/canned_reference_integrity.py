"""维护 guideline 与 canned response 之间的引用完整性。"""

from __future__ import annotations

from typing import Any, List, Sequence, Tuple


def _normalized_ids(value: Any) -> List[str]:
    items = value if isinstance(value, list) else ([] if value is None else [value])
    result: List[str] = []
    seen: set[str] = set()
    for item in items:
        item_id = str(item or "").strip()
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        result.append(item_id)
    return result


def prune_dangling_canned_guideline_references(
    guidelines: Sequence[Any],
    canned_responses: Sequence[Any],
) -> Tuple[List[dict], List[dict], List[str]]:
    """删除指向不存在元素的双向绑定，保留原有元素顺序。

    该函数只处理悬空引用，不补建绑定，也不改变已有有效绑定的选择关系。
    返回值中的元素均为浅拷贝，调用方可安全写回文件或接口响应。
    """

    guideline_rows = [dict(item) for item in (guidelines or []) if isinstance(item, dict)]
    canned_rows = [dict(item) for item in (canned_responses or []) if isinstance(item, dict)]
    guideline_ids = {
        str(item.get("guideline_id") or "").strip()
        for item in guideline_rows
        if str(item.get("guideline_id") or "").strip()
    }
    canned_ids = {
        str(item.get("canned_response_id") or "").strip()
        for item in canned_rows
        if str(item.get("canned_response_id") or "").strip()
    }
    notes: List[str] = []

    for guideline in guideline_rows:
        if "bind_canned_response_ids" not in guideline:
            continue
        guideline_id = str(guideline.get("guideline_id") or "").strip() or "<unknown>"
        original_ids = _normalized_ids(guideline.get("bind_canned_response_ids"))
        valid_ids = [item_id for item_id in original_ids if item_id in canned_ids]
        for missing_id in [item_id for item_id in original_ids if item_id not in canned_ids]:
            notes.append(f"guideline_missing_canned:{guideline_id}->{missing_id}")
        guideline["bind_canned_response_ids"] = valid_ids

    for canned_response in canned_rows:
        if "bind_guideline_ids" not in canned_response:
            continue
        canned_response_id = (
            str(canned_response.get("canned_response_id") or "").strip() or "<unknown>"
        )
        original_ids = _normalized_ids(canned_response.get("bind_guideline_ids"))
        valid_ids = [item_id for item_id in original_ids if item_id in guideline_ids]
        for missing_id in [item_id for item_id in original_ids if item_id not in guideline_ids]:
            notes.append(f"canned_missing_guideline:{canned_response_id}->{missing_id}")
        canned_response["bind_guideline_ids"] = valid_ids

    return guideline_rows, canned_rows, notes


def reconcile_and_prune_unbound_canned_references(
    guidelines: Sequence[Any],
    canned_responses: Sequence[Any],
) -> Tuple[List[dict], List[dict], List[str]]:
    """Preserve valid links in either direction, make them bidirectional, and drop unbound canned."""

    guideline_rows, canned_rows, notes = prune_dangling_canned_guideline_references(
        guidelines,
        canned_responses,
    )
    guideline_by_id = {
        str(item.get("guideline_id") or "").strip(): item
        for item in guideline_rows
        if str(item.get("guideline_id") or "").strip()
    }
    canned_by_id = {
        str(item.get("canned_response_id") or "").strip(): item
        for item in canned_rows
        if str(item.get("canned_response_id") or "").strip()
    }
    pairs: List[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()

    def add_pair(guideline_id: str, canned_id: str) -> None:
        pair = (guideline_id, canned_id)
        if (
            guideline_id in guideline_by_id
            and canned_id in canned_by_id
            and pair not in seen_pairs
        ):
            seen_pairs.add(pair)
            pairs.append(pair)

    for guideline_id, guideline in guideline_by_id.items():
        for canned_id in _normalized_ids(guideline.get("bind_canned_response_ids")):
            add_pair(guideline_id, canned_id)
    for canned_id, canned in canned_by_id.items():
        for guideline_id in _normalized_ids(canned.get("bind_guideline_ids")):
            add_pair(guideline_id, canned_id)

    for guideline_id, guideline in guideline_by_id.items():
        guideline["bind_canned_response_ids"] = [
            canned_id
            for pair_guideline_id, canned_id in pairs
            if pair_guideline_id == guideline_id
        ]

    bound_canned_ids = {canned_id for _, canned_id in pairs}
    kept_canned: List[dict] = []
    for canned_id, canned in canned_by_id.items():
        if canned_id not in bound_canned_ids:
            notes.append(f"pruned_unbound_canned:{canned_id}")
            continue
        canned["bind_guideline_ids"] = [
            guideline_id
            for guideline_id, pair_canned_id in pairs
            if pair_canned_id == canned_id
        ]
        kept_canned.append(canned)

    return guideline_rows, kept_canned, notes
