"""按技能包内实际引用校正 retriever scope（global / node）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Sequence

from .runtime_variable_filter import (
    _guideline_semantic_parts,
    _is_global_guideline_path,
    _is_main_sop_path,
    _is_usage_scan_path,
    _payload_text,
    _refs_in_blob,
    _sop_semantic_parts,
    _tool_semantic_parts,
    build_variable_file_map_from_agent_root,
    build_variable_semantic_usage_blob,
)

_MIN_REFERENCE_KEY_LEN = 3


def _is_global_tool_path(rel_path: str) -> bool:
    path = str(rel_path or "").replace("\\", "/")
    if not path.startswith("03_tools/") or not path.endswith("/tool_meta.json"):
        return False
    if "/step5_node_" in path:
        return False
    return True


def _retriever_reference_keys(item: dict) -> List[str]:
    keys: List[str] = []
    for field in ("id", "retriever_id", "name"):
        val = str(item.get(field) or "").strip()
        if len(val) >= _MIN_REFERENCE_KEY_LEN and val not in keys:
            keys.append(val)
    return keys


def _append_id_list(parts: List[str], ids: Any) -> None:
    if isinstance(ids, list):
        for item in ids:
            text = str(item or "").strip()
            if text:
                parts.append(text)
    elif ids:
        text = str(ids).strip()
        if text:
            parts.append(text)


def _retriever_attachment_parts(payload: Any) -> List[str]:
    """Parlant attach_retriever 绑定字段（relationship_map / state / guideline）。"""
    if not isinstance(payload, dict):
        return []
    parts: List[str] = []
    for entry in payload.get("relationship_map") or []:
        if isinstance(entry, dict):
            _append_id_list(parts, entry.get("retriever_ids"))
    for state in payload.get("sop_states") or []:
        if not isinstance(state, dict):
            continue
        _append_id_list(parts, state.get("bind_retriever_ids"))
        _append_id_list(parts, state.get("retriever_ids"))
    for key in ("agent_guidelines", "sop_scoped_guidelines", "guidelines"):
        for item in payload.get(key) or []:
            if not isinstance(item, dict):
                continue
            _append_id_list(parts, item.get("bind_retriever_ids"))
            _append_id_list(parts, item.get("retriever_ids"))
    for item in payload.get("needed_retrievers") or []:
        if isinstance(item, dict):
            _append_id_list(parts, [item.get("retriever_id") or item.get("id")])
    return parts


def build_retriever_semantic_usage_blob(
    *,
    file_map: Dict[str, Any] | None = None,
) -> str:
    """聚合 retriever 运行时引用：语义字段 + attach 绑定，不含 description 叙述。"""
    parts: List[str] = []
    base = build_variable_semantic_usage_blob(file_map=file_map or {})
    if base.strip():
        parts.append(base)
    for path, payload in (file_map or {}).items():
        if not _is_usage_scan_path(path):
            continue
        parts.extend(_retriever_attachment_parts(payload))
    return "\n".join(parts)


def build_retriever_scope_blobs(*, file_map: Dict[str, Any] | None = None) -> Dict[str, str]:
    global_guidelines_parts: List[str] = []
    main_sop_parts: List[str] = []
    global_tools_parts: List[str] = []
    for path, payload in (file_map or {}).items():
        rel = str(path or "").replace("\\", "/")
        if not _is_usage_scan_path(rel):
            continue
        if _is_global_guideline_path(rel):
            global_guidelines_parts.extend(_guideline_semantic_parts(payload))
            global_guidelines_parts.extend(_retriever_attachment_parts(payload))
        elif _is_main_sop_path(rel) and rel.endswith("/sop.json"):
            main_sop_parts.extend(_sop_semantic_parts(payload))
            main_sop_parts.extend(_retriever_attachment_parts(payload))
        elif _is_global_tool_path(rel):
            global_tools_parts.extend(_tool_semantic_parts(payload))
    return {
        "global_guidelines": "\n".join(global_guidelines_parts),
        "main_sop": "\n".join(main_sop_parts),
        "global_tools": "\n".join(global_tools_parts),
    }


def retriever_scope_for_keys(
    refs: Sequence[str],
    *,
    global_guidelines_blob: str,
    main_sop_blob: str,
    global_tools_blob: str,
) -> str:
    in_global_guidelines = _refs_in_blob(refs, global_guidelines_blob)
    in_main_sop = _refs_in_blob(refs, main_sop_blob)
    in_global_tools = _refs_in_blob(refs, global_tools_blob)
    if (in_global_guidelines and in_main_sop) or in_global_tools:
        return "global"
    return "node"


_RETRIEVER_OUTPUT_KEYS: tuple[str, ...] = (
    "id",
    "retriever_id",
    "scope",
    "title",
    "description",
    "query_intent",
)

_RETRIEVER_STRIPPED_FIELDS: tuple[str, ...] = (
    "state_ids",
    "reason",
    "source_node_id",
    "source_node_name",
    "source_journey",
)


def _sop_blob_for_retriever_refs(payload: dict) -> str:
    parts = _sop_semantic_parts(payload)
    parts.extend(_retriever_attachment_parts(payload))
    return "\n".join(parts)


def _resolve_source_sop_id_for_retriever(
    refs: Sequence[str],
    *,
    file_map: Dict[str, Any] | None = None,
    existing: str = "",
) -> str:
    """从引用该 retriever 的 journey sop.json 推断 source_sop_id（优先 branch）。"""
    sid = str(existing or "").strip()
    if sid:
        return sid
    candidates: List[tuple[str, str, bool]] = []
    for path, payload in (file_map or {}).items():
        rel = str(path or "").replace("\\", "/")
        if not rel.endswith("/sop.json") or not isinstance(payload, dict):
            continue
        sop_id = str(payload.get("sop_id") or "").strip()
        if not sop_id:
            continue
        blob = _sop_blob_for_retriever_refs(payload)
        if blob.strip() and any(ref in blob for ref in refs):
            candidates.append((rel, sop_id, _is_main_sop_path(rel)))
    if not candidates:
        return ""
    branch_hits = [c for c in candidates if not c[2]]
    if len(branch_hits) == 1:
        return branch_hits[0][1]
    if len(branch_hits) > 1:
        branch_hits.sort(key=lambda x: x[0])
        return branch_hits[0][1]
    if len(candidates) == 1:
        return candidates[0][1]
    candidates.sort(key=lambda x: x[0])
    return candidates[0][1]


def _finalize_retriever_record(item: dict) -> dict:
    cleaned = {k: item[k] for k in _RETRIEVER_OUTPUT_KEYS if k in item}
    scope = str(cleaned.get("scope") or "node").strip()
    if scope == "node":
        source_sop_id = str(item.get("source_sop_id") or "").strip()
        if source_sop_id:
            cleaned["source_sop_id"] = source_sop_id
    for key in _RETRIEVER_STRIPPED_FIELDS:
        cleaned.pop(key, None)
    return cleaned


def filter_retrievers_referenced_in_agent_files(
    retrievers: Sequence[Any],
    *,
    file_map: Dict[str, Any] | None = None,
    usage_blob: str | None = None,
) -> List[dict]:
    """仅保留在 guideline/SOP 语义字段或 attach 绑定中出现过的 retriever。"""
    from .retriever_normalization import CANONICAL_GLOBAL_RETRIEVER_IDS

    blob = (
        usage_blob
        if usage_blob is not None
        else build_retriever_semantic_usage_blob(file_map=file_map or {})
    )

    kept: List[dict] = []
    seen_ids: set[str] = set()
    for raw in retrievers or []:
        if not isinstance(raw, dict):
            continue
        refs = _retriever_reference_keys(raw)
        if not refs:
            continue
        rid = refs[0]
        if rid in CANONICAL_GLOBAL_RETRIEVER_IDS and rid not in seen_ids:
            kept.append(dict(raw))
            seen_ids.add(rid)
            continue
        if blob.strip() and any(ref in blob for ref in refs):
            kept.append(dict(raw))
            seen_ids.add(rid)
    return kept


def reconcile_retriever_scopes(
    retrievers: Sequence[Any],
    *,
    file_map: Dict[str, Any] | None = None,
) -> List[dict]:
    """global：同时出现在全局 guideline + 主 SOP，或出现在全局 tools；否则 node。"""
    blobs = build_retriever_scope_blobs(file_map=file_map or {})
    out: List[dict] = []
    for raw in retrievers or []:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        refs = _retriever_reference_keys(item)
        if not refs:
            continue
        scope = retriever_scope_for_keys(
            refs,
            global_guidelines_blob=blobs["global_guidelines"],
            main_sop_blob=blobs["main_sop"],
            global_tools_blob=blobs["global_tools"],
        )
        rid = refs[0]
        item["id"] = rid
        item["retriever_id"] = rid
        item["scope"] = scope
        if scope == "node":
            item["source_sop_id"] = _resolve_source_sop_id_for_retriever(
                refs,
                file_map=file_map,
                existing=str(item.get("source_sop_id") or ""),
            )
        else:
            item.pop("source_sop_id", None)
        out.append(_finalize_retriever_record(item))
    return out


def filter_and_reconcile_retriever_scopes(
    retrievers: Sequence[Any],
    *,
    file_map: Dict[str, Any] | None = None,
    usage_blob: str | None = None,
) -> List[dict]:
    """先按引用裁剪 retriever，再校正 scope。"""
    filtered = filter_retrievers_referenced_in_agent_files(
        retrievers,
        file_map=file_map,
        usage_blob=usage_blob,
    )
    return reconcile_retriever_scopes(filtered, file_map=file_map)


def reconcile_retriever_scopes_from_root(
    retrievers: Sequence[Any],
    agent_root: Path,
) -> List[dict]:
    file_map = build_variable_file_map_from_agent_root(agent_root)
    return filter_and_reconcile_retriever_scopes(retrievers, file_map=file_map)


def filter_and_reconcile_retriever_scopes_from_root(
    retrievers: Sequence[Any],
    agent_root: Path,
) -> List[dict]:
    file_map = build_variable_file_map_from_agent_root(agent_root)
    usage_blob = build_retriever_semantic_usage_blob(file_map=file_map)
    return filter_and_reconcile_retriever_scopes(
        retrievers,
        file_map=file_map,
        usage_blob=usage_blob,
    )
