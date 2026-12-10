#!/usr/bin/env python3
"""通过本地 HTTP 连接验证模型客户端的 TCP 保活和代理兼容性。"""

from __future__ import annotations

import asyncio
import importlib.util
import os
from pathlib import Path
import socket
import sys
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.mining_agents.utils.llm_error_diagnostics import DiagnosticAsyncHttpxClient  # noqa: E402


async def main() -> None:
    """检查真实客户端 socket、HTTP/HTTPS 代理路由、NO_PROXY 和自定义 transport。"""
    requests = []
    observed_sockets = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
            requests.append(request.split(b"\r\n", 1)[0])
            status = b"502 Bad Gateway" if request.startswith(b"CONNECT ") else b"200 OK"
            writer.write(b"HTTP/1.1 " + status + b"\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")
            await writer.drain()
        except (asyncio.IncompleteReadError, TimeoutError):
            return
        finally:
            writer.close()
            await writer.wait_closed()

    async def trace(event: str, info: dict) -> None:
        if event not in ("connection.connect_tcp.complete", "socks.connect_tcp.complete"):
            return
        sock = info["return_value"].get_extra_info("socket")
        assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
        idle = "TCP_KEEPIDLE" if hasattr(socket, "TCP_KEEPIDLE") else "TCP_KEEPALIVE"
        for name, value in ((idle, 20), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 3)):
            if hasattr(socket, name):
                assert sock.getsockopt(socket.IPPROTO_TCP, getattr(socket, name)) == value
        observed_sockets.append(sock)

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    proxy_url = f"http://127.0.0.1:{port}"
    proxy_env = {name: value for name, value in os.environ.items() if not name.lower().endswith("_proxy")}
    proxy_env.update(HTTP_PROXY=proxy_url, HTTPS_PROXY=proxy_url, NO_PROXY="127.0.0.1")
    async with server:
        with patch.dict(os.environ, proxy_env, clear=True):
            async with DiagnosticAsyncHttpxClient(timeout=5) as client:
                direct_url = httpx.URL(proxy_url)
                proxy_transport = client._transport_for_url(httpx.URL("http://model.invalid/responses"))
                assert client._transport_for_url(direct_url) is client._transport
                assert proxy_transport is not client._transport
                https_transport = client._transport_for_url(httpx.URL("https://model.invalid/responses"))
                assert https_transport is not client._transport
                assert client.timeout.read == 5
                assert client.follow_redirects
                for url in (proxy_url, "http://model.invalid/responses"):
                    response = await client.get(url, extensions={"trace": trace})
                    assert response.text == "OK"
                    assert response.request.extensions["trace"] is trace

                # 无需外部 TLS 服务即可验证 HTTPS CONNECT 所用 socket 的保活。
                request = client.build_request("GET", "https://model.invalid/responses", extensions={"trace": trace})
                try:
                    await client.send(request)
                except httpx.ProxyError:
                    pass
                else:
                    raise AssertionError("本地代理未实现 CONNECT，应拒绝建立 TLS 隧道")
                assert request.extensions["trace"] is trace

            async with DiagnosticAsyncHttpxClient(trust_env=False) as client:
                assert client._transport_for_url(httpx.URL("http://model.invalid")) is client._transport

            transport = httpx.MockTransport(lambda request: httpx.Response(200, text="mock"))
            async with DiagnosticAsyncHttpxClient(transport=transport) as client:
                response = await client.get("https://model.invalid/responses")
                assert response.text == "mock"
                assert "trace" not in response.request.extensions

    assert requests[:2] == [b"GET / HTTP/1.1", b"GET http://model.invalid/responses HTTP/1.1"]
    assert len(observed_sockets) == 3

    if importlib.util.find_spec("socksio") is not None:
        async def handle_socks(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                assert await asyncio.wait_for(reader.readexactly(3), timeout=5) == b"\x05\x01\x00"
                writer.write(b"\x05\x00")
                await writer.drain()
                assert await reader.readexactly(4) == b"\x05\x01\x00\x03"
                length = (await reader.readexactly(1))[0]
                await reader.readexactly(length + 2)
                writer.write(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
                await writer.drain()
                await handle(reader, writer)
            finally:
                writer.close()
                await writer.wait_closed()

        socks_server = await asyncio.start_server(handle_socks, "127.0.0.1", 0)
        socks_port = socks_server.sockets[0].getsockname()[1]
        socks_env = {name: value for name, value in proxy_env.items() if not name.lower().endswith("_proxy")}
        socks_env["ALL_PROXY"] = f"socks5://127.0.0.1:{socks_port}"
        async with socks_server:
            with patch.dict(os.environ, socks_env, clear=True):
                async with DiagnosticAsyncHttpxClient(timeout=5) as client:
                    response = await client.get("http://model.invalid/responses", extensions={"trace": trace})
                    assert response.text == "OK"
                    assert response.request.extensions["trace"] is trace
        assert len(observed_sockets) == 4
        print("SOCKS 代理 TCP 保活检查通过")
    print("TCP 保活、代理路由及自定义 transport 检查通过")


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), timeout=20))
