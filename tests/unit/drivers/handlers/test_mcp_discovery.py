# -*- coding: utf-8 -*-
"""Exercise discovery through the MCP plugin's transport clients."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from plugins.protocol.mcp.connection import MCPConnection, validate
from plugins.protocol.mcp.mcp_stateful_client import HttpStatefulClient
from plugins.protocol.mcp.mcp_streamable_http import (
    HttpAutoClient,
    _JsonRpcError,
    _OAuthRequiredError,
)

URL = "https://example.test/mcp"


def _connection(name):
    context = SimpleNamespace(
        workspace_id="test",
        source_id=name,
        logger=Mock(),
    )
    return MCPConnection(context, context)


@pytest.mark.parametrize(
    ("status", "warm", "error"),
    [
        (503, True, None),
        (503, False, None),
        (401, True, _OAuthRequiredError),
        (403, True, _JsonRpcError),
        (200, True, _JsonRpcError),
    ],
)
async def test_jsonrpc_discovery_http_status(status, warm, error):
    connection = _connection("demo")
    calls = []

    def respond(request):
        msg = json.loads(request.content)
        data = {"jsonrpc": "2.0", "id": msg["id"]}
        if msg["method"] == "server/discover":
            data["result"] = {"supportedVersions": ["2026-07-28"]}
        else:
            calls.append(msg["method"])
            if len(calls) == (2 if warm else 1):
                data["error"] = {"code": -32000, "message": "unavailable"}
                return httpx.Response(status, json=data)
            tool = {"name": "echo", "inputSchema": {"type": "object"}}
            data["result"] = {"tools": [tool]}
        return httpx.Response(200, json=data)

    client = HttpAutoClient(
        "demo",
        url=URL,
        logger=connection._logger,
        http_transport=httpx.MockTransport(respond),
    )
    connection._client = client
    await client.connect()
    try:
        if warm:
            tools = await connection.discover(Mock())
            cached = (time.monotonic() - 11, tools)
            connection._capability_cache = cached
        if error:
            with pytest.raises(error):
                await connection.discover(Mock())
            assert connection._capability_cache is None
        else:
            result = await connection.discover(Mock())
            assert [tool.name for tool in result] == ["echo"]
            if warm:
                assert connection._capability_cache == cached
        assert calls == ["tools/list", "tools/list"]
    finally:
        await connection.close()


def _reconnecting(name):
    connection = _connection(name)
    client = HttpStatefulClient(
        name,
        "streamable_http",
        URL,
        logger=connection._logger,
    )
    client._lifecycle_task = asyncio.current_task()
    client._wait_ready = AsyncMock()
    connection._client = client
    connection._capability_cache = (time.monotonic() - 11, (name,))
    return connection


@pytest.mark.parametrize("wrapped", [False, True])
async def test_reconnecting_discovery_skips_wait(wrapped):
    connection = _reconnecting("echo")
    reconnecting = connection._client
    if wrapped:
        auto = HttpAutoClient("demo", url=URL, logger=connection._logger)
        auto._impl = reconnecting
        auto.is_connected = True
        connection._client = auto

    cached = connection._capability_cache
    results = await asyncio.gather(
        *(connection.discover(Mock()) for _ in range(3)),
    )
    assert results == [("echo",)] * 3
    reconnecting._wait_ready.assert_not_awaited()
    assert connection._capability_cache == cached

    reconnecting.is_connected = True
    reconnecting.list_tools = AsyncMock(return_value=[])
    assert await connection.discover(Mock()) == ()
    reconnecting.list_tools.assert_awaited_once()


async def test_serial_discovery_does_not_wait_for_reconnecting_sources():
    sources = [_reconnecting(str(i)) for i in range(5)]
    healthy = _connection("healthy")
    healthy._client = SimpleNamespace(list_tools=AsyncMock(return_value=[]))
    results = [await source.discover(Mock()) for source in [*sources, healthy]]
    assert results == [("0",), ("1",), ("2",), ("3",), ("4",), ()]
    for source in sources:
        source._client._wait_ready.assert_not_awaited()
    healthy._client.list_tools.assert_awaited_once()


@pytest.mark.parametrize("state", ["stopped", "circuit_open", "auth", "ended"])
async def test_terminal_state_never_uses_stale_tools(state):
    connection = _reconnecting("echo")
    reconnecting = connection._client
    if state == "stopped":
        reconnecting._stop_event.set()
    elif state == "circuit_open":
        reconnecting._circuit_open = True
    elif state == "auth":
        reconnecting._oauth_required = True
    else:
        reconnecting._lifecycle_task = None
    with pytest.raises(RuntimeError):
        await connection.discover(Mock())
    assert connection._capability_cache is None


@pytest.mark.parametrize("expired", [True, False])
async def test_reconnect_waits_without_usable_cache(expired):
    connection = _reconnecting("echo")
    if expired:
        connection._capability_cache = (time.monotonic() - 61, ("echo",))
    else:
        connection._capability_cache = None
    with pytest.raises(TimeoutError):
        await connection.discover(Mock())
    connection._client._wait_ready.assert_awaited()


@pytest.mark.parametrize(
    ("transport", "mode"),
    [
        ("streamable_http", True),
        ("streamable_http", False),
        ("streamable_http", None),
        ("streamable_http", "invalid"),
        ("streamable_http", []),
        ("sse", "legacy"),
        ("stdio", "legacy"),
    ],
)
def test_reject_invalid_endpoint_protocol_mode(transport, mode):
    source = SimpleNamespace(
        endpoint={
            "transport": transport,
            "url": URL,
            "command": "test",
            "protocol_mode": mode,
        },
    )
    with pytest.raises(ValueError, match="protocol_mode"):
        validate(source)


@pytest.mark.parametrize("code", [-32601, -32020, -32021])
async def test_modern_discover_404_remains_a_hard_failure(code):
    methods = []

    def respond(request):
        msg = json.loads(request.content)
        methods.append(msg["method"])
        return httpx.Response(
            404,
            json={
                "jsonrpc": "2.0",
                "id": msg["id"],
                "error": {
                    "code": code,
                    "message": "Method not found",
                    "data": "api not found",
                },
            },
        )

    client = HttpAutoClient(
        "demo",
        url=URL,
        logger=Mock(),
        http_transport=httpx.MockTransport(respond),
    )
    with pytest.raises(RuntimeError, match=f"code={code}"):
        await client.connect()
    assert methods == ["server/discover"]
    assert not client.is_connected
    await client.close()
