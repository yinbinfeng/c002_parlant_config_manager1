"""Variable values 抽取：规则兜底 + Step7 LLM 精炼。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

from json_repair import repair_json

from .language_utils import (
    contains_cjk_text,
    is_english_language,
    uses_pipeline_llm_language_rewrite,
)
from .logger import logger

_KEEP_VALUE_RE = re.compile(r"^(true|false|yes|no|\d+(?:\.\d+)?)$", re.IGNORECASE)


def _load_prompt(name: str) -> str:
    path = Path(__file__).resolve().parents[1] / "prompts" / name
    if not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def _extract_json_obj(text: str) -> Dict[str, Any]:
    if not str(text or "").strip():
        return {}
    try:
        obj = repair_json(str(text), return_objects=True)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    return {}


def _expand_slash_enum_token(token: str) -> List[str]:
    part = str(token or "").strip()
    if not part or "/" not in part:
        return [part] if part else []
    pieces = [p.strip() for p in part.split("/") if p.strip()]
    if 2 <= len(pieces) <= 8 and all(len(p) <= 24 for p in pieces):
        return pieces
    return [part]


def parse_variable_values_from_description(description: Any) -> List[str]:
    """从 description 规则抽取 values（API/Step7 共用兜底）。"""
    text = str(description or "").strip()
    if not text:
        return []
    for sep in ("：", ":"):
        if sep in text:
            tail = text.split(sep, 1)[1].strip()
            if not tail:
                return []
            values: List[str] = []
            for chunk in re.split(r"[,，]", tail):
                values.extend(_expand_slash_enum_token(chunk))
            return [v for v in values if v]
    return []


def _sanitize_values(raw: Any) -> List[str]:
    if not isinstance(raw, list):
        return []
    out: List[str] = []
    seen: set[str] = set()
    for item in raw:
        val = str(item or "").strip()
        if not val or len(val) > 32 or val in seen:
            continue
        seen.add(val)
        out.append(val)
        if len(out) >= 12:
            break
    return out


def enrich_variable_values_with_rules(variables: List[dict]) -> List[dict]:
    """规则兜底：为缺 values 的 variable 填充枚举。"""
    out: List[dict] = []
    for raw in variables or []:
        if not isinstance(raw, dict):
            continue
        row = dict(raw)
        existing = row.get("values")
        if isinstance(existing, list) and existing:
            row["values"] = _sanitize_values(existing)
        else:
            row["values"] = parse_variable_values_from_description(row.get("description"))
        out.append(row)
    return out


async def enrich_variable_values_via_llm(
    variables: List[dict],
    *,
    llm_agent: Any,
    context: Dict[str, Any],
    max_retries: int = 1,
) -> Tuple[List[dict], List[str]]:
    """LLM 批量抽取 variable values；失败时保留已有 values。"""
    notes: List[str] = []
    if not variables:
        return [], notes
    if llm_agent is None or not hasattr(llm_agent, "call_llm"):
        return enrich_variable_values_with_rules(variables), ["variable_values_llm_skipped:no_agent"]

    system = _load_prompt("variable_values_enrich_system.txt")
    user_tpl = _load_prompt("variable_values_enrich_user.txt")
    if not system or not user_tpl:
        return enrich_variable_values_with_rules(variables), ["variable_values_llm_skipped:prompt_missing"]

    payload_vars = [
        {
            "id": str(v.get("id") or v.get("title") or "").strip(),
            "description": str(v.get("description") or "").strip(),
        }
        for v in variables
        if isinstance(v, dict) and str(v.get("id") or v.get("title") or "").strip()
    ]
    if not payload_vars:
        return enrich_variable_values_with_rules(variables), notes

    primary_language = str(context.get("primary_language") or "zh-CN")
    business_desc = str(context.get("business_desc") or context.get("business_scenario") or "")[:1500]
    user = (
        user_tpl.replace("{business_desc}", business_desc)
        .replace("{primary_language}", primary_language)
        .replace("{variables_json}", json.dumps(payload_vars, ensure_ascii=False, indent=2))
    )

    parsed: Dict[str, Any] = {}
    for attempt in range(max_retries + 1):
        try:
            response = await llm_agent.call_llm(
                f"{system}\n\n{user}",
                context={"task": "variable_values_enrich", "primary_language": primary_language},
            )
            parsed = _extract_json_obj(str(response or ""))
            if parsed.get("variables"):
                break
        except Exception as e:
            logger.warning("variable_values_enrich LLM failed attempt=%d: %s", attempt, e)
            notes.append(f"variable_values_llm_failed:{type(e).__name__}")
            break

    value_by_id: Dict[str, List[str]] = {}
    for row in parsed.get("variables") or []:
        if not isinstance(row, dict):
            continue
        vid = str(row.get("id") or "").strip()
        if not vid:
            continue
        vals = _sanitize_values(row.get("values"))
        if vals:
            value_by_id[vid] = vals

    if not value_by_id:
        notes.append("variable_values_llm_empty:using_rules")
        return enrich_variable_values_with_rules(variables), notes

    out: List[dict] = []
    for raw in variables:
        if not isinstance(raw, dict):
            continue
        row = dict(raw)
        vid = str(row.get("id") or row.get("title") or "").strip()
        if vid in value_by_id:
            row["values"] = value_by_id[vid]
        elif not row.get("values"):
            row["values"] = parse_variable_values_from_description(row.get("description"))
        else:
            row["values"] = _sanitize_values(row.get("values"))
        out.append(row)

    notes.extend(str(x) for x in (parsed.get("notes") or []) if str(x).strip())
    logger.info("variable_values_enrich: enriched=%d/%d", len(value_by_id), len(payload_vars))
    return out, notes


def variable_texts_need_language_rewrite(
    variables: List[dict],
    *,
    primary_language: str,
) -> bool:
    """True when description/values still look like source Chinese under a non-zh target."""
    if not uses_pipeline_llm_language_rewrite(primary_language):
        return False
    for item in variables or []:
        if not isinstance(item, dict):
            continue
        blob = str(item.get("description") or "")
        for value in item.get("values") or []:
            blob += str(value or "")
        if contains_cjk_text(blob):
            return True
    return False


def apply_translated_variable_texts(
    variables: List[dict],
    translated: List[dict],
) -> List[dict]:
    """Merge translated description/values; never change id/name/title."""
    by_id: Dict[str, Dict[str, Any]] = {}
    for item in translated or []:
        if not isinstance(item, dict):
            continue
        vid = str(item.get("id") or item.get("title") or "").strip()
        if vid:
            by_id[vid] = item
    out: List[dict] = []
    for raw in variables or []:
        if not isinstance(raw, dict):
            continue
        row = dict(raw)
        vid = str(row.get("id") or row.get("title") or "").strip()
        mapped = by_id.get(vid) or {}
        desc = str(mapped.get("description") or "").strip()
        if desc:
            row["description"] = desc
        incoming = mapped.get("values")
        if isinstance(incoming, list):
            merged: List[str] = []
            original = [
                str(value).strip()
                for value in (row.get("values") or [])
                if str(value).strip()
            ]
            for index, value in enumerate(incoming):
                token = str(value or "").strip()
                src = original[index] if index < len(original) else ""
                if src and _KEEP_VALUE_RE.match(src):
                    merged.append(src)
                elif token:
                    merged.append(token)
            if merged:
                row["values"] = merged
        out.append(row)
    return out


async def translate_variable_description_and_values(
    variables: List[dict],
    *,
    primary_language: str,
    agent: Any = None,
) -> List[dict]:
    """Translate variable description and values into the requested primary language."""
    items = [dict(item) for item in (variables or []) if isinstance(item, dict)]
    if not items or not variable_texts_need_language_rewrite(
        items, primary_language=primary_language
    ):
        return items
    if agent is None or not hasattr(agent, "call_llm"):
        logger.warning("variable language rewrite skipped: no agent")
        return items

    payload = [
        {
            "id": str(item.get("id") or item.get("title") or "").strip(),
            "description": str(item.get("description") or "").strip(),
            "values": [
                str(value).strip()
                for value in (item.get("values") or [])
                if str(value).strip()
            ],
        }
        for item in items
        if str(item.get("id") or item.get("title") or "").strip()
    ]
    prompt = (
        "Translate variable description and values into the target language.\n"
        f"Target language: {primary_language}\n"
        "Rules:\n"
        "- Return JSON only: {\"variables\":[{\"id\":\"\",\"description\":\"\",\"values\":[]}]}\n"
        "- Keep id unchanged. Do not add or drop variables.\n"
        "- Translate description into the target language.\n"
        "- Translate each values[] label into the target language.\n"
        "- Keep true/false/yes/no and numeric tokens unchanged.\n"
        "- Do not invent new enum values.\n\n"
        f"JSON:\n{json.dumps(payload, ensure_ascii=False, indent=2)[:16000]}"
    )
    try:
        response = await agent.call_llm(
            prompt,
            context={
                "task": "variable_language_rewrite",
                "primary_language": primary_language,
            },
        )
        parsed = _extract_json_obj(str(response or ""))
        translated = [
            item
            for item in (parsed.get("variables") or [])
            if isinstance(item, dict)
        ]
        if not translated:
            return items
        merged = apply_translated_variable_texts(items, translated)
        if is_english_language(primary_language) and variable_texts_need_language_rewrite(
            merged, primary_language=primary_language
        ):
            logger.warning("variable language rewrite still contains CJK; keep translated merge")
        logger.info(
            "variable language rewrite: count=%d lang=%s",
            len(items),
            primary_language,
        )
        return merged
    except Exception as exc:
        logger.warning(
            "variable language rewrite failed: %s: %s",
            type(exc).__name__,
            exc,
        )
        return items
