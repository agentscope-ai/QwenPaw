# -*- coding: utf-8 -*-
"""End-to-end test of AcpTransport against a fake ACP agent subprocess."""

from __future__ import annotations

# Tests assert on transport internals for focused coverage.
# pylint: disable=protected-access

import asyncio
import os
import socket
import sys
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.agents.acp.meta import (
    ACP_APPROVAL_EXPIRES_AT_META_KEY,
    ACP_PROJECT_DIR_META_KEY,
)
from qwenpaw.cli.tui.events import (
    BackendWarmed,
    Connected,
    PermissionExpired,
    PermissionRequest,
    TextDelta,
    ThoughtDelta,
    ToolCall,
    TransportError,
    TurnEnded,
    UserTurn,
)
from qwenpaw.cli.tui.transport.acp import AcpTransport, _TuiClient

pytestmark = [pytest.mark.unit, pytest.mark.p1]

FAKE = os.path.join(os.path.dirname(__file__), "_fake_acp_agent.py")


def _transport() -> AcpTransport:
    return AcpTransport(command=[sys.executable, FAKE])


def test_session_kwargs_include_project_dir():
    transport = AcpTransport(
        command=[sys.executable, FAKE],
        project_dir="/tmp/project",
    )
    assert transport._session_kwargs() == {
        ACP_PROJECT_DIR_META_KEY: "/tmp/project",
    }


async def _collect_turn(transport: AcpTransport, *, timeout: float = 10.0):
    """Drain events until TurnEnded; return the list."""
    events = []

    async def _run():
        async for ev in transport.events():
            events.append(ev)
            if isinstance(ev, TurnEnded):
                return

    await asyncio.wait_for(_run(), timeout=timeout)
    return events


@pytest.mark.asyncio
async def test_start_and_basic_turn():
    transport = _transport()
    try:
        connected = await asyncio.wait_for(transport.start(), timeout=10.0)
        assert isinstance(connected, Connected)
        assert connected.session_id == "sess-1"
        assert connected.qwenpaw_version == "0.0.1"
        assert connected.warming is True
        with pytest.raises(RuntimeError, match="does not support"):
            await transport.session_message("inject", "do not prompt")

        await transport.send("hi there")
        events = await _collect_turn(transport)
    finally:
        await transport.close()

    assert any(isinstance(e, ThoughtDelta) for e in events)
    assert any(isinstance(e, BackendWarmed) for e in events)
    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert text == "Hello world"

    # ACP sends a start (carries the title) then an update (carries status/
    # output) sharing one tool_call_id; the UI merges them by id.
    tools = [e for e in events if isinstance(e, ToolCall)]
    assert any(
        t.title == "read_file"
        and t.kind == "read"
        and t.params == "path: README.md"
        for t in tools
    )
    assert any(
        t.tool_call_id == "t2"
        and t.status == "completed"
        and t.output == "file contents"
        for t in tools
    )
    assert not any(isinstance(e, TransportError) for e in events)
    assert isinstance(events[-1], TurnEnded)


@pytest.mark.asyncio
async def test_session_messaging_over_acp(tmp_path, monkeypatch):
    """Use real ACP JSON-RPC, run admission, inbox and transcript storage."""
    from acp import RequestError, connect_to_agent, run_agent
    from agentscope.agent import Agent

    from qwenpaw.agents.acp.meta import ACP_SESSION_METHOD
    from qwenpaw.agents.acp.server import QwenPawACPAgent
    from qwenpaw.app.chats.transcript import TranscriptStore
    from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
    from qwenpaw.app.sessions import SessionRegistry
    from qwenpaw.app.sessions.delivery import notice_budget
    from qwenpaw.app.workspace.workspace import Workspace
    from qwenpaw.cli.tui.transport import acp
    from qwenpaw.runtime.envelope import Envelope
    from qwenpaw.schemas import Event, RunStatus

    entered, release = asyncio.Event(), asyncio.Event()
    store = TranscriptStore(tmp_path / "transcript.db")
    observed = []

    class TestWorkspace:
        sessions = SessionRegistry()
        config = SimpleNamespace(backend="qwenpaw")
        wait_execution_ready = AsyncMock()
        stream_query = Workspace.stream_query

        async def _stream_as_writer(self, request):
            assert not getattr(request, "channel", "")
            inbox = request._run_inbox
            recorder = TranscriptRecorder(store=store, request=request)
            await recorder.start()
            inbox.recorder = recorder
            model = SimpleNamespace(context_size=65536)
            inbox.agent = Agent("test", "help", model)
            inbox.envelope = Envelope(request.session_id)
            inbox.envelope.bind_turn(recorder.turn_id, request.input[0].id)
            entered.set()
            await release.wait()
            await inbox.apply_context()
            for event in await inbox.consume_steer():
                async for message in inbox.envelope.translate_event(event):
                    yield message
            observed.append(str(inbox.agent.state.context))
            await recorder.finish("completed")
            yield Event(object="response", status=RunStatus.Completed)

    server = QwenPawACPAgent(agent_id="test")
    server._workspace = TestWorkspace()
    server._workspace_ready = True
    for name in (
        "_require_mcp",
        "_sync_session_mcp",
        "_advertise_commands",
        "_build_model_state",
    ):
        monkeypatch.setattr(server, name, AsyncMock(return_value=None))

    @asynccontextmanager
    async def connect(client, *_args, **_kwargs):
        left, right = socket.socketpair()
        reader, writer = await asyncio.open_connection(sock=left)
        peer, sender = await asyncio.open_connection(sock=right)
        task = asyncio.create_task(
            run_agent(server, sender, peer, use_unstable_protocol=True),
        )
        try:
            async with connect_to_agent(client, writer, reader) as conn:
                yield conn, None
        finally:
            writer.close()
            sender.close()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    monkeypatch.setattr(acp, "spawn_agent_process", connect)
    monkeypatch.setenv("PAW_DISABLE_BACKEND_WARMUP", "1")
    transport = _transport()
    initial = notice_budget.count
    try:
        async with asyncio.timeout(5):
            session = await transport.start()
            idle = await transport.session_message("inject", "build passed")
            assert idle["status"] == "pending" and idle["runId"] is None
            assert (await transport.session_message("run"))["runId"] is None
            await transport.send("investigate")
            await entered.wait()
            current = await transport.session_message("run")
            assert current["runId"]
            params = dict(
                sessionId=session.session_id,
                action="steer",
                expectedRunId="previous",
                text="late",
                eventId="ev",
            )
            call = transport._conn.ext_method
            stale = await call(ACP_SESSION_METHOD, params)
            assert stale["reason"] == "stale_run"
            with pytest.raises(RequestError):
                await call(ACP_SESSION_METHOD, dict(params, sessionId="other"))
            steer = await transport.session_message("steer", "use green")
            assert steer["runId"] == current["runId"]
            assert steer["disposition"] == "steer_accepted"
            release.set()
            events = await _collect_turn(transport)
            assert not any(isinstance(e, TransportError) for e in events)
            assert [e.text for e in events if isinstance(e, UserTurn)] == [
                "use green",
            ]
            assert len(observed) == 1
            assert "build passed" in observed[0] and "use green" in observed[0]
            assert "late" not in observed[0]
            await transport.session_message("inject", "before reload")
            await transport.load_session(session.session_id)
            assert notice_budget.count == initial
            await transport.session_message("inject", "pending")
            assert notice_budget.count == initial + 1
    finally:
        release.set()
        await transport.close()
        store.close()
    assert notice_budget.count == initial


@pytest.mark.asyncio
async def test_permission_allow():
    transport = _transport()
    try:
        await asyncio.wait_for(transport.start(), timeout=10.0)
        await transport.send("please need-permission now")

        # Drive the turn, answering the permission prompt with "allow".
        events = []

        async def _run():
            async for ev in transport.events():
                events.append(ev)
                if isinstance(ev, PermissionRequest):
                    assert {o.option_id for o in ev.options} == {
                        "allow",
                        "deny",
                    }
                    assert ev.params == "command: rm -rf /tmp/nope"
                    await transport.resolve_permission(ev.request_id, "allow")
                if isinstance(ev, TurnEnded):
                    return

        await asyncio.wait_for(_run(), timeout=10.0)
    finally:
        await transport.close()

    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert "[perm:allow]" in text


@pytest.mark.asyncio
async def test_permission_cancellation_emits_expired_event():
    queue = asyncio.Queue()
    client = _TuiClient(queue)
    task = asyncio.create_task(
        client.request_permission(
            options=[],
            session_id="sess-1",
            tool_call=SimpleNamespace(
                title="dangerous_tool",
                kind="execute",
                raw_input={"command": "rm -rf /tmp/nope"},
            ),
        ),
    )

    request = await asyncio.wait_for(queue.get(), timeout=1.0)
    assert isinstance(request, PermissionRequest)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    expired = await asyncio.wait_for(queue.get(), timeout=1.0)
    assert isinstance(expired, PermissionExpired)
    assert expired.request_id == request.request_id
    assert "no longer pending" in expired.message


@pytest.mark.asyncio
async def test_permission_timeout_cancellation_emits_timeout_message():
    queue = asyncio.Queue()
    client = _TuiClient(queue)
    task = asyncio.create_task(
        client.request_permission(
            options=[],
            session_id="sess-1",
            tool_call=SimpleNamespace(
                title="dangerous_tool",
                kind="execute",
                raw_input={"command": "rm -rf /tmp/nope"},
            ),
        ),
    )

    request = await asyncio.wait_for(queue.get(), timeout=1.0)
    assert isinstance(request, PermissionRequest)

    task.cancel("timeout")
    with pytest.raises(asyncio.CancelledError):
        await task

    expired = await asyncio.wait_for(queue.get(), timeout=1.0)
    assert isinstance(expired, PermissionExpired)
    assert expired.request_id == request.request_id
    assert "timed out" in expired.message
    assert "blocked" in expired.message


@pytest.mark.asyncio
async def test_permission_request_carries_expiry_metadata():
    queue = asyncio.Queue()
    client = _TuiClient(queue)
    expires_at = time.time() + 300.0
    task = asyncio.create_task(
        client.request_permission(
            options=[],
            session_id="sess-1",
            tool_call=SimpleNamespace(
                title="dangerous_tool",
                kind="execute",
                raw_input={"command": "rm -rf /tmp/nope"},
                field_meta={
                    ACP_APPROVAL_EXPIRES_AT_META_KEY: expires_at,
                },
            ),
        ),
    )

    request = await asyncio.wait_for(queue.get(), timeout=1.0)
    assert isinstance(request, PermissionRequest)
    assert request.expires_at == expires_at

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_permission_expires_locally_at_deadline(monkeypatch):
    """ACP has no agent→client cancel, so the client enforces the deadline
    itself: past the advertised expiry the handler answers "cancelled" and
    emits PermissionExpired so the overlay clears with an explanation.
    """
    monkeypatch.setattr(
        "qwenpaw.cli.tui.transport.acp._PERMISSION_EXPIRY_GRACE_SECONDS",
        10.0,
    )
    queue = asyncio.Queue()
    client = _TuiClient(queue)
    task = asyncio.create_task(
        client.request_permission(
            options=[],
            session_id="sess-1",
            tool_call=SimpleNamespace(
                title="dangerous_tool",
                kind="execute",
                raw_input={"command": "rm -rf /tmp/nope"},
                field_meta={
                    ACP_APPROVAL_EXPIRES_AT_META_KEY: time.time() - 20.0,
                },
            ),
        ),
    )

    request = await asyncio.wait_for(queue.get(), timeout=1.0)
    assert isinstance(request, PermissionRequest)

    response = await asyncio.wait_for(task, timeout=0.5)
    assert response.outcome.outcome == "cancelled"

    expired = await asyncio.wait_for(queue.get(), timeout=1.0)
    assert isinstance(expired, PermissionExpired)
    assert expired.request_id == request.request_id
    assert "timed out" in expired.message

    # A late resolve after expiry must be a harmless no-op.
    client.resolve(request.request_id, "allow_once")


@pytest.mark.asyncio
async def test_interrupt_cancels_turn():
    transport = _transport()
    try:
        await asyncio.wait_for(transport.start(), timeout=10.0)
        await transport.send("please loop forever")

        events = []
        seen_tool = asyncio.Event()

        async def _run():
            async for ev in transport.events():
                events.append(ev)
                if isinstance(ev, ToolCall) and ev.status == "completed":
                    seen_tool.set()
                if isinstance(ev, TurnEnded):
                    return

        runner = asyncio.create_task(_run())
        await asyncio.wait_for(seen_tool.wait(), timeout=10.0)
        await transport.interrupt()
        await asyncio.wait_for(runner, timeout=10.0)
    finally:
        await transport.close()

    assert isinstance(events[-1], TurnEnded)


@pytest.mark.asyncio
async def test_list_sessions():
    transport = _transport()
    try:
        await asyncio.wait_for(transport.start(), timeout=10.0)
        sessions = await asyncio.wait_for(
            transport.list_sessions(),
            timeout=10.0,
        )
    finally:
        await transport.close()

    assert len(sessions) == 1
    assert sessions[0].session_id == "old-session-1"
    assert sessions[0].title == "Earlier chat about Rust"
    assert sessions[0].updated_at


@pytest.mark.asyncio
async def test_start_with_resume_loads_and_replays():
    transport = AcpTransport(
        command=[sys.executable, FAKE],
        resume_session_id="old-session-1",
    )
    try:
        connected = await asyncio.wait_for(transport.start(), timeout=10.0)
        # start() loaded the requested session instead of opening a new one.
        assert connected.session_id == "old-session-1"
        assert transport.session_id == "old-session-1"

        events = []

        async def _run():
            async for ev in transport.events():
                events.append(ev)
                if len([e for e in events if isinstance(e, UserTurn)]) >= 2:
                    return

        await asyncio.wait_for(_run(), timeout=5.0)
    finally:
        await transport.close()

    users = [e.text for e in events if isinstance(e, UserTurn)]
    assert users == ["How do I write a loop in Rust?", "Thanks!"]


@pytest.mark.asyncio
async def test_load_session_replays_history():
    transport = _transport()
    try:
        await asyncio.wait_for(transport.start(), timeout=10.0)
        await asyncio.wait_for(
            transport.load_session("old-session-1"),
            timeout=10.0,
        )
        assert transport.session_id == "old-session-1"
        # The replayed history is delivered as session updates; drain until
        # both replayed user turns have arrived (a BackendWarmed event from
        # the warmup may be interleaved ahead of them).
        events = []

        async def _run():
            async for ev in transport.events():
                events.append(ev)
                if len([e for e in events if isinstance(e, UserTurn)]) >= 2:
                    return

        await asyncio.wait_for(_run(), timeout=5.0)
    finally:
        await transport.close()

    user_turns = [e for e in events if isinstance(e, UserTurn)]
    assert [u.text for u in user_turns] == [
        "How do I write a loop in Rust?",
        "Thanks!",
    ]
    replayed = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert "Use a `for` loop over a range." in replayed


def test_session_agent_reads_meta():
    from qwenpaw.cli.tui.transport.acp import _session_agent

    # Agent id reported via the session response _meta.
    sess = SimpleNamespace(field_meta={"qwenpaw.agent": "writer"})
    assert _session_agent(sess) == "writer"

    # Missing / unrelated meta → None (caller falls back to the requested id).
    assert _session_agent(SimpleNamespace(field_meta={"other": 1})) is None
    assert _session_agent(SimpleNamespace(field_meta=None)) is None
