"""验证模型配置接受 HTTP/HTTPS，并拒绝其他协议。"""

from __future__ import annotations

import os
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.mining_agents.utils.llm_profile import resolve_active_llm_profile  # noqa: E402


def main() -> None:
    """使用隔离的环境变量检查模型 URL 协议契约。"""
    config = {
        "model_profiles": {
            "profiles": {
                "mantle": {
                    "model_name": "test-model",
                    "base_url_env": "TEST_PROFILE_BASE_URL",
                    "api_key_env": "TEST_PROFILE_API_KEY",
                }
            }
        }
    }
    for base_url in ("http://127.0.0.1:4000/v1", "https://example.com/v1"):
        with patch.dict(os.environ, {
            "MINING_AGENTS_MODEL_PROFILE": "mantle",
            "TEST_PROFILE_BASE_URL": base_url,
            "TEST_PROFILE_API_KEY": "test-key",
        }):
            profile = resolve_active_llm_profile(config)
            assert profile is not None
            assert profile["base_url"] == base_url

    for base_url in ("", "ftp://example.com/v1"):
        with patch.dict(os.environ, {
            "MINING_AGENTS_MODEL_PROFILE": "mantle",
            "TEST_PROFILE_BASE_URL": base_url,
            "TEST_PROFILE_API_KEY": "test-key",
        }):
            try:
                resolve_active_llm_profile(config)
            except ValueError as exc:
                assert "requires an HTTP or HTTPS base URL" in str(exc)
            else:
                raise AssertionError("An invalid base URL must be rejected")

    print("模型 URL 协议校验通过")


if __name__ == "__main__":
    main()
