"""规范 glossary_master API 输出字段。"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence

_GLOSSARY_TERM_STRIPPED_FIELDS: tuple[str, ...] = ("language",)


def normalize_glossary_term(item: dict) -> dict:
    if not isinstance(item, dict):
        return {}
    return {k: v for k, v in item.items() if k not in _GLOSSARY_TERM_STRIPPED_FIELDS}


def normalize_glossary_master_payload(payload: dict) -> dict:
    if not isinstance(payload, dict):
        return {}
    out = dict(payload)
    terms = out.get("terms")
    if isinstance(terms, list):
        out["terms"] = [normalize_glossary_term(x) for x in terms if isinstance(x, dict)]
    for key in _GLOSSARY_TERM_STRIPPED_FIELDS:
        out.pop(key, None)
    return out


def normalize_glossary_terms(items: Sequence[Any]) -> List[dict]:
    return [normalize_glossary_term(x) for x in (items or []) if isinstance(x, dict)]
