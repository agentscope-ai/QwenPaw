# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Java MCP SDK ``jsonRpcError`` discovery handling (issue #7728).

Ported from ``test_mcp_dual_protocol.py`` after the MCP handler moved to
the protocol plugin: only the tests added by the Java-envelope fix are
kept here.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

import httpx
import pytest

import plugins.protocol.mcp.mcp_stateful_client as mod
from plugins.protocol.mcp.mcp_stateful_client import HttpStatefulClient
from plugins.protocol.mcp.mcp_streamable_http import (
    HttpAutoClient,
    _MCP_SESSION_ID_HEADER,
    _JsonRpcError,
    _extract_jsonrpc_error_payload,
    _unwrap_jsonrpc_result,
)


def _rid(req: httpx.Request) -> Any:
    return json.loads(req.content or b"{}").get("id", 1)


def _ok(rid: Any, result: Any) -> httpx.Response:
    return httpx.Response(
        200,
        json={"jsonrpc": "2.0", "id": rid, "result": result},
        headers={"content-type": "application/json"},
    )


def _err(
    rid: Any,
    code: int,
    msg: str,
    data: Any = None,
    *,
    status: int = 200,
) -> httpx.Response:
    err: dict[str, Any] = {"code": code, "message": msg}
    if data is not None:
        err["data"] = data
    return httpx.Response(
        status,
        json={"jsonrpc": "2.0", "id": rid, "error": err},
        headers={"content-type": "application/json"},
    )


def _cli(cls: type, name: str, handler: Callable, **kw: Any) -> Any:
    kw.setdefault("logger", logging.getLogger(__name__))
    return cls(
        name,
        "streamable_http",
        "http://mcp.test/mcp",
        http_transport=httpx.MockTransport(handler),
        **kw,
    )


def _sse(*events: Any, status: int = 200) -> httpx.Response:
    parts = []
    for event in events:
        parts.extend(
            f"data: {line}\n"
            for line in json.dumps(event, indent=2).splitlines()
        )
        parts.append("\n")
    return httpx.Response(
        status,
        content="".join(parts).encode(),
        headers={"content-type": "text/event-stream"},
    )


_GATEWAY_401_BODY = json.dumps(
    {
        "error": {
            "code": 401,
            "message": "MCP Failure",
            "data": json.dumps(
                {
                    "error": {
                        "code": -32601,
                        "message": "Method not found",
                        "data": "Method server/discover not found",
                    },
                },
            ),
        },
    },
)

_GATEWAY_401_CHALLENGE = (
    'Bearer resource_metadata="https://gw.test/.well-known/'
    'oauth-protected-resource", error="invalid_token", '
    'error_description="Access token is missing or invalid"'
)


_JAVA_DISCOVER_MISSING_HANDLER = (
    "Missing handler for request type: server/discover"
)


def _java_jsonrpc_err(
    code: int,
    msg: str,
    *,
    status: int = 500,
) -> httpx.Response:
    """Java/Kotlin MCP SDK non-standard ``jsonRpcError`` envelope."""
    return httpx.Response(
        status,
        json={"jsonRpcError": {"code": code, "message": msg}},
        headers={"content-type": "application/json"},
    )


def _gateway_401(_rid: Any) -> httpx.Response:
    """A gateway that wraps "unknown method" in an OAuth-style 401.

    Mirrors the pkulaw shape: no ``jsonrpc`` envelope, no ``id``, and the
    real ``-32601`` double-encoded inside ``data`` as a string. Fallback
    must not depend on parsing any of it.
    """
    return httpx.Response(
        401,
        text=_GATEWAY_401_BODY,
        headers={
            "content-type": "application/json",
            "WWW-Authenticate": _GATEWAY_401_CHALLENGE,
        },
    )


def _transport_error(exc_type: type[httpx.TransportError]):
    req = httpx.Request("POST", "http://x")

    def make(_rid: Any) -> httpx.Response:
        raise exc_type("x", request=req)

    return make


def _fake_stateful(
    monkeypatch: pytest.MonkeyPatch,
    connected: list[str],
) -> None:
    class Fake(HttpStatefulClient):
        async def connect(self, timeout=30.0):
            del timeout
            connected.append(self.name)
            self.is_connected = True

        async def close(self, ignore_errors=True):
            del ignore_errors
            self.is_connected = False

        async def list_tools(self):
            return ["legacy-tool"]

    monkeypatch.setattr(mod, "HttpStatefulClient", Fake)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {"jsonrpc": "2.0", "error": {"code": -32601, "message": "x"}},
            {"code": -32601, "message": "x"},
        ),
        (
            {
                "jsonRpcError": {
                    "code": -32603,
                    "message": _JAVA_DISCOVER_MISSING_HANDLER,
                },
            },
            {
                "code": -32603,
                "message": _JAVA_DISCOVER_MISSING_HANDLER,
            },
        ),
        (
            {"jsonRpcError": {"code": -32601, "message": "Method not found"}},
            {"code": -32601, "message": "Method not found"},
        ),
        ({"jsonRpcError": {}}, None),
        ({"jsonRpcError": {"message": "x"}}, None),
        ({"error": "not a dict"}, None),
        (None, None),
    ],
)
def test_extract_jsonrpc_error_payload(payload, expected):
    assert _extract_jsonrpc_error_payload(payload) == expected


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (
            {
                "jsonRpcError": {
                    "code": -32603,
                    "message": _JAVA_DISCOVER_MISSING_HANDLER,
                },
            },
            -32603,
        ),
        (
            {"jsonRpcError": {"code": -32601, "message": "missing"}},
            -32601,
        ),
    ],
)
def test_unwrap_jsonrpc_result_java_jsonrpc_error_envelope(data, code):
    req = httpx.Request("POST", "http://mcp.test/mcp")
    with pytest.raises(_JsonRpcError) as caught:
        _unwrap_jsonrpc_result(
            method="server/discover",
            status=500,
            data=data,
            request=req,
            request_id=1,
        )
    assert caught.value.code == code
    assert caught.value.http_status == 500


@pytest.mark.parametrize(
    "data",
    [
        {"jsonRpcError": {}},
        {"jsonRpcError": {"message": "x"}},
    ],
)
def test_unwrap_jsonrpc_result_rejects_codeless_jsonrpc_error(data):
    req = httpx.Request("POST", "http://mcp.test/mcp")
    with pytest.raises(httpx.HTTPStatusError):
        _unwrap_jsonrpc_result(
            method="server/discover",
            status=500,
            data=data,
            request=req,
            request_id=1,
        )


@pytest.mark.parametrize(
    "make",
    [
        lambda r: httpx.Response(400, text=""),
        lambda r: httpx.Response(404, text=""),
        lambda r: httpx.Response(405, text=""),
        lambda r: _ok(r, {"supportedVersions": ["2025-11-25"]}),
        lambda r: _err(r, -32601, "Method not found: server/discover"),
        lambda r: _err(r, -32022, "bad", {"supported": ["2025-11-25"]}),
        # A 401 on the discover probe is not proof credentials are missing;
        # the legacy handshake arbitrates.
        lambda r: httpx.Response(401, text="u"),
        _gateway_401,
        lambda _r: _java_jsonrpc_err(
            -32603,
            _JAVA_DISCOVER_MISSING_HANDLER,
        ),
        lambda _r: _java_jsonrpc_err(
            -32601,
            "Method not found: server/discover",
        ),
    ],
)
async def test_auto_falls_back_once(monkeypatch, make):
    connected: list[str] = []
    _fake_stateful(monkeypatch, connected)
    c = _cli(
        HttpAutoClient,
        "auto",
        lambda r: make(_rid(r)),
        headers={"Mcp-Session-Id": "stale"},
    )
    await c.connect()
    try:
        # The legacy (stateful) implementation is now in charge.
        assert c.is_connected
        assert connected == ["auto"]
        assert not any(
            key.casefold() == _MCP_SESSION_ID_HEADER
            for key in (c._impl.headers or {})
        )
        assert await c.list_tools() == ["legacy-tool"]
    finally:
        await c.close()
    assert c._impl is None


@pytest.mark.parametrize(
    ("make", "exc_type", "match"),
    [
        (_transport_error(httpx.ReadTimeout), httpx.ReadTimeout, None),
        # Only 401 joins 400/404/405 as fallback evidence; other 4xx stay
        # hard failures so a real authorization problem is not masked.
        (
            lambda r: httpx.Response(403, text="forbidden"),
            httpx.HTTPStatusError,
            None,
        ),
        (
            lambda r: _err(r, -32020, "header mismatch", status=400),
            RuntimeError,
            "server/discover",
        ),
        (lambda r: _err(r, -32022, "bad", {}), RuntimeError, "incompatible"),
        (
            lambda r: _err(
                r,
                -32601,
                "Method not found: server/discover",
                status=404,
            ),
            RuntimeError,
            "server/discover",
        ),
        (
            lambda _r: _sse(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32022, "message": "bad"},
                },
                status=400,
            ),
            RuntimeError,
            "incompatible",
        ),
        (
            lambda _r: httpx.Response(500, text="internal server error"),
            httpx.HTTPStatusError,
            None,
        ),
        (
            lambda _r: _java_jsonrpc_err(-32000, "Internal error"),
            RuntimeError,
            "server/discover",
        ),
        (
            lambda _r: _java_jsonrpc_err(-32603, "Internal error"),
            RuntimeError,
            "server/discover",
        ),
        (
            lambda _r: httpx.Response(
                500,
                json={"jsonRpcError": {}},
                headers={"content-type": "application/json"},
            ),
            httpx.HTTPStatusError,
            None,
        ),
    ],
)
async def test_auto_does_not_fallback(monkeypatch, make, exc_type, match):
    connected: list[str] = []
    _fake_stateful(monkeypatch, connected)
    c = _cli(HttpAutoClient, "auto", lambda r: make(_rid(r)))
    with pytest.raises(exc_type, match=match):
        await c.connect()
    assert not connected
    assert c._impl is None
