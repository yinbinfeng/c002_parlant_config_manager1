"""验证 GPT-6 Sol 聊天请求不传 temperature，其他模型保持原行为。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.mining_agents.agents import base_agent as base_agent_module
from src.mining_agents.agents.base_agent import BaseAgent
from src.mining_agents.utils.llm_api_compat import complete_chat_sync


@pytest.mark.parametrize(
    ("model_name", "expected_temperature"),
    [
        ("global.openai.gpt-6-sol", None),
        ("openai/gpt-6-sol", None),
        ("openai/gpt-6.2-sol", None),
        ("Qwen/Qwen3.5-27B", 0.7),
    ],
)
def test_agent_chat_request_temperature(monkeypatch, model_name, expected_temperature):
    agent = BaseAgent.__new__(BaseAgent)
    agent.name = "test_agent"
    agent.model_config = {
        "type": "OpenAIChatModel",
        "config": {"temperature": 0.7},
    }
    agent.orchestrator = SimpleNamespace(config={
        "model_profile": {
            "name": "mantle",
            "model_name": model_name,
            "base_url": "http://127.0.0.1:4000/v1",
            "api_key": "test-key",
            "wire_api": "auto",
            "headers": {},
        },
    })
    agent.logger = SimpleNamespace(info=lambda *_args, **_kwargs: None)
    agent._debug_log = lambda **_kwargs: None
    monkeypatch.setattr(base_agent_module, "OpenAIChatModel", lambda **kwargs: kwargs)

    model_kwargs = agent._create_model()

    generated = model_kwargs["generate_kwargs"]
    assert ("temperature" in generated) == (expected_temperature is not None)
    if expected_temperature is not None:
        assert generated["temperature"] == expected_temperature


@pytest.mark.parametrize(
    ("model_name", "temperature", "expected_temperature"),
    [
        ("global.openai.gpt-6-sol", 0.0, None),
        ("openai/gpt-6-sol", 0.7, None),
        ("openai/gpt-6.2-sol", 0.7, None),
        ("Qwen/Qwen3.5-27B", 0.7, 0.7),
    ],
)
def test_sync_chat_request_temperature(model_name, temperature, expected_temperature):
    with patch("httpx.Client"), patch("openai.OpenAI") as client_constructor:
        client = client_constructor.return_value.__enter__.return_value
        client.chat.completions.create.return_value.choices = [
            SimpleNamespace(message=SimpleNamespace(content="ok"))
        ]

        response = complete_chat_sync(
            messages=[{"role": "user", "content": "test"}],
            model_name=model_name,
            api_key="test-key",
            base_url="http://127.0.0.1:4000/v1",
            temperature=temperature,
        )

        kwargs = client.chat.completions.create.call_args.kwargs
        assert response == "ok"
        assert ("temperature" in kwargs) == (expected_temperature is not None)
        if expected_temperature is not None:
            assert kwargs["temperature"] == expected_temperature
