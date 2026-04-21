#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
language_utils.py
文件格式: Python 源码

统一处理语言参数解析与提示词约束。
"""

from __future__ import annotations

from typing import List, Optional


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
    return (
        f"Output language policy: JSON keys must stay English; "
        f"natural-language values MUST be in {primary}. "
        f"Supported languages: {', '.join(supported)}."
    )

