# -*- coding: utf-8 -*-
"""Unit tests for ``qwenpaw.app.routers.tool_calls`` session scoping."""

# pylint: disable=redefined-outer-name
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qwenpaw.app.app_services._builtin_tool_commands import (
    build_tool_command_specs,
)
from qwenpaw.app.routers.tool_calls import router as tool_calls_router
from qwenpaw.tool_calls import (
    ToolCoordinator,
    reset_call_context,
    set_call_context,
)
from qwenpaw.tool_calls._context import ToolCallContext
from qwenpaw.tool_calls._entry import ToolCallEntry, ToolCallStatus
from qwenpaw.tool_calls._stream import ToolStream


@pytest.fixture
def coordinator() -> ToolCoordinator:
    service = ToolCoordinator()
    entry = _running_entry()
    service._entries[entry.instance_id] = entry
    return service


@pytest.fixture
def client(coordinator: ToolCoordinator) -> TestClient:
    application = FastAPI()
    application.state.app_services = SimpleNamespace(
        tool_coordinator=coordinator,
    )
    application.include_router(tool_calls_router, prefix="/api")
    return TestClient(application)


def _running_entry(
    *,
    tool_call_id: str = "tc-1",
    session_id: str = "session-a",
) -> ToolCallEntry:
    return ToolCallEntry(
        ctx=ToolCallContext(
            tool_call_id=tool_call_id,
            tool_name="shell",
            session_id=session_id,
            agent_id="agent-1",
            root_session_id="root-1",
            started_at=0.0,
            offload_deadline=None,
            cancel_event=asyncio.Event(),
        ),
        stream=ToolStream(tool_call_id=tool_call_id, session_id=session_id),
        final_response=None,
        status=ToolCallStatus.RUNNING,
    )


def test_get_call_rejects_session_mismatch(
    client: TestClient,
    coordinator: ToolCoordinator,
) -> None:
    resp = client.get("/api/tool-calls/session-b/tc-1")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Tool call not found"


def test_cancel_rejects_session_mismatch(
    client: TestClient,
    coordinator: ToolCoordinator,
) -> None:
    resp = client.post("/api/tool-calls/wrong-session/tc-1/cancel")
    assert resp.status_code == 404
    assert not coordinator.get("tc-1").ctx.cancel_event.is_set()


def test_get_call_allows_matching_session(
    client: TestClient,
    coordinator: ToolCoordinator,
) -> None:
    resp = client.get("/api/tool-calls/session-a/tc-1")
    assert resp.status_code == 200
    body = resp.json()
    assert body["tool_call_id"] == "tc-1"
    assert body["session_id"] == "session-a"


def test_instance_replacement_and_legacy_conflict(client, coordinator):
    old = coordinator.get("tc-1")
    new = _running_entry()
    new.ctx.chat_id = "B"
    coordinator._entries[new.instance_id] = new
    path = "/api/tool-calls/session-a/tc-1"
    assert client.get(path).status_code == 409
    assert client.post(f"{path}/cancel").status_code == 409
    assert coordinator.get("tc-1") is None
    params = {"instance_id": new.instance_id, "chat_id": "B"}
    headers = {"X-Agent-Id": "wrong"}
    assert client.get(path, params=params, headers=headers).status_code == 404
    params["chat_id"] = "wrong"
    assert client.get(path, params=params).status_code == 404
    params["chat_id"] = "B"
    assert client.get(path, params=params).json()["instance_id"] == (
        new.instance_id
    )
    assert client.post(f"{path}/cancel", params=params).status_code == 202
    assert new.ctx.cancel_event.is_set()
    assert not old.ctx.cancel_event.is_set()
    del coordinator._entries[new.instance_id]
    assert client.post(f"{path}/cancel", params=params).status_code == 404
    assert not old.ctx.cancel_event.is_set()


def test_list_and_detail_scope_shared_session(client, coordinator):
    target = coordinator.get("tc-1")
    target.ctx.chat_id = "A"
    for agent, chat in [("agent-1", "B"), ("agent-2", "A")]:
        peer = _running_entry()
        peer.ctx.agent_id = agent
        peer.ctx.chat_id = chat
        coordinator._entries[peer.instance_id] = peer
    path = "/api/tool-calls/session-a"
    scope = {"headers": {"X-Agent-Id": "agent-1"}, "params": {"chat_id": "A"}}
    result = client.get(path, **scope).json()
    assert result["total"] == 1
    assert result["items"][0]["instance_id"] == target.instance_id
    detail = client.get(f"{path}/tc-1", **scope)
    assert detail.json()["instance_id"] == target.instance_id
    assert client.get(path).json()["total"] == 3
    assert client.get(f"{path}/tc-1").status_code == 409


@pytest.mark.asyncio
async def test_completed_call_elapsed_uses_completion_clock(
    client,
    coordinator,
    monkeypatch,
):
    entry = coordinator.get("tc-1")
    entry.ctx.started_at = 20.0
    loop = asyncio.get_running_loop()
    with monkeypatch.context() as patch:
        patch.setattr(loop, "time", lambda: 24.25)
        await coordinator._finalize_completed(entry)

    path = "/api/tool-calls/session-a/tc-1"
    params = {"instance_id": entry.instance_id}
    response = client.get(path, params=params)
    assert response.status_code == 200
    assert response.json()["status"] == "completed"
    assert response.json()["elapsed"] == 4.25
    assert client.get(path, params=params).json()["elapsed"] == 4.25


@pytest.mark.asyncio
async def test_cached_output_never_targets_replacement(client, coordinator):
    old = coordinator.get("tc-1")
    await old.stream.close()
    await coordinator._finalize_completed(old)
    new = _running_entry()
    coordinator._entries[new.instance_id] = new
    path = "/api/tool-calls/session-a/tc-1"
    params = {"instance_id": old.instance_id}
    assert client.get(f"{path}/output").status_code == 409
    assert client.get(f"{path}/output", params=params).json()["is_closed"]
    assert client.get(f"{path}/stream", params=params).status_code == 200
    assert client.post(f"{path}/cancel", params=params).status_code == 409
    assert not new.ctx.cancel_event.is_set()
    assert not await coordinator.cancel("tc-1")
    assert not await coordinator.request_offload("tc-1")
    assert not await coordinator.extend_kill_deadline("tc-1", seconds=5)
    params = {"instance_id": new.instance_id}
    response = client.post(
        f"{path}/extend-deadline",
        params=params,
        json={"seconds": 5},
    )
    assert response.status_code == 202
    assert new.ctx.offload_deadline is not None
    assert old.ctx.offload_deadline is None
    new.ctx.kill_deadline = asyncio.get_running_loop().time() + 300
    assert client.post(f"{path}/offload", params=params).status_code == 202
    assert new.ctx.offload_reason is not None
    assert old.ctx.offload_reason is None


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["tool-cancel", "tool-bg", "TaskStop"])
async def test_internal_controls_bind_owner(coordinator, command):
    peer = coordinator.get("tc-1")
    target = _running_entry()
    target.ctx.chat_id = "my-chat"
    target.ctx.kill_deadline = asyncio.get_running_loop().time() + 300
    coordinator._entries[target.instance_id] = target
    if command == "TaskStop":
        token = set_call_context(target.ctx)
        try:
            await coordinator.as_cancel_tool()("tc-1")
        finally:
            reset_call_context(token)
    else:
        ctx = SimpleNamespace(
            session_id=target.ctx.session_id,
            agent_id=target.ctx.agent_id,
            request=SimpleNamespace(tool_chat_id="my-chat"),
        )
        specs = build_tool_command_specs(coordinator)
        spec = next(item for item in specs if item.name == command)
        await spec.handler(ctx, "tc-1")
    if command == "tool-bg":
        assert target.ctx.offload_reason is not None
    else:
        assert target.ctx.cancel_event.is_set()
    assert not peer.ctx.cancel_event.is_set()
    assert peer.ctx.offload_reason is None
