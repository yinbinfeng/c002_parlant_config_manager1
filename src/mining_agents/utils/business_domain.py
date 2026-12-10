"""Legacy merge helpers.

Business semantics should now come from business input, DeepResearch, and LLM output.
The auto-finance helper names are kept as compatibility shims, but no longer inject
domain-specific variables or tools.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Tuple


def joined_text(*parts: Any) -> str:
    return " ".join(str(p or "") for p in parts if str(p or "").strip()).lower()


def is_auto_context(*parts: Any) -> bool:
    text = joined_text(*parts)
    return any(k in text for k in ("汽车", "新车", "车型", "试驾", "购车", "车辆", "auto", "vehicle", "car"))


def is_finance_context(*parts: Any) -> bool:
    text = joined_text(*parts)
    return any(k in text for k in ("贷款", "金融", "首付", "月供", "分期", "授信", "征信", "loan", "finance", "credit", "installment"))


def is_auto_finance_context(*parts: Any) -> bool:
    text = joined_text(*parts)
    return is_auto_context(text) and is_finance_context(text)


def _merge_by_key(items: List[Dict[str, Any]], additions: Iterable[Dict[str, Any]], keys: Tuple[str, ...]) -> List[Dict[str, Any]]:
    out = [x for x in (items or []) if isinstance(x, dict)]
    seen = set()
    for item in out:
        for key in keys:
            value = str(item.get(key) or "").strip()
            if value:
                seen.add((key, value))
                break
    for raw in additions:
        if not isinstance(raw, dict):
            continue
        marker = None
        for key in keys:
            value = str(raw.get(key) or "").strip()
            if value:
                marker = (key, value)
                break
        if marker and marker in seen:
            continue
        if marker:
            seen.add(marker)
        out.append(dict(raw))
    return out


def merge_tools(items: List[Dict[str, Any]], additions: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return _merge_by_key(items, additions, ("tool_name", "name", "tool_id"))


def merge_variables(items: List[Dict[str, Any]], additions: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return _merge_by_key(items, additions, ("name", "title", "variable_id"))


def auto_finance_variables() -> List[Dict[str, Any]]:
    return []


def auto_loan_precheck_tool() -> Dict[str, Any]:
    return {}


def auto_test_drive_appointment_tool() -> Dict[str, Any]:
    return {}


def auto_send_material_tool(node_name: str = "") -> Dict[str, Any]:
    return {}
