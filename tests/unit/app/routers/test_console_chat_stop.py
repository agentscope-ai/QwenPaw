# -*- coding: utf-8 -*-
"""Regression tests for Console chat Stop propagation."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from qwenpaw.app.routers import console as console_mod
from qwenpaw.app.sessions import SessionRegistry
from qwenpaw.app.sessions.runtime import RunRequest
from qwenpaw.exceptions import ChatIdentityConflictError
from qwenpaw.tool_calls import CancelReason


@pytest.fixture(name="stop_workspace")
async def fixture_stop_workspace(workspace_mock):
    workspace_mock.agent_id = "agent-a"
    workspace_mock.sessions = SessionRegistry()
    workspace_mock.chat_manager = MagicMock()
    started = asyncio.Event()

    async def reply(_payload):
        started.set()
        await asyncio.Future()
        yield

    run = workspace_mock.sessions.start_if_idle(
        "chat-uuid",
        RunRequest(None, reply, workspace_mock),
    )
    assert run is not None
    try:
        await asyncio.wait_for(started.wait(), 2)
        yield workspace_mock
    finally:
        await workspace_mock.sessions.request_stop("chat-uuid")


@pytest.fixture(name="coordinator")
def fixture_coordinator() -> MagicMock:
    value = MagicMock()
    value.cancel_running_for_session = AsyncMock(return_value=1)
    value.cancel_running_for_chat = AsyncMock(return_value=(1, False))
    return value


@pytest.fixture(name="app")
def fixture_app(manager_mock, stop_workspace, coordinator) -> FastAPI:
    manager_mock.get_agent.return_value = stop_workspace
    application = FastAPI()
    application.state.multi_agent_manager = manager_mock
    application.state.app_services = SimpleNamespace(
        tool_coordinator=coordinator,
    )
    application.include_router(console_mod.router, prefix="/api")
    return application


@pytest.mark.asyncio
async def test_stop_uuid_joins_the_run_and_its_tools(
    app,
    stop_workspace,
    coordinator,
) -> None:
    chat = SimpleNamespace(id="chat-uuid", session_id="runtime-session")
    stop_workspace.chat_manager.get_chat = AsyncMock(return_value=chat)
    stop_workspace.chat_manager.get_chat_id_by_session = AsyncMock()
    run = stop_workspace.sessions.active_run("chat-uuid")

    async def cancel_tools(*_args, **_kwargs) -> int:
        assert stop_workspace.sessions.active_run("chat-uuid") is run
        return 1

    coordinator.cancel_running_for_session.side_effect = cancel_tools

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/console/chat/stop",
            params={"chat_id": "chat-uuid"},
        )

    assert response.status_code == 200
    assert response.json() == {"stopped": True}
    assert run.outcome == "cancelled"
    assert stop_workspace.sessions.active_run("chat-uuid") is None
    coordinator.cancel_running_for_session.assert_awaited_once_with(
        "runtime-session",
        agent_id="agent-a",
        reason=CancelReason.USER,
        run_id=run.run_id,
    )


@pytest.mark.asyncio
async def test_internal_timeout_stop_preserves_reason(
    app,
    stop_workspace,
    coordinator,
) -> None:
    chat = SimpleNamespace(id="chat-uuid", session_id="runtime-session")
    stop_workspace.chat_manager.get_chat = AsyncMock(return_value=chat)
    stop_workspace.chat_manager.get_chat_id_by_session = AsyncMock()
    run = stop_workspace.sessions.active_run("chat-uuid")

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/console/chat/stop",
            params={
                "chat_id": "chat-uuid",
                "cancel_reason": "timeout",
            },
        )

    assert response.status_code == 200
    coordinator.cancel_running_for_session.assert_awaited_once_with(
        "runtime-session",
        agent_id="agent-a",
        reason=CancelReason.TIMEOUT,
        run_id=run.run_id,
    )


@pytest.mark.asyncio
async def test_stop_runtime_session_resolves_uuid_and_reports_tool_stop(
    app,
    stop_workspace,
    coordinator,
) -> None:
    chat = SimpleNamespace(id="chat-uuid", session_id="runtime-session")
    stop_workspace.chat_manager.get_chat = AsyncMock(
        side_effect=[None, chat],
    )
    stop_workspace.chat_manager.get_chat_id_by_session = AsyncMock(
        return_value="chat-uuid",
    )
    run = stop_workspace.sessions.active_run("chat-uuid")

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/console/chat/stop",
            params={"chat_id": "runtime-session"},
        )

    assert response.status_code == 200
    assert response.json() == {"stopped": True}
    resolve_session = stop_workspace.chat_manager.get_chat_id_by_session
    resolve_session.assert_awaited_once_with(
        session_id="runtime-session",
        channel="console",
        require_unique=True,
    )
    coordinator.cancel_running_for_session.assert_awaited_once_with(
        "runtime-session",
        agent_id="agent-a",
        reason=CancelReason.USER,
        run_id=run.run_id,
    )


@pytest.mark.asyncio
async def test_stop_keeps_backward_compatibility_without_app_services(
    manager_mock,
    stop_workspace,
) -> None:
    application = FastAPI()
    application.state.multi_agent_manager = manager_mock
    application.include_router(console_mod.router, prefix="/api")
    stop_workspace.chat_manager.get_chat = AsyncMock(return_value=None)
    stop_workspace.chat_manager.get_chat_id_by_session = AsyncMock(
        return_value=None,
    )

    async with AsyncClient(
        transport=ASGITransport(app=application),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/console/chat/stop",
            params={"chat_id": "chat-uuid"},
        )

    assert response.status_code == 200
    assert response.json() == {"stopped": True}
    assert stop_workspace.sessions.active_run("chat-uuid") is None


class _Capture(logging.Handler):
    """Direct-attach capture; immune to propagate=False configurations."""

    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@pytest.mark.asyncio
async def test_stop_audit_log_carries_reason_and_initiator(
    app,
    stop_workspace,
) -> None:
    """GH-8252: one INFO line must attribute WHO stopped the chat and WHY,
    with CR/LF neutralized so untrusted IDs cannot forge log lines."""
    chat = SimpleNamespace(id="chat-uuid", session_id="runtime-session")
    stop_workspace.chat_manager.get_chat = AsyncMock(return_value=chat)
    stop_workspace.chat_manager.get_chat_id_by_session = AsyncMock()

    capture = _Capture()
    logger = logging.getLogger("qwenpaw.app.routers.console")
    logger.addHandler(capture)
    logger.setLevel(logging.INFO)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/console/chat/stop",
                params={
                    "chat_id": "chat-uuid",
                    "cancel_reason": "timeout",
                    "initiator": "caller:session\r\nfake forged line",
                },
            )
    finally:
        logger.removeHandler(capture)

    assert response.status_code == 200
    audit = [m for m in capture.messages if "[STOP API] chat stop" in m]
    assert len(audit) == 1, capture.messages
    line = audit[0]
    assert "chat_id=chat-uuid" in line
    assert "reason=timeout" in line
    assert "initiator=caller:session\\r\\nfake forged line" in line
    assert "stopped=True" in line
    # the raw CR/LF must never reach the formatted line
    assert "\n" not in line and "\r" not in line


@pytest.mark.asyncio
async def test_stop_audit_log_defaults_without_initiator(
    app,
    stop_workspace,
) -> None:
    """Backward compatibility: callers that do not send initiator still
    get an auditable line with reason=user and initiator placeholder."""
    chat = SimpleNamespace(id="chat-uuid", session_id="runtime-session")
    stop_workspace.chat_manager.get_chat = AsyncMock(return_value=chat)
    stop_workspace.chat_manager.get_chat_id_by_session = AsyncMock()

    capture = _Capture()
    logger = logging.getLogger("qwenpaw.app.routers.console")
    logger.addHandler(capture)
    logger.setLevel(logging.INFO)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/console/chat/stop",
                params={"chat_id": "chat-uuid"},
            )
    finally:
        logger.removeHandler(capture)

    assert response.status_code == 200
    audit = [m for m in capture.messages if "[STOP API] chat stop" in m]
    assert len(audit) == 1, capture.messages
    assert "reason=user" in audit[0]
    assert "initiator=-" in audit[0]


@pytest.mark.asyncio
async def test_stop_ambiguous_session_or_partial_scope(
    app,
    stop_workspace,
    coordinator,
):
    manager = stop_workspace.chat_manager
    manager.get_chat = AsyncMock(return_value=None)
    manager.get_chat_id_by_session = AsyncMock(
        side_effect=ChatIdentityConflictError(),
    )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        url = "/api/console/chat/stop?chat_id=shared"
        assert (await client.post(url)).status_code == 409
        coordinator.cancel_running_for_chat.assert_not_awaited()
        assert stop_workspace.sessions.active_run("chat-uuid") is not None
        manager.get_chat.return_value = SimpleNamespace(session_id="s")
        coordinator.cancel_running_for_chat.return_value = (0, True)
        assert (await client.post(url)).json() == {
            "stopped": False,
            "tool_scope_incomplete": True,
        }


@pytest.mark.asyncio
async def test_pre_header_stop_cannot_cancel_successor(app, stop_workspace):
    chat = SimpleNamespace(id="chat-uuid", session_id="runtime-session")
    stop_workspace.chat_manager.get_chat = AsyncMock(return_value=chat)
    run = stop_workspace.sessions.active_run(chat.id)
    run.request.channel_id = "console"
    run.request.envelope = SimpleNamespace(correlation_id="current")
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        for expected in ("previous", "current"):
            response = await client.post(
                "/api/console/chat/stop",
                params={
                    "chat_id": chat.id,
                    "expected_client_message_id": expected,
                },
            )
            assert response.json()["stopped"] == (expected == "current")
            if expected == "previous":
                assert stop_workspace.sessions.active_run(chat.id) is run
    assert run.outcome == "cancelled"
