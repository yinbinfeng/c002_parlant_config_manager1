"""统一 LLM 模型名解析：以环境变量 QWEN_MODEL_NAME 为单一来源（方案 A）。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional, Tuple

DEFAULT_LLM_MODEL = "Qwen/Qwen3.5-27B"
QWEN_MODEL_ENV_KEY = "QWEN_MODEL_NAME"

_dotenv_loaded = False


def project_root() -> Path:
    """仓库根目录（src/mining_agents/utils -> 上三级）。"""
    return Path(__file__).resolve().parents[3]


def warn_if_llm_gateway_misconfigured() -> None:
    """检测常见 Bedrock 网关配置错误（bedrock-runtime 非 OpenAI 兼容）。"""
    ensure_dotenv_loaded()
    base = (os.getenv("OPENAI_BASE_URL") or "").strip().lower()
    model = (os.getenv(QWEN_MODEL_ENV_KEY) or "").strip()
    if "bedrock-runtime" in base and "mantle" not in base:
        try:
            from .logger import logger

            logger.warning(
                "OPENAI_BASE_URL=%s 可能不兼容 OpenAI 兼容 API；"
                "建议使用 Bedrock Mantle: https://bedrock-mantle.us-east-2.api.aws/openai/v1",
                os.getenv("OPENAI_BASE_URL", ""),
            )
        except Exception:
            pass
    try:
        from .llm_api_compat import uses_responses_api
        from .logger import logger

        if uses_responses_api(model) and "openai/v1" not in base and "mantle" in base:
            logger.warning(
                "模型 %s 需 Responses API；OPENAI_BASE_URL 建议为 "
                "https://bedrock-mantle.<region>.api.aws/openai/v1（当前=%s）",
                model,
                os.getenv("OPENAI_BASE_URL", ""),
            )
    except Exception:
        pass


def ensure_dotenv_loaded(env_path: Optional[Path] = None) -> None:
    """加载项目根 .env（幂等），供 API / CLI / Step 链路共享。"""
    global _dotenv_loaded
    if _dotenv_loaded:
        return
    try:
        from dotenv import load_dotenv

        path = env_path or (project_root() / ".env")
        if path.exists():
            load_dotenv(path)
    except Exception:
        pass
    _dotenv_loaded = True


def resolve_llm_model_name(
    config_value: Any = None,
    *,
    default: str = DEFAULT_LLM_MODEL,
) -> Tuple[str, str]:
    """解析运行时 LLM 模型 ID。

    优先级：环境变量 ``QWEN_MODEL_NAME`` > yaml 中的真实模型字面量 >
    占位符 ``QWEN_MODEL_NAME`` / 空值 > ``default``。

    Returns:
        (model_name, source) 其中 source 为 env | yaml | default
    """
    ensure_dotenv_loaded()
    env_name = (os.getenv(QWEN_MODEL_ENV_KEY) or "").strip()
    if env_name:
        return env_name, "env"

    raw = str(config_value or "").strip()
    if not raw or raw == QWEN_MODEL_ENV_KEY or raw in (
        f"${{{QWEN_MODEL_ENV_KEY}}}",
        f"${QWEN_MODEL_ENV_KEY}",
    ):
        return default, "default"
    return raw, "yaml"
