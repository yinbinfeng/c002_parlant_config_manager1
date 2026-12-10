"""从 SOP / 澄清答案 / 场景配置抽取 Parlant variables。

业务 detect 词与最小变量集全部来自 ``system_config.variable_extract``，本模块不硬编码领域词表。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Sequence

from .journey_quality_config import variable_extract_settings
from .runtime_variable_filter import normalize_variable_identifier

_NON_ID_RE = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)


def _to_var_id(raw: str) -> str:
    return normalize_variable_identifier(raw, max_len=48)


def _iter_texts(values: Iterable[Any]) -> Iterable[str]:
    for v in values:
        if isinstance(v, str) and v.strip():
            yield v
        elif isinstance(v, dict):
            for k in (
                "instruction",
                "node_key_info",
                "body",
                "node_name",
                "state_name",
                "sop",
                "answer",
                "question",
            ):
                s = v.get(k)
                if isinstance(s, str) and s.strip():
                    yield s
            for nested in v.get("transitions") or []:
                if isinstance(nested, dict):
                    c = nested.get("condition")
                    if isinstance(c, str) and c.strip():
                        yield c
        elif isinstance(v, list):
            yield from _iter_texts(v)


def extract_placeholder_variables(texts: Sequence[str]) -> List[Dict[str, str]]:
    """抽取配置定义的 #槽# / {槽} 占位为 variables。"""
    settings = variable_extract_settings()
    try:
        hash_re = re.compile(settings["hash_slot_regex"])
    except re.error:
        hash_re = re.compile(r"#([^#\n]{1,40})#")
    try:
        brace_re = re.compile(settings["brace_slot_regex"])
    except re.error:
        brace_re = re.compile(r"\{([^{}\n]{1,40})\}")
    out: List[Dict[str, str]] = []
    seen: set[str] = set()
    for text in texts:
        for m in hash_re.finditer(str(text or "")):
            vid = _to_var_id(m.group(1))
            if not vid or vid.casefold() in seen:
                continue
            seen.add(vid.casefold())
            out.append(
                {
                    "id": vid,
                    "name": vid,
                    "title": vid,
                    "description": f"SOP 槽位：{m.group(1).strip()}",
                }
            )
        for m in brace_re.finditer(str(text or "")):
            vid = _to_var_id(m.group(1))
            if not vid or vid.casefold() in seen:
                continue
            seen.add(vid.casefold())
            out.append(
                {
                    "id": vid,
                    "name": vid,
                    "title": vid,
                    "description": f"SOP 占位：{m.group(1).strip()}",
                }
            )
    return out


def extract_domain_min_variables(corpus: str) -> List[Dict[str, str]]:
    """按配置 domain_packs 命中最优场景，返回最小变量集。"""
    settings = variable_extract_settings()
    text = str(corpus or "")
    best_items: List[tuple[str, str]] | None = None
    best_hits = 0
    for pack in settings.get("domain_packs") or []:
        detect = pack.get("detect") or []
        hits = sum(1 for k in detect if k in text)
        if hits > best_hits:
            best_hits = hits
            best_items = list(pack.get("variables") or [])
    picked: List[Dict[str, str]] = []
    for vid, desc in best_items or list(settings.get("generic_min_variables") or []):
        picked.append(
            {"id": vid, "name": vid, "title": vid, "description": desc}
        )
    return picked


def extract_variables_from_sop_context(
    *,
    sop_text: str = "",
    nodes: Sequence[Any] | None = None,
    questions: Sequence[Any] | None = None,
    business_desc: str = "",
    business_scenario: str = "",
    use_case: str = "",
    max_variables: int | None = None,
) -> List[Dict[str, Any]]:
    """综合抽取 variables，去重后截断到配置上限。"""
    settings = variable_extract_settings()
    limit = int(max_variables) if max_variables is not None else int(settings["max_variables"])
    corpus_parts = [
        sop_text,
        business_desc,
        business_scenario,
        use_case,
        *[str(x) for x in _iter_texts(nodes or [])],
        *[str(x) for x in _iter_texts(questions or [])],
    ]
    corpus = "\n".join(p for p in corpus_parts if p)
    merged: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []

    def _add(item: Dict[str, Any]) -> None:
        vid = _to_var_id(item.get("id") or item.get("name") or item.get("title") or "")
        if not vid:
            return
        key = vid.casefold()
        if key not in merged:
            merged[key] = {
                "id": vid,
                "name": vid,
                "title": vid,
                "description": str(item.get("description") or "").strip(),
                "values": list(item.get("values") or [])
                if isinstance(item.get("values"), list)
                else [],
                "scope": str(item.get("scope") or "main_sop").strip() or "main_sop",
            }
            order.append(key)
            return
        cur = merged[key]
        desc = str(item.get("description") or "").strip()
        if len(desc) > len(str(cur.get("description") or "")):
            cur["description"] = desc

    for item in extract_placeholder_variables(corpus_parts):
        _add(item)
    for item in extract_domain_min_variables(corpus):
        _add(item)

    return [merged[k] for k in order[: max(0, limit)]]
