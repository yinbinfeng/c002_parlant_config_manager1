from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from src.mining_agents.agents import base_agent as base_agent_module
from src.mining_agents.agents.base_agent import BaseAgent
from src.mining_agents.utils.llm_api_compat import OpenAIResponsesChatModel


def _model_for_agent(monkeypatch: pytest.MonkeyPatch, effort: str | None):
    agent = BaseAgent.__new__(BaseAgent)
    agent.name = "test_agent"
    agent.model_config = {
        "type": "OpenAIChatModel",
        "config": {
            "api_key": "test-key",
            "base_url": "https://example.test/openai/v1",
        },
    }
    agent.orchestrator = SimpleNamespace(
        config={"api3_reasoning_effort": effort} if effort else {}
    )
    agent.logger = SimpleNamespace(info=lambda *_args, **_kwargs: None)
    agent._debug_log = lambda **_kwargs: None
    monkeypatch.setattr(agent, "_resolve_model_name", lambda: "openai.gpt-5.5")
    return agent._create_model()


@pytest.mark.parametrize("effort", ["high", None])
def test_api3_reasoning_effort_reaches_responses_request(
    monkeypatch: pytest.MonkeyPatch, effort: str | None
) -> None:
    model = _model_for_agent(monkeypatch, effort)
    assert isinstance(model, OpenAIResponsesChatModel)
    requests: list[dict] = []

    async def create(**kwargs):
        requests.append(kwargs)
        return SimpleNamespace(output_text="ok", output=[], usage=None)

    model.client = SimpleNamespace(responses=SimpleNamespace(create=create))
    asyncio.run(model([{"role": "user", "content": "test"}]))

    assert requests[0].get("reasoning") == (
        {"effort": "high"} if effort else None
    )


def test_invalid_reasoning_effort_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="Invalid Responses reasoning_effort"):
        _model_for_agent(monkeypatch, "extreme")


def test_qwen_keeps_its_existing_thinking_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = BaseAgent.__new__(BaseAgent)
    agent.name = "test_agent"
    agent.model_config = {
        "type": "OpenAIChatModel",
        "enable_thinking": False,
        "config": {
            "api_key": "test-key",
            "base_url": "https://example.test/v1",
        },
    }
    agent.orchestrator = SimpleNamespace(config={"api3_reasoning_effort": "high"})
    agent.logger = SimpleNamespace(info=lambda *_args, **_kwargs: None)
    agent._debug_log = lambda **_kwargs: None
    monkeypatch.setattr(agent, "_resolve_model_name", lambda: "Qwen/Qwen3.5-27B")
    captured: dict = {}

    def create_chat_model(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(base_agent_module, "OpenAIChatModel", create_chat_model)
    agent._create_model()

    assert captured["generate_kwargs"] == {
        "temperature": 0.7,
        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
    }
