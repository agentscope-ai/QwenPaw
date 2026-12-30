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
from qwenpaw.tool_calls import ToolCoordinator
from qwenpaw.tool_calls._context import ToolCallContext
from qwenpaw.tool_calls._entry import ToolCallEntry, ToolCallStatus
from qwenpaw.tool_calls._stream import ToolStream


@pytest.fixture
def coordinator():
    return ToolCoordinator(default_timeout_secs=60)


@pytest.fixture
def client(coordinator):
    application = FastAPI()
    application.state.app_services = SimpleNamespace(
        tool_coordinator=coordinator,
    )
    application.include_router(tool_calls_router)
    with TestClient(application) as http:
        yield http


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


def test_unqualified_call_is_scoped_to_its_session(client, coordinator):
    entry = _running_entry()
    coordinator._entries[entry.key] = entry
    path = "/tool-calls/session-a/tc-1"
    body = client.get(path).json()
    assert (body["session_id"], body["tool_call_id"], body["run_id"]) == (
        "session-a",
        "tc-1",
        None,
    )
    other_chat = "/tool-calls/other/tc-1"
    missing = client.get(other_chat)
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Tool call not found"
    assert client.post(f"{other_chat}/cancel").status_code == 404
    assert not entry.ctx.cancel_event.is_set()


def test_tool_controls_follow_the_selected_agent(client, coordinator):
    path = "/tool-calls/session-a/tc-1"
    for agent, run in (("agent-1", "first"), ("agent-2", "second")):
        entry = _running_entry()
        entry.ctx.agent_id = agent
        entry.ctx.run_id = run
        coordinator._entries[entry.key] = entry
    headers = {"X-Agent-Id": "agent-1"}
    scoped = client.get("/tool-calls/session-a", headers=headers).json()
    assert [entry["run_id"] for entry in scoped["items"]] == ["first"]
    assert client.get(path, headers=headers).json()["run_id"] == "first"
    assert (
        client.post(
            f"{path}/cancel?run_id=second",
            headers=headers,
        ).status_code
        == 404
    )
    assert not entry.ctx.cancel_event.is_set()
    assert client.post(f"{path}/cancel", headers=headers).status_code == 202
    assert not entry.ctx.cancel_event.is_set()


def test_run_selects_one_of_two_calls_with_the_same_id(client, coordinator):
    from agentscope.message import TextBlock
    from agentscope.tool import ToolResponse

    class Output:
        is_closed = True

        def __init__(self, text):
            self.text = text

        async def subscribe(self):
            yield self.text

    path = "/tool-calls/session-a/tc-1"

    def add_call(run):
        entry = _running_entry()
        entry.ctx.run_id = run
        entry.final_response = ToolResponse(content=[TextBlock(text=run)])
        entry.stream = Output(run)
        coordinator._entries[entry.key] = entry
        return entry

    first = add_call("first")
    second = add_call("second")
    calls = client.get("/tool-calls/session-a").json()["items"]
    assert {call["run_id"] for call in calls} == {"first", "second"}
    assert client.get(path).status_code == 409
    assert client.post(f"{path}/cancel").status_code == 409
    query = {"run_id": "second"}
    assert (
        client.post("/tool-calls/other/tc-1/cancel", params=query).status_code
        == 404
    )
    assert not second.ctx.cancel_event.is_set()
    assert client.get(path, params=query).json()["run_id"] == "second"
    assert (
        client.get(f"{path}/output", params=query).json()["content"][0]["text"]
        == "second"
    )
    assert (
        '"data": "second"' in client.get(f"{path}/stream", params=query).text
    )
    for target in ("kill", "offload"):
        response = client.post(
            f"{path}/extend-deadline",
            params=query,
            json={"target": target, "seconds": 60},
        )
        assert response.status_code == 202
        assert getattr(second.ctx, f"{target}_deadline") is not None
        assert getattr(first.ctx, f"{target}_deadline") is None
    assert client.post(f"{path}/offload", params=query).status_code == 202
    assert second.ctx.offload_reason and first.ctx.offload_reason is None
    assert client.post(f"{path}/cancel", params=query).status_code == 202
    assert (
        second.ctx.cancel_event.is_set()
        and not first.ctx.cancel_event.is_set()
    )

    for entry in (first, second):
        coordinator._entries.pop(entry.key)
        entry.status = ToolCallStatus.COMPLETED
        coordinator._store_completed(entry)
        assert client.get(f"{path}/output").status_code == 409
        assert (
            client.get(
                f"{path}/output",
                params={"run_id": entry.ctx.run_id},
            ).json()["content"][0]["text"]
            == entry.ctx.run_id
        )
    assert client.post(f"{path}/cancel", params=query).status_code == 409


def test_same_run_reused_id_survives_reverse_completion(client, coordinator):
    path = "/tool-calls/session-a/tc-1"
    entries = [_running_entry(), _running_entry()]
    for entry in entries:
        entry.ctx.run_id = "same"
        coordinator._entries[entry.key] = entry
    assert len(client.get("/tool-calls/session-a").json()["items"]) == 2
    assert client.post(f"{path}/cancel?run_id=same").status_code == 409
    query = {"instance_id": entries[0].instance_id}
    assert client.post(f"{path}/cancel", params=query).status_code == 202
    assert entries[0].ctx.cancel_event.is_set()
    assert not entries[1].ctx.cancel_event.is_set()
    for entry in reversed(entries):
        coordinator._entries.pop(entry.key)
        entry.status = ToolCallStatus.COMPLETED
        coordinator._store_completed(entry)
        for item in entries:
            query = {"instance_id": item.instance_id}
            assert client.get(path, params=query).json()["instance_id"] == (
                item.instance_id
            )


@pytest.mark.asyncio
async def test_commands_and_task_stop_respect_chat(coordinator):
    from qwenpaw.app.app_services import _builtin_tool_commands as commands
    from qwenpaw.tool_calls import reset_call_context, set_call_context

    ctx = SimpleNamespace(
        agent_id="agent-1",
        session_id="session-a",
        request=SimpleNamespace(_tool_chat_id="a", tool_chat_id="b"),
    )
    entry = _running_entry()
    entry.ctx.chat_id = "b"
    coordinator._entries[entry.key] = entry
    stop = coordinator.as_cancel_tool()
    owner = _running_entry().ctx
    owner.chat_id = "a"
    await stop("tc-1")
    token = set_call_context(owner)
    try:
        for chat in ("a", "b"):
            ctx.request._tool_chat_id = owner.chat_id = chat
            listing = await commands._handle_tools(coordinator, ctx, "")
            assert ("tc-1" in listing.get_text_content()) == (chat == "b")
            await commands._handle_tool_bg(coordinator, ctx, "tc-1")
            assert bool(entry.ctx.offload_reason) == (chat == "b")
            await commands._handle_tool_cancel(coordinator, ctx, "tc-1")
            assert entry.ctx.cancel_event.is_set() == (chat == "b")
            entry.ctx.cancel_event.clear()
            await stop("tc-1")
            assert entry.ctx.cancel_event.is_set() == (chat == "b")
        entry.ctx.cancel_event.clear()
        other = _running_entry()
        other.ctx.chat_id = "b"
        coordinator._entries[other.key] = other
        await stop("tc-1")
        assert not entry.ctx.cancel_event.is_set()
        assert not other.ctx.cancel_event.is_set()
    finally:
        reset_call_context(token)
