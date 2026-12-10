"""Strip internal-only fields from API return payloads and normalize guideline shape."""

from __future__ import annotations

from typing import Any

_AGENT_GUIDELINES_STRIPPED_TOP_LEVEL: tuple[str, ...] = (
    "agent_canned_responses",
    "guardrail_mode",
)

_GUIDELINE_ITEM_STRIPPED_FIELDS: tuple[str, ...] = (
    "exclusions",
    "keep_mode",
    "keep_reason",
)

GUIDELINE_SCOPE_GLOBAL = "Global"
GUIDELINE_SCOPE_JOURNEY = "Journey"

# guideline.description：condition 的补充说明（含 few-shot 命中样例），硬上限
GUIDELINE_DESCRIPTION_MAX_LEN = 80


def clip_guideline_description(
    text: str,
    *,
    max_len: int = GUIDELINE_DESCRIPTION_MAX_LEN,
) -> str:
    t = str(text or "").strip()
    if len(t) <= max_len:
        return t
    if max_len <= 1:
        return t[:max_len]
    return t[: max_len - 1].rstrip() + "…"


def _infer_guideline_desc_language(*texts: str) -> str:
    blob = "".join(str(x or "") for x in texts)
    if not blob:
        return "zh-CN"
    cjk = sum(1 for ch in blob if "\u4e00" <= ch <= "\u9fff")
    return "zh-CN" if cjk >= max(1, len(blob) // 8) else "en-US"


def build_fallback_guideline_description(condition: str, *, language: str = "") -> str:
    """当 LLM 未给出 description 时，基于 condition 生成补充+few-shot 样例（≤80字）。"""
    cond = str(condition or "").strip()
    lang = language or _infer_guideline_desc_language(cond)
    cue = cond[:18] if cond else ""
    if str(lang).lower().startswith("en"):
        if cue:
            base = (
                f"Hit when utterances match '{cue}' "
                f"(e.g. direct ask / confirm / related intent)."
            )
        else:
            base = "Hit when the customer directly asks, confirms, or shows related intent."
    else:
        if cue:
            base = f"命中样例：客户提及「{cue}」同类表述；如直接追问、确认或表达相关意图时。"
        else:
            base = "命中样例：客户出现与本条件同类的直接表述、追问或确认意图时。"
    return clip_guideline_description(base)


def ensure_guideline_description(item: dict, *, language: str = "") -> dict:
    """保证 guideline.description 非空且不超过 GUIDELINE_DESCRIPTION_MAX_LEN。"""
    if not isinstance(item, dict):
        return item
    out = item
    cond = str(out.get("condition") or "").strip()
    act = str(out.get("action") or "").strip()
    desc = str(out.get("description") or "").strip()
    lang = language or _infer_guideline_desc_language(cond, act, desc)
    if not desc:
        desc = build_fallback_guideline_description(cond, language=lang)
    out["description"] = clip_guideline_description(desc)
    return out


def ensure_guidelines_descriptions(guidelines: Any, *, language: str = "") -> list:
    """批量保证 guideline 列表中每条 description 非空且≤80字。"""
    if not isinstance(guidelines, list):
        return []
    out: list = []
    for g in guidelines:
        if isinstance(g, dict):
            out.append(ensure_guideline_description(dict(g), language=language))
        else:
            out.append(g)
    return out


def _strip_guideline_item_internal_fields(item: dict) -> dict:
    out = dict(item)
    for key in _GUIDELINE_ITEM_STRIPPED_FIELDS:
        out.pop(key, None)
    return out


def _normalize_guideline_item_scope(item: dict, *, scope: str) -> dict:
    out = _strip_guideline_item_internal_fields(item)
    out["scope"] = scope
    return ensure_guideline_description(out)


def strip_source_fields(obj: Any) -> None:
    """Remove internal provenance ``source`` keys (e.g. llm_business_repair)."""
    if isinstance(obj, dict):
        obj.pop("source", None)
        for value in obj.values():
            strip_source_fields(value)
    elif isinstance(obj, list):
        for item in obj:
            strip_source_fields(item)


def normalize_agent_guidelines_payload(payload: dict) -> dict:
    """Normalize global guideline scope and force every agent priority to 1."""
    if not isinstance(payload, dict):
        return {}
    out = dict(payload)
    for key in _AGENT_GUIDELINES_STRIPPED_TOP_LEVEL:
        out.pop(key, None)
    guidelines = out.get("agent_guidelines")
    if isinstance(guidelines, list):
        normalized: list = []
        for guideline in guidelines:
            if not isinstance(guideline, dict):
                normalized.append(guideline)
                continue
            item = _normalize_guideline_item_scope(
                guideline, scope=GUIDELINE_SCOPE_GLOBAL
            )
            item["priority"] = 1
            normalized.append(item)
        out["agent_guidelines"] = normalized
    return out


def normalize_sop_guidelines_payload(payload: dict) -> dict:
    """Normalize journey-local guideline scope and force every priority to 1."""
    if not isinstance(payload, dict):
        return {}
    out = dict(payload)
    guidelines = out.get("sop_scoped_guidelines")
    if isinstance(guidelines, list):
        normalized: list = []
        for guideline in guidelines:
            if not isinstance(guideline, dict):
                normalized.append(guideline)
                continue
            item = _normalize_guideline_item_scope(
                guideline, scope=GUIDELINE_SCOPE_JOURNEY
            )
            item["priority"] = 1
            normalized.append(item)
        out["sop_scoped_guidelines"] = normalized
    return out
