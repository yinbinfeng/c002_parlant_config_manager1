"""为 LLM 传输故障生成不包含异常正文的日志摘要。"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import socket
import tempfile
import time
from typing import Any

import contextvars

import httpx
from openai import DefaultAsyncHttpxClient

from .logger import logger


_SECRET_ENV_KEYS = (
    "OPENAI_API_KEY",
    "DASHSCOPE_API_KEY",
    "TAVILY_API_KEY",
    "LANGFUSE_SECRET_KEY",
)
_LOG_CHUNK_CHARS = 8_000
_HTTP_DIAGNOSTIC_CONTEXT: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "llm_http_diagnostic_context", default=None,
)


def set_http_diagnostic_context(context: dict[str, Any]):
    return _HTTP_DIAGNOSTIC_CONTEXT.set(context)


def reset_http_diagnostic_context(token: contextvars.Token) -> None:
    _HTTP_DIAGNOSTIC_CONTEXT.reset(token)


def transport_error_details(error: BaseException, *, max_depth: int = 6) -> str:
    """只提取已知传输异常的描述，不输出可能含请求正文的任意异常。"""
    details = []
    current: BaseException | None = error
    seen: set[int] = set()
    safe_types = (httpx.TimeoutException, httpx.TransportError)
    while current is not None and len(details) < max_depth and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, safe_types):
            message = str(current).strip().replace("\n", " ")
            message = re.sub(r"https?://\S+", "<url>", message)
            for key in _SECRET_ENV_KEYS:
                secret = os.getenv(key, "")
                if len(secret) >= 8:
                    message = message.replace(secret, "<redacted>")
            message = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", r"\1<redacted>", message)
            details.append(f"{type(current).__name__}: {message[:500]}")
        elif isinstance(current, OSError):
            details.append(f"{type(current).__name__}(errno={current.errno})")
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    return " | ".join(details) or "unavailable"


def _tcp_keepalive_options() -> list[tuple[int, int, int]]:
    """启用 TCP 保活，仅设置当前平台支持的探测参数。"""
    idle_option = "TCP_KEEPIDLE" if hasattr(socket, "TCP_KEEPIDLE") else "TCP_KEEPALIVE"
    return [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)] + [
        (socket.IPPROTO_TCP, getattr(socket, name), value)
        for name, value in ((idle_option, 20), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 3))
        if hasattr(socket, name)
    ]


class DiagnosticAsyncHttpxClient(DefaultAsyncHttpxClient):
    """为模型连接启用 TCP 保活，并记录 SDK 每次物理 HTTP 尝试。"""

    async def _send_single_request(self, request: httpx.Request) -> httpx.Response:
        """在 TCP 建立后设置保活，避免 HTTPCore 的代理路径遗漏 socket_options。"""
        original_trace = request.extensions.get("trace")

        async def trace(event: str, info: dict[str, Any]) -> None:
            if event in ("connection.connect_tcp.complete", "socks.connect_tcp.complete"):
                sock = info["return_value"].get_extra_info("socket")
                if sock is not None:
                    for level, option, value in _tcp_keepalive_options():
                        sock.setsockopt(level, option, value)
            if original_trace is not None:
                await original_trace(event, info)

        request.extensions["trace"] = trace
        try:
            return await super()._send_single_request(request)
        finally:
            if original_trace is None:
                request.extensions.pop("trace", None)
            else:
                request.extensions["trace"] = original_trace

    async def send(self, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        diagnostic = _HTTP_DIAGNOSTIC_CONTEXT.get()
        if diagnostic is None:
            return await super().send(request, **kwargs)
        diagnostic["physical_attempt"] = diagnostic.get("physical_attempt", 0) + 1
        physical_attempt = diagnostic["physical_attempt"]
        started = time.monotonic()
        endpoint = f"{request.url.scheme}://{request.url.host}{request.url.path}"
        logger.info(
            "LLM HTTP attempt started task={} agent={} application_attempt={} "
            "physical_attempt={} prompt_hash={} endpoint={} timeout={}",
            diagnostic["task_id"], diagnostic["agent"],
            diagnostic["application_attempt"], physical_attempt, diagnostic["prompt_sha256"],
            endpoint, request.extensions.get("timeout"),
        )
        try:
            response = await super().send(request, **kwargs)
        except Exception as error:
            logger.warning(
                "LLM HTTP attempt failed task={} agent={} application_attempt={} "
                "physical_attempt={} prompt_hash={} elapsed_sec={:.1f} "
                "error_chain={} transport_detail={}",
                diagnostic["task_id"], diagnostic["agent"],
                diagnostic["application_attempt"], physical_attempt, diagnostic["prompt_sha256"],
                time.monotonic() - started, exception_chain_types(error),
                transport_error_details(error),
            )
            raise
        logger.info(
            "LLM HTTP attempt completed task={} agent={} application_attempt={} "
            "physical_attempt={} prompt_hash={} elapsed_sec={:.1f} "
            "status_code={} request_id={}",
            diagnostic["task_id"], diagnostic["agent"],
            diagnostic["application_attempt"], physical_attempt, diagnostic["prompt_sha256"],
            time.monotonic() - started, response.status_code,
            response.headers.get("x-request-id") or response.headers.get("x-amzn-requestid") or "-",
        )
        return response


def exception_chain_types(error: BaseException, *, max_depth: int = 6) -> str:
    """仅记录异常类型和系统错误号，避免请求、响应或凭证进入日志。"""

    parts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and len(parts) < max_depth and id(current) not in seen:
        seen.add(id(current))
        label = type(current).__name__
        if isinstance(current, OSError) and isinstance(current.errno, int):
            label += f"(errno={current.errno})"
        parts.append(label)
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    return " -> ".join(parts)


def capture_llm_prompt(
    messages: list[dict[str, Any]],
    *,
    agent_name: str,
    task_id: str,
    directory: Path | None = None,
) -> dict[str, Any]:
    """保存 LLM 请求消息，便于将日志分段与原始请求对应。"""

    content = json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
    for key in _SECRET_ENV_KEYS:
        secret = os.getenv(key, "")
        if len(secret) >= 8:
            content = content.replace(secret, "<redacted>")
    content = re.sub(
        r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}",
        r"\1<redacted>",
        content,
    )
    root = directory or Path(tempfile.gettempdir()) / "parlant_llm_prompt_diagnostics"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    safe_task_id = re.sub(r"[^A-Za-z0-9_-]", "_", task_id or "unknown")[:64]
    safe_agent_name = re.sub(r"[^A-Za-z0-9_-]", "_", agent_name)[:64]
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", prefix=f"{safe_task_id}_{safe_agent_name}_",
        suffix=".json", dir=root, delete=False,
    ) as output:
        output.write(content)
        path = output.name

    return {
        "path": path,
        "chars": len(content),
        "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "log_chunks": [content[index:index + _LOG_CHUNK_CHARS]
                       for index in range(0, len(content), _LOG_CHUNK_CHARS)],
    }
