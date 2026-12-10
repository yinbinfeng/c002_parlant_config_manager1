"""接口3 question-confirm 上下文语义（非 HTTP 请求字段）。"""
from __future__ import annotations

from typing import Any, Dict


API3_QUALITY_PROFILE = "api3_quality"
API3_FAST_PROFILE = "api3_fast"


def is_question_confirm_quality_path(context: Dict[str, Any]) -> bool:
    """question-confirm 续跑入口：默认走 LLM+DeepResearch 深度生成，禁止 template fallback。

    新运行由 step3_service 注入显式 execution_profile；旧落盘任务继续兼容
    main_only_package + skip_clarification 组合。
    """
    profile = str(context.get("execution_profile") or "").strip().lower()
    if profile:
        return profile == API3_QUALITY_PROFILE
    if context.get("question_confirm_fast_path"):
        return False
    return bool(context.get("main_only_package") and context.get("skip_clarification"))
