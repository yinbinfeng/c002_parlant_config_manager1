"""按主 SOP / guideline / journey 实际引用裁剪 tools，并规范化为 API 输出 schema。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Sequence

from .runtime_variable_filter import (
    _guideline_semantic_parts,
    _is_global_guideline_path,
    _is_main_sop_path,
    _is_usage_scan_path,
    _refs_in_blob,
    _sop_semantic_parts,
    build_variable_file_map_from_agent_root,
    build_variable_semantic_usage_blob,
)

_MIN_REFERENCE_KEY_LEN = 3

_TOOL_OUTPUT_KEYS: tuple[str, ...] = (
    "name",
    "scope",
    "description",
    "inputs_schema",
    "outputs_schema",
)


def _is_global_tool_meta_path(rel_path: str) -> bool:
    path = str(rel_path or "").replace("\\", "/")
    if not path.startswith("03_tools/") or not path.endswith("/tool_meta.json"):
        return False
    if "/step5_" in path:
        return False
    return True


def _is_tool_usage_scan_path(rel_path: str) -> bool:
    path = str(rel_path or "").replace("\\", "/")
    if path.startswith("03_tools/"):
        return False
    if _is_usage_scan_path(path):
        return True
    return path.endswith(("/agent_observations.json", "/sop_observations.json"))


def _tool_reference_keys(item: dict) -> List[str]:
    keys: List[str] = []
    for field in ("name", "tool_name", "tool_id", "id"):
        val = str(item.get(field) or "").strip()
        if len(val) >= _MIN_REFERENCE_KEY_LEN and val not in keys:
            keys.append(val)
    return keys


def _canonical_tool_name(item: dict) -> str:
    for field in ("name", "tool_name"):
        val = str(item.get(field) or "").strip()
        if val:
            return val
    for field in ("tool_id", "id"):
        val = str(item.get(field) or "").strip()
        if len(val) >= _MIN_REFERENCE_KEY_LEN:
            return val
    return ""


def _append_tool_id_list(parts: List[str], ids: Any) -> None:
    if isinstance(ids, list):
        for item in ids:
            if isinstance(item, dict):
                name = _canonical_tool_name(item)
                if name:
                    parts.append(name)
                continue
            text = str(item or "").strip()
            if text:
                parts.append(text)
    elif isinstance(ids, dict):
        name = _canonical_tool_name(ids)
        if name:
            parts.append(name)
    elif ids:
        text = str(ids).strip()
        if text:
            parts.append(text)


def _observation_tool_parts(payload: Any) -> List[str]:
    if not isinstance(payload, dict):
        return []
    parts: List[str] = []
    for key in ("agent_observations", "sop_observations", "observations"):
        for item in payload.get(key) or []:
            if not isinstance(item, dict):
                continue
            condition = str(item.get("condition") or "").strip()
            if condition:
                parts.append(condition)
            _append_tool_id_list(parts, item.get("tools"))
            _append_tool_id_list(parts, item.get("bind_tool_ids"))
            bind_one = str(item.get("bind_tool_id") or "").strip()
            if bind_one:
                parts.append(bind_one)
    return parts


def _tool_attachment_parts(payload: Any) -> List[str]:
    if not isinstance(payload, dict):
        return []
    parts: List[str] = []
    parts.extend(_observation_tool_parts(payload))
    for entry in payload.get("relationship_map") or []:
        if isinstance(entry, dict):
            _append_tool_id_list(parts, entry.get("tool_ids"))
    for state in payload.get("sop_states") or []:
        if not isinstance(state, dict):
            continue
        bind_one = str(state.get("bind_tool_id") or "").strip()
        if bind_one:
            parts.append(bind_one)
        _append_tool_id_list(parts, state.get("bind_tool_ids"))
        if str(state.get("state_type") or "").strip().lower() == "tool":
            _append_tool_id_list(parts, [state.get("tool_name") or state.get("name")])
    for key in ("agent_guidelines", "sop_scoped_guidelines", "guidelines"):
        for item in payload.get(key) or []:
            if not isinstance(item, dict):
                continue
            _append_tool_id_list(parts, item.get("tools"))
            _append_tool_id_list(parts, item.get("bind_tool_ids"))
            bind_one = str(item.get("bind_tool_id") or "").strip()
            if bind_one:
                parts.append(bind_one)
    for item in payload.get("needed_tools") or []:
        if isinstance(item, dict):
            _append_tool_id_list(parts, [item.get("name") or item.get("tool_name")])
    return parts


def build_tool_usage_blob(*, file_map: Dict[str, Any] | None = None) -> str:
    """聚合 tool 运行时引用（不含 tool_meta 定义本身）。"""
    parts: List[str] = []
    scan_map = {
        path: payload
        for path, payload in (file_map or {}).items()
        if _is_tool_usage_scan_path(path)
    }
    base = build_variable_semantic_usage_blob(file_map=scan_map)
    if base.strip():
        parts.append(base)
    for path, payload in scan_map.items():
        parts.extend(_tool_attachment_parts(payload))
    return "\n".join(parts)


def build_tool_scope_blobs(*, file_map: Dict[str, Any] | None = None) -> Dict[str, str]:
    global_guidelines_parts: List[str] = []
    main_sop_parts: List[str] = []
    for path, payload in (file_map or {}).items():
        rel = str(path or "").replace("\\", "/")
        if not _is_tool_usage_scan_path(rel):
            continue
        if _is_global_guideline_path(rel):
            global_guidelines_parts.extend(_guideline_semantic_parts(payload))
            global_guidelines_parts.extend(_tool_attachment_parts(payload))
        elif _is_main_sop_path(rel) and rel.endswith("/sop.json"):
            main_sop_parts.extend(_sop_semantic_parts(payload))
            main_sop_parts.extend(_tool_attachment_parts(payload))
    return {
        "global_guidelines": "\n".join(global_guidelines_parts),
        "main_sop": "\n".join(main_sop_parts),
    }


def tool_scope_for_name(
    name: str,
    *,
    tool_meta_path: str,
    global_guidelines_blob: str,
    main_sop_blob: str,
) -> str:
    refs = [name]
    if _refs_in_blob(refs, global_guidelines_blob) or _refs_in_blob(refs, main_sop_blob):
        return "global"
    if _is_global_tool_meta_path(tool_meta_path):
        return "global"
    return "node"


def _schema_richness(schema: Any) -> int:
    if not isinstance(schema, dict):
        return 0
    props = schema.get("properties")
    if isinstance(props, dict) and props:
        return len(json.dumps(props, ensure_ascii=False))
    return 0


def _default_object_schema() -> dict:
    return {"type": "object", "properties": {}}


def _normalize_schema(raw: Any) -> dict:
    if isinstance(raw, dict) and raw.get("type"):
        out = dict(raw)
        if out.get("type") == "object" and "properties" not in out:
            out["properties"] = {}
        return out
    return _default_object_schema()


def _finalize_tool_record(item: dict, *, scope: str) -> dict:
    name = _canonical_tool_name(item)
    description = str(item.get("description") or item.get("reason") or "").strip()
    return {
        "name": name,
        "scope": scope,
        "description": description,
        "inputs_schema": _normalize_schema(item.get("inputs_schema")),
        "outputs_schema": _normalize_schema(item.get("outputs_schema")),
    }


def filter_tools_referenced_in_agent_files(
    tools: Sequence[Any],
    *,
    file_map: Dict[str, Any] | None = None,
    usage_blob: str | None = None,
    tool_meta_path: str = "",
) -> List[dict]:
    blob = usage_blob if usage_blob is not None else build_tool_usage_blob(file_map=file_map or {})
    if not blob.strip():
        return []
    scope_blobs = build_tool_scope_blobs(file_map=file_map or {})
    kept_by_name: Dict[str, dict] = {}
    order: List[str] = []
    for raw in tools or []:
        if not isinstance(raw, dict):
            continue
        refs = _tool_reference_keys(raw)
        name = _canonical_tool_name(raw)
        if not refs or not name:
            continue
        if not any(ref in blob for ref in refs):
            continue
        scope = tool_scope_for_name(
            name,
            tool_meta_path=tool_meta_path,
            global_guidelines_blob=scope_blobs["global_guidelines"],
            main_sop_blob=scope_blobs["main_sop"],
        )
        record = _finalize_tool_record(raw, scope=scope)
        existing = kept_by_name.get(name)
        if existing is None:
            kept_by_name[name] = record
            order.append(name)
            continue
        if _schema_richness(record["inputs_schema"]) > _schema_richness(existing["inputs_schema"]):
            kept_by_name[name] = record
            existing = kept_by_name[name]
        if scope == "global":
            existing["scope"] = "global"
    return [kept_by_name[name] for name in order]


def normalize_tool_meta_payload(
    payload: dict,
    *,
    file_map: Dict[str, Any] | None = None,
    usage_blob: str | None = None,
    tool_meta_path: str = "",
) -> dict | None:
    if not isinstance(payload, dict):
        return None
    tools = filter_tools_referenced_in_agent_files(
        payload.get("tools") or [],
        file_map=file_map,
        usage_blob=usage_blob,
        tool_meta_path=tool_meta_path,
    )
    if not tools:
        return None
    return {"tools": tools}


def filter_and_normalize_agent_tool_files(
    file_map: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """裁剪未引用 tools，规范化 tool_meta；移除空的 tool_meta / tool_impl。"""
    files = dict(file_map or {})
    usage_blob = build_tool_usage_blob(file_map=files)
    drop_paths: List[str] = []
    for path, payload in list(files.items()):
        rel = str(path or "").replace("\\", "/")
        if not rel.endswith("/tool_meta.json"):
            continue
        normalized = normalize_tool_meta_payload(
            payload if isinstance(payload, dict) else {},
            file_map=files,
            usage_blob=usage_blob,
            tool_meta_path=rel,
        )
        if normalized is None:
            drop_paths.append(rel)
            drop_paths.append(rel.replace("tool_meta.json", "tool_impl.py"))
            continue
        files[path] = normalized
    for path in drop_paths:
        files.pop(path, None)
    return files


def filter_and_normalize_agent_tool_files_from_root(agent_root: Path) -> Dict[str, Any]:
    file_map = build_variable_file_map_from_agent_root(agent_root)
    return filter_and_normalize_agent_tool_files(file_map)
