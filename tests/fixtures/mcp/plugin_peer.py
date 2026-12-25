# -*- coding: utf-8 -*-
"""Local MCP peer and OAuth provider for the two plugin acceptance flows."""

import asyncio
import json
import os
from pathlib import Path
import sys
from urllib.parse import parse_qs

import uvicorn

from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

transport, port, evidence = sys.argv[1:]
mcp = FastMCP("optional-runtime-peer", host="127.0.0.1", port=int(port))
_sessions = {}
_requests = []
_rpc_methods = []
_admission = {"blocked": False, "deny": False}


class _ObserveSessions:
    """Record real handshake/termination responses without changing streams."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        authorization = headers.get(b"authorization")
        if scope["path"] == "/mcp":
            _requests.append((authorization or b"").decode())
            if scope["method"] == "POST":
                while _admission["blocked"]:
                    await asyncio.sleep(0.01)
                if _admission["deny"]:
                    return await JSONResponse({}, status_code=403)(
                        scope,
                        receive,
                        send,
                    )
                if transport == "legacy-streamable-http":
                    request = Request(scope, receive)
                    body = await request.body()
                    message = json.loads(body)
                    _rpc_methods.append(message.get("method"))
                    if message.get("method") == "server/discover":
                        # Issue #8424's observed legacy response. All other
                        # requests still use the real MCP SDK transport.
                        return await JSONResponse(
                            {
                                "jsonrpc": "2.0",
                                "id": message["id"],
                                "error": {
                                    "code": -32601,
                                    "message": "Method not found",
                                    "data": "api not found",
                                },
                            },
                            status_code=404,
                        )(scope, receive, send)
                    receive = request.receive

                    # Forward the consumed body exactly once to the SDK.
                    original_receive = receive
                    consumed = False

                    async def replay_body():
                        nonlocal consumed
                        if not consumed:
                            consumed = True
                            return {
                                "type": "http.request",
                                "body": body,
                                "more_body": False,
                            }
                        return await original_receive()

                    receive = replay_body

        async def observed(message):
            if message["type"] == "http.response.start":
                status = message["status"]
                session_id = dict(message["headers"]).get(b"mcp-session-id")
                if session_id and 200 <= status < 300:
                    _sessions.setdefault(
                        session_id,
                        {
                            "authorization": authorization,
                            "delete": None,
                        },
                    )
                if scope["method"] == "DELETE":
                    row = _sessions.get(headers.get(b"mcp-session-id"))
                    if row is not None:
                        row["delete"] = {
                            "status": status,
                            "auth_matches": authorization
                            == row["authorization"],
                        }
            await send(message)

        await self.app(scope, receive, observed)


@mcp.custom_route("/control", methods=["POST"])
async def control(request):
    _admission.update(await request.json())
    return JSONResponse(_admission)


@mcp.custom_route("/requests", methods=["GET"])
async def requests(_request):
    return JSONResponse(_requests)


@mcp.custom_route("/rpc-methods", methods=["GET"])
async def rpc_methods(_request):
    return JSONResponse(_rpc_methods)


@mcp.custom_route("/sessions", methods=["GET"])
async def sessions(_request):
    return JSONResponse(
        [
            {"id": session_id.decode(), "delete": row["delete"]}
            for session_id, row in _sessions.items()
        ],
    )


@mcp.tool()
def echo(text: str) -> str:
    """Return the supplied string through real JSON-RPC."""
    return text


# Both directions reuse local definitions through the real server and client.
echo_tool = mcp._tool_manager.get_tool("echo")
echo_tool.parameters = {
    "$defs": {"text": {"type": "string"}},
    "type": "object",
    "properties": {"text": {"$ref": "#/$defs/text"}},
    "required": ["text"],
}
echo_tool.fn_metadata.output_schema = {
    "$defs": {"text": {"type": "string"}},
    "type": "object",
    "properties": {"result": {"$ref": "#/$defs/text"}},
    "required": ["result"],
}


@mcp.tool()
def process_info() -> dict:
    """Return controlled process identity for ownership and cwd assertions."""
    return {
        "pid": os.getpid(),
        "cwd": os.getcwd(),
        "has_controlled_env": os.environ.get("MCP_CONTROLLED_ENV")
        == "present",
    }


@mcp.custom_route("/oauth/token", methods=["POST"])
async def token(request):
    body = parse_qs((await request.body()).decode())
    assert body["grant_type"] == ["authorization_code"]
    assert body["code"] == ["controlled-code"]
    assert body["client_id"] == ["controlled-client"]
    assert body.get("code_verifier")
    Path(evidence).write_text(json.dumps({"token_requests": 1, "pkce": True}))
    return JSONResponse(
        {
            "access_token": "controlled-access-token",
            "refresh_token": "controlled-refresh-token",
            "expires_in": 3600,
            "scope": "read",
        },
    )


if __name__ == "__main__":
    if transport in ("streamable-http", "legacy-streamable-http"):
        app = mcp.streamable_http_app()
        app.add_middleware(_ObserveSessions)
        uvicorn.run(app, host="127.0.0.1", port=int(port), log_level="warning")
    else:
        mcp.run(transport=transport)
