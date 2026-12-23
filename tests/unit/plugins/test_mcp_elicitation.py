# -*- coding: utf-8 -*-
"""MCP client elicitation support on the legacy (2025-11-25) path."""

from __future__ import annotations

import importlib
import importlib.util
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp import types as mcp_types

PLUGIN_DIR = Path(__file__).resolve().parents[3] / "plugins/protocol/mcp"
_PKG = "qwenpaw_mcp_elicitation_under_test"


def _modules():
    if _PKG not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            _PKG,
            PLUGIN_DIR / "__init__.py",
            submodule_search_locations=[str(PLUGIN_DIR)],
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[_PKG] = module
        spec.loader.exec_module(module)
    return (
        importlib.import_module(f"{_PKG}.mcp_stateful_client"),
        importlib.import_module(f"{_PKG}.session"),
        importlib.import_module(f"{_PKG}.connection"),
        importlib.import_module(f"{_PKG}.mcp_streamable_http"),
    )


def _schema(enum=None):
    enum = enum or [
        "Allow for this session",
        "Deny",
        "Always allow",
        "Always deny",
    ]
    return {
        "type": "object",
        "properties": {
            "decision": {
                "type": "string",
                "title": "Decision",
                "enum": enum,
            },
        },
        "required": ["decision"],
    }


def _form_params(enum=None):
    return mcp_types.ElicitRequestFormParams(
        mode="form",
        message="Allow computer use to read and control Clash Verge?",
        requestedSchema=_schema(enum),
    )


class _FakeApprovalService:
    def __init__(self, decision, exc=None):
        self.decision = decision
        self.exc = exc
        self.created = []
        self.cancelled = []

    async def create_pending_summary(self, **kwargs):
        if self.exc is not None:
            raise self.exc
        self.created.append(kwargs)
        return SimpleNamespace(request_id="req-1", **kwargs)

    async def wait_for_approval(self, pending, timeout):
        return self.decision

    async def cancel_request(self, request_id, *, actor=None):
        self.cancelled.append((request_id, actor))


def _client(stateful, *, channel="console", active=True):
    client = stateful.StdIOStatefulClient(
        name="dsh-cua",
        command="echo",
        logger=logging.getLogger("test-mcp-elicitation"),
    )
    if active:
        client._active_requests.append(  # pylint: disable=protected-access
            SimpleNamespace(
                session_id="sess-1",
                workspace_id="default",
                user_id="user-1",
                channel=channel,
            ),
        )
    return client


@pytest.fixture()
def fake_service(monkeypatch):
    from qwenpaw.app import approvals

    def install(decision, exc=None):
        service = _FakeApprovalService(decision, exc)
        monkeypatch.setattr(
            approvals,
            "get_approval_service",
            lambda: service,
        )
        return service

    return install


def test_session_subclass_passes_elicitation_callback():
    _, session, _, _ = _modules()

    async def cb(context, params):
        return None

    sess = session.ClientSession(
        None,
        None,
        logger=logging.getLogger("test"),
        elicitation_callback=cb,
    )
    assert sess._elicitation_callback is cb  # pylint: disable=protected-access


async def test_approved_form_accepts_with_session_scoped_allow(fake_service):
    from qwenpaw.security.tool_guard.approval import ApprovalDecision

    stateful, _, _, _ = _modules()
    service = fake_service(ApprovalDecision.APPROVED)
    client = _client(stateful)

    result = (
        await client._handle_elicitation(  # pylint: disable=protected-access
            None,
            _form_params(),
        )
    )

    assert result.action == "accept"
    assert result.content == {"decision": "Allow for this session"}
    assert len(service.created) == 1
    created = service.created[0]
    assert created["session_id"] == "sess-1"
    assert created["channel"] == "console"
    assert created["summary"].source_type == "mcp_elicitation"
    assert "Allow for this session" in created["summary"].result_summary


async def test_denied_form_declines(fake_service):
    from qwenpaw.security.tool_guard.approval import ApprovalDecision

    stateful, _, _, _ = _modules()
    fake_service(ApprovalDecision.DENIED)
    client = _client(stateful)

    result = (
        await client._handle_elicitation(  # pylint: disable=protected-access
            None,
            _form_params(),
        )
    )
    assert result.action == "decline"


async def test_timeout_cancels(fake_service):
    from qwenpaw.security.tool_guard.approval import ApprovalDecision

    stateful, _, _, _ = _modules()
    fake_service(ApprovalDecision.TIMEOUT)
    client = _client(stateful)

    result = (
        await client._handle_elicitation(  # pylint: disable=protected-access
            None,
            _form_params(),
        )
    )
    assert result.action == "cancel"


async def test_missing_request_context_declines_without_asking(fake_service):
    from qwenpaw.security.tool_guard.approval import ApprovalDecision

    stateful, _, _, _ = _modules()
    service = fake_service(ApprovalDecision.APPROVED)
    client = _client(stateful, active=False)

    result = (
        await client._handle_elicitation(  # pylint: disable=protected-access
            None,
            _form_params(),
        )
    )
    assert result.action == "decline"
    assert service.created == []


async def test_two_concurrent_calls_are_ambiguous_and_decline(fake_service):
    from qwenpaw.security.tool_guard.approval import ApprovalDecision

    stateful, _, _, _ = _modules()
    service = fake_service(ApprovalDecision.APPROVED)
    client = _client(stateful)
    client._active_requests.append(  # pylint: disable=protected-access
        client._active_requests[0],  # pylint: disable=protected-access
    )

    result = (
        await client._handle_elicitation(  # pylint: disable=protected-access
            None,
            _form_params(),
        )
    )
    assert result.action == "decline"
    assert service.created == []


async def test_non_console_channel_declines(fake_service):
    from qwenpaw.security.tool_guard.approval import ApprovalDecision

    stateful, _, _, _ = _modules()
    service = fake_service(ApprovalDecision.APPROVED)
    client = _client(stateful, channel="wechat")

    result = (
        await client._handle_elicitation(  # pylint: disable=protected-access
            None,
            _form_params(),
        )
    )
    assert result.action == "decline"
    assert service.created == []


async def test_url_mode_and_free_text_form_decline(fake_service):
    from qwenpaw.security.tool_guard.approval import ApprovalDecision

    stateful, _, _, _ = _modules()
    service = fake_service(ApprovalDecision.APPROVED)
    client = _client(stateful)

    url_params = mcp_types.ElicitRequestURLParams(
        mode="url",
        message="Open this page",
        url="https://example.com",
        elicitationId="e-1",
    )
    result = (
        await client._handle_elicitation(  # pylint: disable=protected-access
            None,
            url_params,
        )
    )
    assert result.action == "decline"

    free_form = mcp_types.ElicitRequestFormParams(
        mode="form",
        message="Type your name",
        requestedSchema={
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    )
    result = (
        await client._handle_elicitation(  # pylint: disable=protected-access
            None,
            free_form,
        )
    )
    assert result.action == "decline"
    assert service.created == []


async def test_approval_service_failure_declines(fake_service):
    from qwenpaw.security.tool_guard.approval import ApprovalDecision

    stateful, _, _, _ = _modules()
    fake_service(ApprovalDecision.APPROVED, exc=RuntimeError("boom"))
    client = _client(stateful)

    result = (
        await client._handle_elicitation(  # pylint: disable=protected-access
            None,
            _form_params(),
        )
    )
    assert result.action == "decline"


def test_allow_label_prefers_non_persistent_allow():
    stateful, _, _, _ = _modules()
    assert (
        stateful._pick_allow_label(  # pylint: disable=protected-access
            ["Always allow", "Allow for this session", "Deny"],
        )
        == "Allow for this session"
    )
    assert (
        stateful._pick_allow_label(  # pylint: disable=protected-access
            ["Deny", "Always deny"],
        )
        is None
    )


async def test_connection_passes_request_context_to_call_tool():
    _, _, connection, _ = _modules()

    class _Client:
        def __init__(self):
            self.kwargs = None

        async def call_tool(self, name, arguments, *, request=None):
            self.kwargs = (name, arguments, request)
            return {"content": [], "isError": False}

    class _Request:
        def __init__(self):
            self.session_id = "sess-1"

        def check_cancelled(self):
            pass

    conn = connection.MCPConnection.__new__(connection.MCPConnection)
    conn._client = _Client()  # pylint: disable=protected-access
    request = _Request()
    await conn.invoke("echo", {"a": 1}, request)

    assert conn._client.kwargs == (
        "echo",
        {"a": 1},
        request,
    )  # pylint: disable=protected-access
