#!/usr/bin/env python3
"""
guideline_quality.py
文件格式: Python 源码

Guideline 文本质量检查工具：
- 识别 condition 是否“模糊不可判定”
- 支持全局与分支生成后的统一过滤
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple
import re


DEFAULT_VAGUE_CONDITION_PATTERNS = [
    r"^必要时",
    r"^适当时",
    r"^视情况",
    r"^根据情况",
    r"^酌情",
    r"^尽量",
    r"^可考虑",
    r"^一般来说",
    r"^通常",
    r"^有需要时",
    r"^if needed\b",
    r"^if appropriate\b",
    r"^when appropriate\b",
    r"^as needed\b",
    r"^in general\b",
]

DEFAULT_TRIGGER_KEYWORDS = [
    "当",
    "若",
    "如果",
    "进入",
    "检测到",
    "用户",
    "系统",
    "状态",
    "完成",
    "失败",
    "超时",
    "拒绝",
    "同意",
    "if ",
    "when ",
    "upon ",
    "user ",
    "system ",
    "state ",
    "timeout",
    "failed",
    "success",
]


def normalize_text(text: str) -> str:
    t = (text or "").strip().lower()
    t = re.sub(r"\s+", " ", t)
    return t


def _resolve_policy(policy: Dict[str, Any] | None) -> Tuple[List[str], List[str], int]:
    p = policy or {}
    patterns = p.get("vague_condition_patterns") or DEFAULT_VAGUE_CONDITION_PATTERNS
    trigger_keywords = p.get("trigger_keywords") or DEFAULT_TRIGGER_KEYWORDS
    min_length = int(p.get("min_condition_length", 6) or 6)
    return list(patterns), list(trigger_keywords), min_length


def is_vague_condition(condition: str, policy: Dict[str, Any] | None = None) -> bool:
    """判断 condition 是否模糊、不可执行。"""
    cond = normalize_text(condition)
    patterns, trigger_keywords, min_length = _resolve_policy(policy)
    if not cond:
        return True
    if len(cond) < min_length:
        return True
    if all(k not in cond for k in trigger_keywords):
        return True
    for pattern in patterns:
        if re.search(pattern, cond):
            return True
    return False


def filter_vague_guidelines(
    guidelines: List[dict],
    policy: Dict[str, Any] | None = None,
) -> Tuple[List[dict], List[Dict[str, Any]]]:
    """过滤模糊 condition 的 guideline，返回保留项与剔除明细。"""
    kept: List[dict] = []
    removed: List[Dict[str, Any]] = []
    for idx, item in enumerate(guidelines or []):
        if not isinstance(item, dict):
            continue
        condition = str(item.get("condition", ""))
        if is_vague_condition(condition, policy=policy):
            removed.append(
                {
                    "index": idx,
                    "guideline_id": str(item.get("guideline_id") or item.get("id") or ""),
                    "condition": condition,
                    "reason": "vague_condition",
                }
            )
            continue
        kept.append(item)
    return kept, removed
