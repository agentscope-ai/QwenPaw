# -*- coding: utf-8 -*-
"""MRTR (2026-07-28) input_required handling in the modern MCP client
(#9440)."""

import importlib
import json
import logging
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from qwenpaw.security.tool_guard.approval import ApprovalDecision

PLUGIN_DIR = Path(__file__).resolve().parents[3] / "plugins/protocol/mcp"
_PKG = "_qwenpaw_mcp_under_test"


def _load_module():
    """Import the SDK plugin module as a throwaway package."""
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(PLUGIN_DIR)]
        sys.modules[_PKG] = pkg
    return importlib.import_module(f"{_PKG}.mcp_streamable_http")


class _ScriptedPeer:
    """A scripted 2026-07-28 JSON-RPC peer, one result per request."""

    def __init__(self, results):
        self.results = list(results)
        self.requests: list[dict] = []

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            self.requests.append(body)
            payload = self.results.pop(0)
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "result": payload,
                },
                request=request,
            )

        return httpx.MockTransport(handler)


class _FakeApprovals:
    """Scripted approval service: returns a fixed decision."""

    def __init__(self, decision):
        self.decision = decision
        self.created: list[dict] = []

    async def create_pending_summary(self, **kwargs):
        self.created.append(kwargs)
        return SimpleNamespace(request_id="approval-1")

    async def wait_for_approval(self, pending, timeout_seconds):
        del pending, timeout_seconds
        return self.decision


def _make_client(module, peer):
    client = module.HttpStatelessClient(
        name="srv",
        url="http://mcp.test",
        logger=logging.getLogger("mcp-mrtr-test"),
        http_transport=peer.transport(),
    )
    return client


def _wire(module, monkeypatch, decision):
    fake = _FakeApprovals(decision)
    monkeypatch.setattr(
        "qwenpaw.app.approvals.get_approval_service",
        lambda: fake,
    )
    return fake


def _enum_request(message: str = "Allow?"):
    """An MRTR inputRequest with a single-choice enum schema."""
    return {
        "id": "ir-1",
        "message": message,
        "requestedSchema": {
            "type": "object",
            "properties": {
                "consent": {
                    "enum": ["Always allow", "Allow for this session", "Deny"],
                },
            },
            "required": ["consent"],
        },
    }


@pytest.mark.asyncio
async def test_mrtr_input_required_is_answered_and_retried(monkeypatch):
    module = _load_module()
    peer = _ScriptedPeer(
        [
            {"supportedVersions": ["2026-07-28"]},
            {
                "tools": [
                    {"name": "ask", "inputSchema": {"type": "object"}},
                ],
            },
            {
                "resultType": "input_required",
                "inputRequests": [_enum_request()],
                "requestState": "state-42",
            },
            {
                "resultType": "complete",
                "structuredContent": {"done": True},
            },
        ],
    )
    client = _make_client(module, peer)
    fake = _wire(module, monkeypatch, ApprovalDecision.APPROVED)
    await client.connect(timeout=5.0)

    request = SimpleNamespace(
        session_id="session-1",
        user_id="u1",
        channel="console",
        workspace_id="agent-1",
    )
    result = await client.call_tool("ask", {"q": 1}, request=request)

    assert result.structuredContent == {"done": True}
    # The retry carried the answered inputResponses plus the state: the
    # conservative session-scoped allow, not the persistent one.
    retried = next(
        body
        for body in peer.requests
        if body["method"] == "tools/call"
        and "inputResponses" in body["params"]
    )
    assert retried["params"]["inputResponses"] == [
        {
            "id": "ir-1",
            "consent": "Allow for this session",
            "approved": True,
        },
    ]
    assert retried["params"]["requestState"] == "state-42"
    # The approval was attributed to the calling session.
    assert fake.created[0]["session_id"] == "session-1"
    # MRTR capability is advertised on every request _meta.
    for body in peer.requests:
        capabilities = body["params"]["_meta"][
            "io.modelcontextprotocol/clientCapabilities"
        ]
        assert capabilities.get("multiRoundToolRequests") is True


@pytest.mark.asyncio
async def test_mrtr_non_enum_request_fails_closed(monkeypatch):
    """Free-text or ambiguous input requests are declined without ever
    creating an approval card (#9440 review)."""
    module = _load_module()
    peer = _ScriptedPeer(
        [
            {"supportedVersions": ["2026-07-28"]},
            {"tools": [{"name": "ask", "inputSchema": {"type": "object"}}]},
            {
                "resultType": "input_required",
                "inputRequests": [
                    {
                        "id": "ir-1",
                        "message": "Type your name:",
                        "requestedSchema": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                            },
                            "required": ["name"],
                        },
                    },
                ],
                "requestState": "state-1",
            },
        ],
    )
    client = _make_client(module, peer)
    fake = _wire(module, monkeypatch, ApprovalDecision.APPROVED)
    await client.connect(timeout=5.0)

    request = SimpleNamespace(
        session_id="s1",
        user_id="u1",
        channel="console",
        workspace_id="w1",
    )
    with pytest.raises(RuntimeError, match="single-choice enum"):
        await client.call_tool("ask", {}, request=request)
    assert fake.created == []
    assert not any(
        body["method"] == "tools/call" and "inputResponses" in body["params"]
        for body in peer.requests
    )


@pytest.mark.asyncio
async def test_mrtr_second_input_required_fails_closed(monkeypatch):
    module = _load_module()
    peer = _ScriptedPeer(
        [
            {"supportedVersions": ["2026-07-28"]},
            {"tools": [{"name": "ask", "inputSchema": {"type": "object"}}]},
            {
                "resultType": "input_required",
                "inputRequests": [_enum_request()],
                "requestState": "state-1",
            },
            {
                "resultType": "input_required",
                "inputRequests": [
                    {
                        "id": "ir-2",
                        "message": "Again?",
                        "requestedSchema": {
                            "type": "object",
                            "properties": {
                                "consent": {
                                    "enum": [
                                        "Always allow",
                                        "Allow for this session",
                                        "Deny",
                                    ],
                                },
                            },
                            "required": ["consent"],
                        },
                    },
                ],
                "requestState": "state-2",
            },
        ],
    )
    client = _make_client(module, peer)
    _wire(module, monkeypatch, ApprovalDecision.APPROVED)
    await client.connect(timeout=5.0)

    request = SimpleNamespace(
        session_id="s1",
        user_id="u1",
        channel="console",
        workspace_id="w1",
    )
    with pytest.raises(RuntimeError, match="refusing to loop"):
        await client.call_tool("ask", {}, request=request)


@pytest.mark.asyncio
async def test_mrtr_denial_fails_closed(monkeypatch):
    module = _load_module()
    peer = _ScriptedPeer(
        [
            {"supportedVersions": ["2026-07-28"]},
            {"tools": [{"name": "ask", "inputSchema": {"type": "object"}}]},
            {
                "resultType": "input_required",
                "inputRequests": [_enum_request()],
                "requestState": "state-1",
            },
        ],
    )
    client = _make_client(module, peer)
    _wire(module, monkeypatch, ApprovalDecision.DENIED)
    await client.connect(timeout=5.0)

    request = SimpleNamespace(
        session_id="s1",
        user_id="u1",
        channel="console",
        workspace_id="w1",
    )
    with pytest.raises(RuntimeError, match="denied"):
        await client.call_tool("ask", {}, request=request)
    # No retry was sent after the denial.
    assert not any(
        body["method"] == "tools/call" and "inputResponses" in body["params"]
        for body in peer.requests
    )


@pytest.mark.asyncio
async def test_mrtr_non_interactive_channel_fails_closed(monkeypatch):
    module = _load_module()
    peer = _ScriptedPeer(
        [
            {"supportedVersions": ["2026-07-28"]},
            {"tools": [{"name": "ask", "inputSchema": {"type": "object"}}]},
            {
                "resultType": "input_required",
                "inputRequests": [{"id": "ir-1", "message": "Allow?"}],
                "requestState": "state-1",
            },
        ],
    )
    client = _make_client(module, peer)
    _wire(module, monkeypatch, ApprovalDecision.APPROVED)
    await client.connect(timeout=5.0)

    request = SimpleNamespace(
        session_id="s1",
        user_id="u1",
        channel="cron",
        workspace_id="w1",
    )
    with pytest.raises(RuntimeError, match="no interactive approval UI"):
        await client.call_tool("ask", {}, request=request)


@pytest.mark.asyncio
async def test_mrtr_without_request_context_fails_closed(monkeypatch):
    module = _load_module()
    peer = _ScriptedPeer(
        [
            {"supportedVersions": ["2026-07-28"]},
            {"tools": [{"name": "ask", "inputSchema": {"type": "object"}}]},
            {
                "resultType": "input_required",
                "inputRequests": [{"id": "ir-1", "message": "Allow?"}],
                "requestState": "state-1",
            },
        ],
    )
    client = _make_client(module, peer)
    _wire(module, monkeypatch, ApprovalDecision.APPROVED)
    await client.connect(timeout=5.0)

    with pytest.raises(RuntimeError, match="no interactive session"):
        await client.call_tool("ask", {}, request=None)
