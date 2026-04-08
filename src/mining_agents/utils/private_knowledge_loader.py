#!/usr/bin/env python3
"""
private_knowledge_loader.py
文件格式: Python 源码

可选私域知识加载器：
- 支持从 Excel（.xlsx/.xlsm）读取基础私域知识
- 支持从 JSON 文件直接读取标准化结构
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List
from datetime import datetime
import json


def _norm_key(text: str) -> str:
    return "".join((text or "").strip().lower().split())


def _detect_field(header_map: Dict[str, int], aliases: List[str]) -> int:
    for name, idx in header_map.items():
        if any(alias in name for alias in aliases):
            return idx
    return -1


def _empty_payload(source: str) -> Dict[str, Any]:
    return {
        "version": datetime.now().strftime("%Y-%m-%d"),
        "source": source,
        "glossary": [],
        "objections": [],
        "compliance_rules": [],
        "journey_hints": [],
        "canned_response_hints": [],
        "raw_rows_count": 0,
    }


def _load_from_json(path: Path) -> Dict[str, Any]:
    payload = _empty_payload(str(path))
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("private knowledge json must be an object")
    payload.update(data)
    payload.setdefault("source", str(path))
    payload.setdefault("version", datetime.now().strftime("%Y-%m-%d"))
    return payload


def _load_from_excel(path: Path) -> Dict[str, Any]:
    try:
        from openpyxl import load_workbook
    except ImportError as ie:
        raise RuntimeError(
            "读取 Excel 私域知识需要 openpyxl。请先安装：pip install openpyxl"
        ) from ie

    wb = load_workbook(filename=str(path), read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    payload = _empty_payload(str(path))
    if not rows:
        return payload

    headers = [str(x or "").strip() for x in rows[0]]
    header_map = {_norm_key(h): i for i, h in enumerate(headers) if h}
    if not header_map:
        return payload

    idx_type = _detect_field(header_map, ["type", "类型", "类别", "kind", "tag"])
    idx_term = _detect_field(header_map, ["term", "术语", "keyword", "关键词"])
    idx_def = _detect_field(header_map, ["definition", "定义", "说明", "desc", "description"])
    idx_pattern = _detect_field(header_map, ["pattern", "异议", "拒绝", "objection", "trigger"])
    idx_action = _detect_field(header_map, ["action", "建议", "response", "处理", "hint"])
    idx_must = _detect_field(header_map, ["must", "必须", "required"])
    idx_forbidden = _detect_field(header_map, ["forbidden", "禁止", "禁用"])
    idx_node = _detect_field(header_map, ["node", "节点", "journey", "阶段"])
    idx_branch = _detect_field(header_map, ["branch", "分支", "子流程"])
    idx_canned = _detect_field(header_map, ["canned", "话术", "模板", "template"])

    for row in rows[1:]:
        vals = ["" if v is None else str(v).strip() for v in row]
        typ = vals[idx_type] if idx_type >= 0 and idx_type < len(vals) else ""
        typ_norm = _norm_key(typ)

        term = vals[idx_term] if idx_term >= 0 and idx_term < len(vals) else ""
        definition = vals[idx_def] if idx_def >= 0 and idx_def < len(vals) else ""
        pattern = vals[idx_pattern] if idx_pattern >= 0 and idx_pattern < len(vals) else ""
        action = vals[idx_action] if idx_action >= 0 and idx_action < len(vals) else ""
        must = vals[idx_must] if idx_must >= 0 and idx_must < len(vals) else ""
        forbidden = vals[idx_forbidden] if idx_forbidden >= 0 and idx_forbidden < len(vals) else ""
        node = vals[idx_node] if idx_node >= 0 and idx_node < len(vals) else ""
        branch = vals[idx_branch] if idx_branch >= 0 and idx_branch < len(vals) else ""
        canned = vals[idx_canned] if idx_canned >= 0 and idx_canned < len(vals) else ""

        if typ_norm in ("glossary", "术语") or (term and definition and not pattern and not must):
            payload["glossary"].append({"term": term, "definition": definition})
        elif typ_norm in ("objection", "异议", "拒绝") or (pattern and action):
            payload["objections"].append({"pattern": pattern, "response_hint": action})
        elif typ_norm in ("compliance", "合规", "rule") or must or forbidden:
            payload["compliance_rules"].append({"must": must, "forbidden": forbidden, "note": definition or action})
        elif typ_norm in ("journey", "分支", "branch") or (node and branch):
            payload["journey_hints"].append({"main_node": node, "branch_type": branch, "hint": action or definition})
        elif typ_norm in ("canned", "话术", "template") or canned:
            payload["canned_response_hints"].append({"intent": term or pattern or node, "template": canned or action})

    payload["raw_rows_count"] = max(0, len(rows) - 1)
    return payload


def load_private_knowledge(file_path: str) -> Dict[str, Any]:
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"private knowledge file not found: {path}")
    ext = path.suffix.lower()
    if ext == ".json":
        return _load_from_json(path)
    if ext in (".xlsx", ".xlsm"):
        return _load_from_excel(path)
    raise ValueError(f"unsupported private knowledge file type: {ext}")
