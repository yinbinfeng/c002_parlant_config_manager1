#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
language_utils.py
文件格式: Python 源码

统一处理语言参数解析与提示词约束。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple


_LANG_MAP = {
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "chinese": "zh-CN",
    "中文": "zh-CN",
    "简体中文": "zh-CN",
    "cn": "zh-CN",
    "en": "en-US",
    "en-us": "en-US",
    "english": "en-US",
    "英文": "en-US",
    "ja": "ja-JP",
    "ja-jp": "ja-JP",
    "japanese": "ja-JP",
    "日文": "ja-JP",
    "日语": "ja-JP",
    "ko": "ko-KR",
    "ko-kr": "ko-KR",
    "korean": "ko-KR",
    "韩国文": "ko-KR",
    "韩文": "ko-KR",
    "韩语": "ko-KR",
    "es-mx": "es-MX",
    "spanish-mx": "es-MX",
    "mexican spanish": "es-MX",
    "墨西哥文": "es-MX",
    "墨西哥西班牙语": "es-MX",
}


def normalize_language_token(token: str) -> Optional[str]:
    t = (token or "").strip().lower()
    if not t:
        return None
    return _LANG_MAP.get(t)


def parse_supported_languages(raw: Optional[str]) -> List[str]:
    if not raw or not str(raw).strip():
        return ["zh-CN"]
    parts = [p.strip() for p in str(raw).replace("，", ",").split(",")]
    out: List[str] = []
    for p in parts:
        normalized = normalize_language_token(p)
        if normalized and normalized not in out:
            out.append(normalized)
    return out or ["zh-CN"]


def get_primary_language(langs: List[str]) -> str:
    return langs[0] if langs else "zh-CN"


def build_language_instruction(primary: str, supported: List[str]) -> str:
    primary_norm = str(primary or "zh-CN").strip()
    base = (
        f"Output language policy: JSON keys must stay English; "
        f"natural-language values MUST be in {primary_norm}. "
        f"Supported languages: {', '.join(supported)}."
    )
    if primary_norm.lower().startswith("zh"):
        base += (
            " Use Simplified Chinese (简体中文) for condition/action/description/canned content. "
            "Do NOT output Korean or Japanese unless primary_language is ko-KR or ja-JP."
        )
    return base


def has_hangul(text: str) -> bool:
    return bool(re.search(r"[\uac00-\ud7af]", str(text or "")))


def has_japanese_kana(text: str) -> bool:
    return bool(re.search(r"[\u3040-\u30ff]", str(text or "")))


def _script_char_counts(text: str) -> tuple[int, int, int]:
    blob = str(text or "")
    hangul = sum(1 for ch in blob if "\uac00" <= ch <= "\ud7af")
    kana = sum(1 for ch in blob if "\u3040" <= ch <= "\u30ff")
    han = sum(1 for ch in blob if "\u4e00" <= ch <= "\u9fff")
    return hangul, kana, han


def natural_language_blob_wrong_language(text: str, primary_language: str) -> bool:
    """单段自然语言是否与 primary_language 明显不符。"""
    blob = str(text or "").strip()
    if not blob:
        return False
    primary = str(primary_language or "zh-CN").strip().lower()
    hangul, kana, han = _script_char_counts(blob)
    meaningful = max(len(blob), 1)

    if primary.startswith("zh"):
        if (hangul or kana) and not han:
            return True
        if hangul and hangul > meaningful // 4:
            return True
        if kana and kana > meaningful // 4:
            return True
        return False
    if primary.startswith("ko"):
        return bool(han and not hangul)
    if primary.startswith("ja"):
        return bool(hangul and not kana and not han)
    if is_english_language(primary):
        return bool(han or hangul or kana)
    # Unknown/extended language tags are still valid translation targets. Most
    # such targets use neither CJK ideographs nor kana/hangul, so retained
    # Chinese source text is a clear sign that the final translation was not
    # applied. Known zh/ja/ko targets are handled above.
    return bool(han or hangul or kana)


def items_predominantly_wrong_language(
    items: List[dict],
    primary_language: str,
    *,
    field_keys: tuple[str, ...] = ("condition", "action", "description"),
) -> bool:
    """检测一批配置项的自然语言字段是否整体跑偏。"""
    if not items:
        return False
    foreign = 0
    checked = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        blob = " ".join(str(item.get(key) or "").strip() for key in field_keys).strip()
        if not blob:
            continue
        checked += 1
        if natural_language_blob_wrong_language(blob, primary_language):
            foreign += 1
    return checked > 0 and foreign >= max(1, (checked + 1) // 2)


def filter_items_wrong_language(
    items: List[dict],
    primary_language: str,
    *,
    field_keys: tuple[str, ...] = ("condition", "action", "description"),
) -> tuple[List[dict], List[dict]]:
    """逐条剔除语言明显不符的配置项。"""
    kept: List[dict] = []
    removed: List[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        blob = " ".join(str(item.get(key) or "").strip() for key in field_keys).strip()
        if blob and natural_language_blob_wrong_language(blob, primary_language):
            removed.append(item)
        else:
            kept.append(item)
    return kept, removed


def guidelines_predominantly_wrong_language(
    guidelines: List[dict],
    primary_language: str,
) -> bool:
    """检测 LLM 是否将 guideline 自然语言字段写成了与 primary_language 不符的脚本。"""
    return items_predominantly_wrong_language(
        guidelines,
        primary_language,
        field_keys=("condition", "action", "description"),
    )


def is_english_language(language: str) -> bool:
    return str(language or "").strip().lower().startswith("en")


def uses_pipeline_llm_language_rewrite(primary_language: str) -> bool:
    """Non-Chinese primary languages are normalized in Step7 (step7_config_assembly)."""
    lang = str(primary_language or "").strip().lower()
    return bool(lang) and not lang.startswith("zh")


def contains_cjk_text(value: Any) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(value or ""))


def contains_non_english_script(value: Any) -> bool:
    blob = str(value or "")
    return bool(has_hangul(blob) or has_japanese_kana(blob) or contains_cjk_text(blob))


def english_safe_business_anchor(*candidates: str, fallback: str = "insurance outbound customer engagement") -> str:
    """Pick the first candidate without CJK/Hangul/Kana; otherwise use fallback."""
    for raw in candidates:
        text = str(raw or "").strip()
        if text and not contains_non_english_script(text):
            return text[:120]
    return fallback


_BLANK_CONDITION_RE = re.compile(r"^[\s「」『』“”\"'`.,，。;:：；、\-—()（）【】\[\]]*$")


def condition_text_is_blank(value: Any) -> bool:
    text = str(value or "").strip()
    return (not text) or bool(_BLANK_CONDITION_RE.match(text))


def english_transition_fallback(target_name: str) -> str:
    label = str(target_name or "the next state").strip() or "the next state"
    return f"The routing signal to enter {label} is satisfied."


def restore_emptied_transition_conditions(rewritten: Any, original: Any) -> Any:
    """Put back non-empty source conditions when a language rewrite blanked them."""
    if not isinstance(rewritten, dict) or not isinstance(original, dict):
        return rewritten
    orig_conds: Dict[Tuple[str, str], List[str]] = {}
    for state in _ensure_list(original.get("sop_states")):
        if not isinstance(state, dict):
            continue
        sid = str(state.get("state_id") or "").strip()
        if not sid:
            continue
        for item in _ensure_list(state.get("transitions")):
            if not isinstance(item, dict):
                continue
            tid = str(item.get("target_state_id") or "").strip()
            cond = str(item.get("condition") or "").strip()
            if tid and cond:
                orig_conds.setdefault((sid, tid), []).append(cond)
    out = json.loads(json.dumps(rewritten, ensure_ascii=False))
    used: Dict[Tuple[str, str], int] = {}
    for state in _ensure_list(out.get("sop_states")):
        if not isinstance(state, dict):
            continue
        sid = str(state.get("state_id") or "").strip()
        for item in _ensure_list(state.get("transitions")):
            if not isinstance(item, dict) or not condition_text_is_blank(item.get("condition")):
                continue
            tid = str(item.get("target_state_id") or "").strip()
            key = (sid, tid)
            index = used.get(key, 0)
            used[key] = index + 1
            candidates = orig_conds.get(key) or []
            if index < len(candidates):
                item["condition"] = candidates[index]
    return out


def sanitize_natural_language_for_primary(text: str, primary_language: str) -> str:
    """Normalize harmless whitespace without destroying untranslated source text.

    A previous fallback deleted every CJK character from en-US payloads.  Mixed
    strings such as ``告知客户 early repayment。`` consequently became keyword or
    punctuation fragments.  Translation failure must remain visible to the
    language gate so that the package is rejected or retried with its source
    meaning intact.
    """
    if not is_english_language(primary_language):
        return str(text or "")
    blob = str(text or "")
    if not blob:
        return blob
    return re.sub(r"\s+", " ", blob).strip()


_ENGLISH_FULLWIDTH_PUNCTUATION_RE = re.compile(r"[，。；：、「」『』【】]")
_ENGLISH_ACTION_VERBS = frozenset(
    {
        "acknowledge",
        "advise",
        "apologize",
        "ask",
        "assist",
        "calculate",
        "capture",
        "check",
        "clarify",
        "close",
        "collect",
        "confirm",
        "deliver",
        "determine",
        "direct",
        "display",
        "document",
        "escalate",
        "execute",
        "explain",
        "greet",
        "give",
        "guide",
        "identify",
        "inform",
        "initiate",
        "notify",
        "offer",
        "present",
        "prompt",
        "provide",
        "reassure",
        "resolve",
        "retrieve",
        "review",
        "route",
        "schedule",
        "query",
        "record",
        "respond",
        "send",
        "state",
        "summarize",
        "tell",
        "transfer",
        "use",
        "update",
        "validate",
        "verify",
    }
)
_ENGLISH_OBSERVABLE_VERBS = frozenset(
    {
        "are",
        "asks",
        "accepts",
        "agrees",
        "clicks",
        "chooses",
        "completes",
        "confirms",
        "continues",
        "declines",
        "does",
        "expresses",
        "fails",
        "has",
        "indicates",
        "insists",
        "is",
        "meets",
        "mentions",
        "provides",
        "requests",
        "returns",
        "says",
        "selects",
        "states",
        "succeeds",
    }
)


def english_text_has_fullwidth_punctuation(value: Any) -> bool:
    return bool(_ENGLISH_FULLWIDTH_PUNCTUATION_RE.search(str(value or "")))


def _english_words_contain_verb(words: List[str], verbs: frozenset[str]) -> bool:
    """Match common English inflections without requiring a full NLP stemmer."""
    for word in words:
        candidates = {word}
        if word.endswith("ies") and len(word) > 3:
            candidates.add(f"{word[:-3]}y")
        if word.endswith("s") and len(word) > 2:
            candidates.add(word[:-1])
        if word.endswith("ed") and len(word) > 3:
            stem = word[:-2]
            candidates.update((stem, f"{stem}e"))
        if word.endswith("ing") and len(word) > 4:
            stem = word[:-3]
            candidates.update((stem, f"{stem}e"))
        if candidates & verbs:
            return True
    return False


def english_instruction_is_actionable(value: Any) -> bool:
    """Conservative structural check for an executable en-US instruction."""
    text = str(value or "").strip()
    if (
        len(text) < 20
        or contains_non_english_script(text)
        or english_text_has_fullwidth_punctuation(text)
    ):
        return False
    words = re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?", text.lower())
    if len(words) < 4:
        return False
    return _english_words_contain_verb(words, _ENGLISH_ACTION_VERBS)


def english_condition_is_observable(value: Any) -> bool:
    """Reject translated keyword bags while allowing concise observable facts."""
    text = str(value or "").strip()
    if (
        len(text) < 10
        or condition_text_is_blank(text)
        or contains_non_english_script(text)
        or english_text_has_fullwidth_punctuation(text)
    ):
        return False
    words = re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?", text.lower())
    if len(words) < 3:
        return False
    return _english_words_contain_verb(words, _ENGLISH_OBSERVABLE_VERBS)


_ZH_MAIN_SOP_BOILERPLATE_TO_EN = {
    "当满足该流转对应的业务触发信号时进入下一节点。": (
        "When the business trigger for this transition is satisfied, proceed to the next state."
    ),
    "已满足当前节点完成条件，并可进入下一主节点": (
        "Completion criteria for this state are met; proceed to the next main state."
    ),
    "当前节点目标已完成，可进入下一主流程节点。": (
        "This state's goal is complete; proceed to the next main workflow state."
    ),
}


def sanitize_main_sop_payload_for_primary(payload: dict, primary_language: str) -> dict:
    """Normalize known phrases while preserving untranslated source for the gate."""
    if not is_english_language(primary_language) or not isinstance(payload, dict):
        return payload
    from .main_sop_quality_gate import NODE003_ESCALATION_CONDITION, NODE003_ESCALATION_CONDITION_EN

    out = dict(payload)
    for key in ("sop_title", "sop_description"):
        if key in out:
            out[key] = sanitize_natural_language_for_primary(str(out.get(key) or ""), primary_language)
    states_out: List[dict] = []
    for st in _ensure_list(out.get("sop_states")):
        if not isinstance(st, dict):
            continue
        row = dict(st)
        state_name = str(row.get("state_name") or row.get("state_id") or "").strip()
        for field in ("instruction", "description", "exit_condition"):
            if field not in row:
                continue
            raw = str(row.get(field) or "")
            if field in {"instruction", "exit_condition"}:
                cleaned = sanitize_natural_language_for_primary(raw, primary_language)
                # Preserve untranslated source text.  The final language gate
                # can then retry or reject it without losing business meaning.
                row[field] = cleaned
                continue
            cleaned = sanitize_natural_language_for_primary(raw, primary_language)
            row[field] = cleaned
        transitions: List[dict] = []
        for tr in _ensure_list(row.get("transitions")):
            if not isinstance(tr, dict):
                continue
            tr_row = dict(tr)
            cond = str(tr_row.get("condition") or "").strip()
            tgt_id = str(tr_row.get("target_state_id") or "").strip()
            tgt_name = next(
                (
                    str(item.get("state_name") or item.get("state_id") or "").strip()
                    for item in _ensure_list(out.get("sop_states"))
                    if isinstance(item, dict) and str(item.get("state_id") or "").strip() == tgt_id
                ),
                tgt_id or "the next state",
            )
            if condition_text_is_blank(cond):
                tr_row["condition"] = english_transition_fallback(tgt_name)
            elif cond == NODE003_ESCALATION_CONDITION:
                tr_row["condition"] = NODE003_ESCALATION_CONDITION_EN
            elif cond in _ZH_MAIN_SOP_BOILERPLATE_TO_EN:
                tr_row["condition"] = _ZH_MAIN_SOP_BOILERPLATE_TO_EN[cond]
            else:
                cleaned = sanitize_natural_language_for_primary(cond, primary_language)
                if condition_text_is_blank(cleaned):
                    cleaned = english_transition_fallback(tgt_name)
                tr_row["condition"] = cleaned
            transitions.append(tr_row)
        row["transitions"] = transitions
        states_out.append(row)
    out["sop_states"] = states_out
    return out


def sanitize_glossary_payload_for_primary(payload: dict, primary_language: str) -> dict:
    if not is_english_language(primary_language) or not isinstance(payload, dict):
        return payload
    out = dict(payload)
    remark = sanitize_natural_language_for_primary(str(out.get("remark") or ""), primary_language)
    if remark:
        out["remark"] = remark
    terms_out: List[dict] = []
    for term in _ensure_list(out.get("terms")):
        if not isinstance(term, dict):
            continue
        row = dict(term)
        for key in ("name", "description", "remark"):
            if key in row:
                row[key] = sanitize_natural_language_for_primary(str(row.get(key) or ""), primary_language)
        syns = []
        for syn in _ensure_list(row.get("synonyms")):
            cleaned = sanitize_natural_language_for_primary(str(syn or ""), primary_language)
            if cleaned:
                syns.append(cleaned)
        row["synonyms"] = syns
        name = str(row.get("name") or "").strip()
        desc = str(row.get("description") or "").strip()
        if name and desc:
            terms_out.append(row)
    out["terms"] = terms_out
    return out


def _ensure_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def build_final_sop_language_instruction(primary: str, supported: List[str]) -> str:
    return (
        build_language_instruction(primary, supported)
        + " This applies to final_sop generated configuration values including SOP states, "
        "journey descriptions, guideline conditions/actions, observations, canned responses, "
        "glossary terms, tool descriptions, and runtime variables. "
        "Do not copy source-language text into final generated configuration values."
    )


_KNOWN_ENGLISH_REPLACEMENTS = {
    "建立信任": "Build Trust",
    "识别意向": "Identify Intent",
    "推进转化": "Advance Conversion",
    "无论结果如何，均礼貌结束通话，确保无投诉风险": "Close the Call Politely",
    "合规身份告知": "compliant identity disclosure",
    "无": "None",
}


_GENERATED_PLACEHOLDER_PHRASES = (
    "The customer shows an observable signal relevant to this journey state.",
    "Generated English configuration value.",
    "Generated English description for this business configuration.",
    "This element supports the target-language final SOP configuration.",
    "Use the corresponding compliant response for this journey state.",
)


def is_generated_placeholder_text(value: Any) -> bool:
    if isinstance(value, list):
        return bool(value) and all(is_generated_placeholder_text(item) for item in value)
    text = str(value or "").strip()
    if not text:
        return False
    return any(phrase in text for phrase in _GENERATED_PLACEHOLDER_PHRASES)


def normalize_text_for_language(value: str, *, primary_language: str, key: str = "") -> str:
    text = str(value or "")
    if not is_english_language(primary_language) or not contains_cjk_text(text):
        return text
    normalized = text
    for src, dst in _KNOWN_ENGLISH_REPLACEMENTS.items():
        normalized = normalized.replace(src, dst)
    if contains_cjk_text(normalized):
        return text
    return normalized


def normalize_payload_language(payload: Any, *, primary_language: str, key: str = "") -> Any:
    if isinstance(payload, dict):
        out = {}
        for k, v in payload.items():
            key_text = str(k)
            if key_text.endswith("_id") or key_text in {"id", "agent_id", "source_sop_id", "source_node_id"}:
                out[k] = v
            else:
                out[k] = normalize_payload_language(v, primary_language=primary_language, key=key_text)
        return out
    if isinstance(payload, list):
        return [normalize_payload_language(v, primary_language=primary_language, key=key) for v in payload]
    if isinstance(payload, str):
        return normalize_text_for_language(payload, primary_language=primary_language, key=key)
    return payload

