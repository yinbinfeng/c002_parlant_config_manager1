"""LLM gateway compatibility: Chat Completions vs Responses API.

Bedrock Mantle ``openai.gpt-5*`` only supports Responses API
(``/openai/v1/responses``), while Qwen/GLM/Kimi-style models on Mantle use
Chat Completions (``/v1/chat/completions``). This module routes by model id.
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Any, AsyncGenerator, Dict, List, Literal, Optional, Sequence, Type

from pydantic import BaseModel

# AgentScope response types (same as OpenAIChatModel returns)
from agentscope.model import ChatResponse
from agentscope.model._model_base import ChatModelBase
from agentscope.model._model_usage import ChatUsage
from agentscope.message import TextBlock, ToolUseBlock

_RESPONSES_MODEL_RE = re.compile(
    r"(?i)^openai\.gpt-5(\b|[.-])|^gpt-5(\b|[.-])"
)

_CHAT_TEMPERATURE_UNSUPPORTED_RE = re.compile(
    r"(?i)(?:^|[./])gpt-6(?:\.\d+)?-sol(?:$|[./-])"
)


def should_omit_chat_temperature(model_name: str) -> bool:
    """推理中的 GPT-6 Sol 系列聊天接口不发送 temperature 参数。"""
    return bool(_CHAT_TEMPERATURE_UNSUPPORTED_RE.search(str(model_name or "").strip()))


def uses_responses_api(model_name: str) -> bool:
    """Return True when the model must use OpenAI Responses API."""
    name = str(model_name or "").strip()
    if not name:
        return False
    # Explicit Bedrock OpenAI GPT-5.x family (chat completions unsupported).
    if _RESPONSES_MODEL_RE.search(name):
        return True
    # Env override for future models that only expose /responses.
    forced = (os.getenv("LLM_FORCE_RESPONSES_API") or "").strip().lower()
    if forced in {"1", "true", "yes", "on"}:
        return True
    return False


def uses_qwen_thinking_extra_body(model_name: str) -> bool:
    """Qwen-style thinking flags are invalid / useless for GPT Responses models."""
    if uses_responses_api(model_name):
        return False
    low = str(model_name or "").strip().lower()
    return ("qwen" in low) or low.startswith("qwen/")


def _messages_to_responses_payload(
    messages: Sequence[Dict[str, Any]],
) -> tuple[Optional[str], Any]:
    """Split OpenAI chat messages into Responses ``instructions`` + ``input``."""
    instructions_parts: List[str] = []
    input_items: List[Dict[str, Any]] = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user").strip().lower()
        content = msg.get("content")
        if content is None:
            continue
        if role == "system":
            if isinstance(content, list):
                text = "\n".join(
                    str(block.get("text") or "")
                    for block in content
                    if isinstance(block, dict)
                ).strip()
            else:
                text = str(content).strip()
            if text:
                instructions_parts.append(text)
            continue
        # user / assistant / tool → pass through as input messages
        input_items.append({"role": role if role in {"user", "assistant"} else "user", "content": content})
    instructions = "\n\n".join(instructions_parts).strip() or None
    if not input_items:
        # Responses API requires non-empty input; fall back to instructions as user text.
        return None, instructions or ""
    if len(input_items) == 1 and isinstance(input_items[0].get("content"), str):
        return instructions, str(input_items[0]["content"])
    return instructions, input_items


def _convert_tools_for_responses(tools: Optional[List[dict]]) -> Optional[List[dict]]:
    if not tools:
        return None
    out: List[dict] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        if tool.get("type") == "function" and isinstance(tool.get("function"), dict):
            fn = tool["function"]
            out.append(
                {
                    "type": "function",
                    "name": fn.get("name"),
                    "description": fn.get("description") or "",
                    "parameters": fn.get("parameters") or {"type": "object", "properties": {}},
                }
            )
        elif tool.get("type") == "function" and tool.get("name"):
            out.append(tool)
        else:
            out.append(tool)
    return out or None


def extract_responses_text(response: Any) -> str:
    """Best-effort plain text from a Responses API result."""
    text = getattr(response, "output_text", None)
    if text:
        return str(text).strip()
    chunks: List[str] = []
    for item in getattr(response, "output", None) or []:
        item_type = getattr(item, "type", None) or (item.get("type") if isinstance(item, dict) else None)
        if str(item_type or "") != "message":
            continue
        content = getattr(item, "content", None)
        if content is None and isinstance(item, dict):
            content = item.get("content")
        for block in content or []:
            btype = getattr(block, "type", None) or (block.get("type") if isinstance(block, dict) else None)
            if str(btype or "") in {"output_text", "text"}:
                value = getattr(block, "text", None)
                if value is None and isinstance(block, dict):
                    value = block.get("text")
                if value:
                    chunks.append(str(value))
    return "".join(chunks).strip()


def extract_responses_tool_calls(response: Any) -> List[ToolUseBlock]:
    """Map Responses function_call items to AgentScope ToolUseBlock list."""
    tools: List[ToolUseBlock] = []
    for item in getattr(response, "output", None) or []:
        item_type = getattr(item, "type", None) or (item.get("type") if isinstance(item, dict) else None)
        if str(item_type or "") not in {"function_call", "tool_call"}:
            continue
        name = getattr(item, "name", None)
        call_id = getattr(item, "call_id", None) or getattr(item, "id", None)
        arguments = getattr(item, "arguments", None)
        if isinstance(item, dict):
            name = name or item.get("name")
            call_id = call_id or item.get("call_id") or item.get("id")
            arguments = arguments if arguments is not None else item.get("arguments")
        if isinstance(arguments, str):
            try:
                import json

                parsed = json.loads(arguments) if arguments.strip() else {}
            except Exception:
                parsed = {"raw": arguments}
        elif isinstance(arguments, dict):
            parsed = arguments
        else:
            parsed = {}
        tools.append(
            ToolUseBlock(
                type="tool_use",
                id=str(call_id or name or "tool_call"),
                name=str(name or ""),
                input=parsed,
            )
        )
    return tools


def complete_chat_sync(
    *,
    messages: List[Dict[str, Any]],
    model_name: str,
    api_key: str,
    base_url: str,
    temperature: Optional[float] = None,
    response_format: Optional[Dict[str, Any]] = None,
    timeout: float = 120.0,
    wire_api: str = "auto",
    default_headers: Optional[Dict[str, str]] = None,
    store: Optional[bool] = None,
) -> str:
    """Sync helper for non-AgentScope call sites (e.g. Step2 translation)."""
    import httpx
    from openai import OpenAI

    with httpx.Client(trust_env=False) as http_client:
        with OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            default_headers=default_headers,
            http_client=http_client,
        ) as client:
            if wire_api == "responses" or uses_responses_api(model_name):
                instructions, input_payload = _messages_to_responses_payload(messages)
                kwargs: Dict[str, Any] = {"model": model_name, "input": input_payload}
                if instructions:
                    kwargs["instructions"] = instructions
                if response_format and response_format.get("type") == "json_object":
                    kwargs["text"] = {"format": {"type": "json_object"}}
                if store is not None:
                    kwargs["store"] = store
                response = client.responses.create(**kwargs)
                return extract_responses_text(response)

            kwargs = {"model": model_name, "messages": messages}
            if temperature is not None and not should_omit_chat_temperature(model_name):
                kwargs["temperature"] = temperature
            if response_format is not None:
                kwargs["response_format"] = response_format
            response = client.chat.completions.create(**kwargs)
            return str((response.choices[0].message.content or "")).strip()


class OpenAIResponsesChatModel(ChatModelBase):
    """AgentScope-compatible model that calls ``client.responses.create``."""

    def __init__(
        self,
        model_name: str,
        api_key: str | None = None,
        stream: bool = False,
        client_kwargs: dict | None = None,
        generate_kwargs: dict | None = None,
        **kwargs: Any,
    ) -> None:
        # stream unused: Mantle Responses path is invoked non-streaming for reliability
        super().__init__(model_name=model_name, stream=False)
        from openai import AsyncOpenAI

        client_kwargs = dict(client_kwargs or {})
        if api_key:
            client_kwargs["api_key"] = api_key
        self.client = AsyncOpenAI(**client_kwargs)
        self.generate_kwargs = dict(generate_kwargs or {})

    async def __call__(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        tool_choice: Literal["auto", "none", "required"] | str | None = None,
        structured_model: Type[BaseModel] | None = None,
        **kwargs: Any,
    ) -> ChatResponse | AsyncGenerator[ChatResponse, None]:
        start = datetime.now()
        instructions, input_payload = _messages_to_responses_payload(messages)
        req: Dict[str, Any] = {
            "model": self.model_name,
            "input": input_payload,
        }
        if instructions:
            req["instructions"] = instructions

        # Merge generate_kwargs but drop Chat Completions-only / Qwen-only fields.
        for key, value in {**self.generate_kwargs, **kwargs}.items():
            if key in {"extra_body", "stream", "messages", "model"}:
                continue
            if key == "max_tokens":
                req["max_output_tokens"] = value
                continue
            if key == "temperature":
                # GPT-5.x on Mantle commonly rejects temperature; skip.
                continue
            req[key] = value

        converted_tools = _convert_tools_for_responses(tools)
        if converted_tools:
            req["tools"] = converted_tools
        if tool_choice is not None:
            req["tool_choice"] = tool_choice
        if structured_model is not None:
            req["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": structured_model.__name__,
                    "schema": structured_model.model_json_schema(),
                    "strict": True,
                }
            }

        response = await self.client.responses.create(**req)
        text = extract_responses_text(response)
        content_blocks: List[Any] = []
        if text:
            content_blocks.append(TextBlock(type="text", text=text))
        content_blocks.extend(extract_responses_tool_calls(response))

        usage = None
        raw_usage = getattr(response, "usage", None)
        if raw_usage is not None:
            usage = ChatUsage(
                input_tokens=int(getattr(raw_usage, "input_tokens", 0) or 0),
                output_tokens=int(getattr(raw_usage, "output_tokens", 0) or 0),
                time=(datetime.now() - start).total_seconds(),
                metadata=raw_usage,
            )
        return ChatResponse(content=content_blocks, usage=usage)
