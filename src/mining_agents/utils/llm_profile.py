"""Resolve the selected LLM provider without copying credentials into YAML."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

from .model_name_resolver import resolve_llm_model_name


def resolve_active_llm_profile(system_config: Mapping[str, Any]) -> dict[str, Any] | None:
    """解析模型配置，允许 HTTP 内网网关与 HTTPS 端点。"""
    profiles_config = system_config.get("model_profiles") or {}
    active = (
        os.getenv("MINING_AGENTS_MODEL_PROFILE")
        or str(profiles_config.get("active_profile") or "")
    ).strip()
    if not active:
        return None
    profiles = profiles_config.get("profiles") or {}
    profile = profiles.get(active)
    if not isinstance(profile, Mapping):
        raise ValueError(f"unknown model profile: {active}")

    configured_model = str(profile.get("model_name") or "").strip()
    model_env = str(profile.get("model_name_env") or "").strip()
    if model_env:
        model_name = (os.getenv(model_env) or "").strip()
        if not model_name and configured_model:
            model_name, _ = resolve_llm_model_name(configured_model)
    else:
        model_name = configured_model
    if not model_name:
        raise ValueError(f"model profile {active} requires {model_env or 'model_name'}")

    base_env = str(profile.get("base_url_env") or "").strip()
    base_url = (os.getenv(base_env) or "").strip() if base_env else ""
    base_url = base_url or str(profile.get("base_url") or "").strip()
    if not base_url.startswith(("http://", "https://")):
        raise ValueError(f"model profile {active} requires an HTTP or HTTPS base URL")

    key_env = str(profile.get("api_key_env") or "").strip()
    api_key = (os.getenv(key_env) or "").strip() if key_env else ""
    if not api_key and profile.get("api_key_json_file"):
        key_path = Path(os.path.expandvars(str(profile["api_key_json_file"]))).expanduser()
        try:
            saved = json.loads(key_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"model profile {active} credential file is unavailable") from exc
        key_field = str(profile.get("api_key_json_field") or "OPENAI_API_KEY")
        api_key = str(saved.get(key_field) or "").strip()
    if not api_key:
        raise RuntimeError(f"model profile {active} has no API key")

    protocol = str(profile.get("wire_api") or "responses").strip().lower()
    if protocol not in {"responses", "auto"}:
        raise ValueError(f"unsupported wire API for model profile {active}: {protocol}")
    if str(profile.get("auth_mode") or "apikey").strip().lower() != "apikey":
        raise ValueError(f"unsupported auth mode for model profile {active}")
    raw_headers = profile.get("http_headers") or {}
    if not isinstance(raw_headers, Mapping):
        raise ValueError(f"invalid HTTP headers for model profile {active}")
    headers = {str(key): str(value) for key, value in raw_headers.items()}
    if any(key.lower() in {"authorization", "api-key", "x-api-key"} for key in headers):
        raise ValueError(f"model profile {active} must not configure credential headers")

    return {
        "name": active,
        "model_name": model_name,
        "base_url": base_url.rstrip("/"),
        "api_key": api_key,
        "wire_api": protocol,
        "headers": headers,
        "store": profile.get("store"),
        "timeout_sec": profile.get("timeout_sec"),
    }
