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


ALLOWED_COMPOSITION_MODES = frozenset({"FLUID", "STRICT", "COMPOSITED"})

# LLM 常把「严格覆盖」误写成 OVERRIDE；统一映射到 Parlant 合法枚举。
_COMPOSITION_MODE_ALIASES: Dict[str, str] = {
    "OVERRIDE": "STRICT",
    "OVERRIDE_MODE": "STRICT",
    "ATOMIC": "STRICT",
    "COMPOSITE": "COMPOSITED",
    "COMPOSITES": "COMPOSITED",
}


def normalize_composition_mode(value: Any, *, default: str = "FLUID") -> str:
    """将 composition_mode 规范为 FLUID / STRICT / COMPOSITED 之一。"""
    raw = str(value or "").strip()
    if not raw:
        return default if default in ALLOWED_COMPOSITION_MODES else "FLUID"
    token = re.sub(r"[\s\-]+", "_", raw.upper())
    if token in ALLOWED_COMPOSITION_MODES:
        return token
    if token in _COMPOSITION_MODE_ALIASES:
        return _COMPOSITION_MODE_ALIASES[token]
    return default if default in ALLOWED_COMPOSITION_MODES else "FLUID"


_PRIORITY_LABEL_TO_INT: Dict[str, int] = {
    "critical": 1,
    "urgent": 1,
    "high": 1,
    "medium": 5,
    "normal": 5,
    "low": 9,
}


def normalize_guideline_priority(value: Any, *, default: int = 5) -> int:
    """将 priority 规范为 1–10 整数（越小越高）。支持数字或 high/medium/low 标签。"""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        n = int(value)
        if n <= 0:
            return default
        return max(1, min(10, n))
    raw = str(value).strip().lower()
    if not raw:
        return default
    if raw.isdigit():
        n = int(raw)
        return max(1, min(10, n)) if n > 0 else default
    if raw in _PRIORITY_LABEL_TO_INT:
        return _PRIORITY_LABEL_TO_INT[raw]
    try:
        n = int(float(raw))
        return max(1, min(10, n)) if n > 0 else default
    except ValueError:
        return default


def normalize_guidelines_priorities(
    guidelines: List[dict],
    *,
    default: int = 5,
) -> Tuple[List[dict], List[Dict[str, Any]]]:
    """就地规范化 guideline 列表中的 priority，返回修正审计项。"""
    audits: List[Dict[str, Any]] = []
    for item in guidelines or []:
        if not isinstance(item, dict):
            continue
        before = item.get("priority")
        after = normalize_guideline_priority(before, default=default)
        if before is not None and before != "" and before != after:
            audits.append(
                {
                    "guideline_id": str(item.get("guideline_id") or item.get("id") or ""),
                    "from": before,
                    "to": after,
                }
            )
        item["priority"] = after
    return guidelines, audits


def normalize_guidelines_composition_modes(
    guidelines: List[dict],
    *,
    default: str = "FLUID",
) -> Tuple[List[dict], List[Dict[str, Any]]]:
    """就地规范化 guideline 列表中的 composition_mode，返回修正审计项。"""
    audits: List[Dict[str, Any]] = []
    for item in guidelines or []:
        if not isinstance(item, dict):
            continue
        before = str(item.get("composition_mode") or "").strip()
        after = normalize_composition_mode(before, default=default)
        if before and before.upper() != after:
            audits.append(
                {
                    "guideline_id": str(item.get("guideline_id") or item.get("id") or ""),
                    "from": before,
                    "to": after,
                }
            )
        item["composition_mode"] = after
    return guidelines, audits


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
    "客户",
    "商家",
    "商户",
    "来电人",
    "接听者",
    "候选人",
    "居民",
    "会话",
    "请求",
    "表达",
    "明确",
    "未能",
    "连续",
    "超过",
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
    "customer",
    "caller",
    "outbound",
    "call ",
    "recording",
    "consent",
    "transfer",
    "refuse",
    "decline",
    "explicitly",
    # ko-KR 可观测触发语义
    "고객",
    "사용자",
    "통화",
    "거절",
    "동의",
    "요청",
    "확인",
    "경우",
    "상담",
    "연결",
    "녹음",
    "고객이",
    "system ",
    "state ",
    "timeout",
    "failed",
    "success",
    # ja-JP / 日语可观测触发语义
    "場合",
    "とき",
    "もし",
    "したら",
    "検出",
    "確認",
    "お客様",
    "顧客",
    "ユーザー",
    "通話",
    "架電",
    "拒否",
    "同意",
    "完了",
    "失敗",
    "システム",
    "状態",
    "申し出",
    "表明",
    "明示",
]

_OBSERVABLE_ENGLISH_CONDITION_RE = re.compile(
    r"\b(?:attempt|verification|lookup|check|result|response|request|information|"
    r"field|value|case)\b.{0,100}\b(?:fails?|failed|passes?|passed|returns?|"
    r"shows?|indicates?|is|are|remains?|cannot|unable|mismatch|match|missing|"
    r"incomplete|unavailable|error|triggered)\b",
    re.IGNORECASE,
)
_INTERNAL_INSTRUCTION_CONDITION_RE = re.compile(
    r"(?:对应话术场景|需要播报SOP原文片段|使用绑定(?:的)?\s*canned_response|"
    r"保留SOP原始话术|不自由改写)",
    re.IGNORECASE,
)


def normalize_text(text: str) -> str:
    t = (text or "").strip().lower()
    t = re.sub(r"\s+", " ", t)
    return t


def _resolve_policy(policy: Dict[str, Any] | None) -> Tuple[List[str], List[str], int]:
    p = policy if isinstance(policy, dict) else {}
    patterns = p.get("vague_condition_patterns") or DEFAULT_VAGUE_CONDITION_PATTERNS
    configured_trigger_keywords = p.get("trigger_keywords") or []
    if configured_trigger_keywords:
        trigger_keywords = list(dict.fromkeys([*DEFAULT_TRIGGER_KEYWORDS, *list(configured_trigger_keywords)]))
    else:
        trigger_keywords = DEFAULT_TRIGGER_KEYWORDS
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
    if _INTERNAL_INSTRUCTION_CONDITION_RE.search(cond):
        return True
    if all(k not in cond for k in trigger_keywords) and not _OBSERVABLE_ENGLISH_CONDITION_RE.search(cond):
        return True
    for pattern in patterns:
        if re.search(pattern, cond):
            return True
    return False


def _try_repair_vague_condition(condition: str) -> str:
    """对缺触发词的 Agent/坐席 句式补「当」前缀，避免 Step9 误判为模糊 condition。"""
    cond = str(condition or "").strip()
    if not cond:
        return cond
    norm = normalize_text(cond)
    if norm.startswith("agent") or norm.startswith("坐席"):
        return f"当{cond}"
    return cond


def repair_vague_guideline_conditions(
    guidelines: List[dict],
    policy: Dict[str, Any] | None = None,
) -> Tuple[List[dict], List[Dict[str, Any]]]:
    """落盘前修复可自动纠正的模糊 condition（LLM 后处理可能改写触发词）。"""
    repaired: List[dict] = []
    notes: List[Dict[str, Any]] = []
    for item in guidelines or []:
        if not isinstance(item, dict):
            continue
        out = dict(item)
        condition = str(out.get("condition", "") or "").strip()
        if is_vague_condition(condition, policy=policy):
            fixed = _try_repair_vague_condition(condition)
            if fixed != condition and not is_vague_condition(fixed, policy=policy):
                out["condition"] = fixed
                notes.append(
                    {
                        "guideline_id": str(out.get("guideline_id") or out.get("id") or ""),
                        "before": condition,
                        "after": fixed,
                    }
                )
        repaired.append(out)
    return repaired, notes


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
