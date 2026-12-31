# -*- coding: utf-8 -*-
"""Failure finalization must preserve live ownership and durable receipts."""

import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.sessions.events import RunEventStream
from qwenpaw.app.voice_dialogue import Conversation, Speech, VoiceDialogue
from qwenpaw.app.workspace import workspace as workspace_module
from qwenpaw.runtime.steer import RunInbox
from qwenpaw.schemas import (
    AgentRequest,
    AgentResponse,
    Message,
    RunStatus,
    TextContent,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["close", "commit"])
async def test_workspace_failure_keeps_terminal_and_releases_ownership(
    tmp_path,
    monkeypatch,
    failure,
):
    store = TranscriptCatalog(tmp_path)
    request = AgentRequest(
        session_id="session",
        user_id="user",
        channel="console",
        request_context={"turn_id": "test"},
        input=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "hello"},
                ],
            },
        ],
    )
    identity = dict(session_id="session", user_id="user", channel="console")
    closed = 0

    class Stream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            return AgentResponse(status=RunStatus.Completed)

        async def aclose(self):
            nonlocal closed
            closed += 1
            if failure == "close":
                raise RuntimeError("close failed")

    class Runtime(workspace_module.Runtime):
        def __init__(self, **kwargs):
            pass

        def run(self, incoming):
            return Stream()

    monkeypatch.setattr(workspace_module, "Runtime", Runtime)
    monkeypatch.setattr(
        workspace_module,
        "load_agent_config_async",
        AsyncMock(return_value=SimpleNamespace(backend="qwenpaw")),
    )
    original = TranscriptStore.commit_turn

    def commit(self, **kwargs):
        if failure == "commit":
            raise sqlite3.OperationalError("commit failed")
        return original(self, **kwargs)

    monkeypatch.setattr(TranscriptStore, "commit_turn", commit)
    original_fail = store.fail_turn

    def fail_turn(**kwargs):
        # A concurrent history reader must not recover the owned turn.
        page = store.get_page(**identity)
        assert (
            page.messages[0].metadata["qwenpaw_turn_state"]["status"]
            == "running"
        )
        return original_fail(**kwargs)

    monkeypatch.setattr(store, "fail_turn", fail_turn)
    workspace = SimpleNamespace(
        agent_id="test",
        workspace_dir=tmp_path,
        transcript_store=store,
        session=None,
        app_services=None,
        chat_manager=None,
        chat_harness=AsyncMock(return_value="qwenpaw"),
        finalize_turn_usage=AsyncMock(),
    )
    control = request._run_inbox = RunInbox()
    stream = workspace_module.Workspace._stream_query(workspace, request)
    try:
        if failure == "close":
            # Cancellation before a terminal response is observed.
            async def first_item(self):
                return AgentResponse(status=RunStatus.InProgress)

            monkeypatch.setattr(Stream, "__anext__", first_item)
            await anext(stream)
            with pytest.raises(RuntimeError, match="close failed"):
                await stream.aclose()
        else:
            with pytest.raises(
                sqlite3.OperationalError,
                match="commit failed",
            ):
                await anext(stream)
        store.get_page(**identity)
        path = (
            tmp_path
            / "transcripts"
            / (store.storage_id_for(**identity) + ".db")
        )
        with sqlite3.connect(path) as db:
            status = db.execute(
                "SELECT status FROM transcript_turns",
            ).fetchone()[0]
        assert status == "failed"
        assert closed == 1
        assert control.closed
        assert control.agent is None and control.envelope is None
        assert not store._handles
    finally:
        await stream.aclose()
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("main_fails", [False, True])
async def test_a_failed_voice_row_leaves_the_turn_to_its_own_writes(
    tmp_path,
    monkeypatch,
    main_fails,
):
    """The voice row is tried again. Only the agent's writes are the turn's."""
    store = TranscriptCatalog(tmp_path)
    chat = Conversation("agent", "chat", "session", "user", 0)
    monkeypatch.setattr(Conversation, "current", AsyncMock())
    monkeypatch.setattr(Conversation, "owns_run", lambda *_: True)
    request = AgentRequest(
        **chat.identity,
        input=[Message(role="user", content=[TextContent(text="find it")])],
    )
    run = SimpleNamespace(inbox=RunInbox(), events=RunEventStream())
    request._run_inbox = run.inbox
    workspace = SimpleNamespace(
        agent_id="agent",
        workspace_dir=tmp_path,
        transcript_store=store,
        sessions=SimpleNamespace(active_run=lambda _: run),
        session=None,
        app_services=None,
        chat_manager=None,
        chat_harness=AsyncMock(return_value="qwenpaw"),
        finalize_turn_usage=AsyncMock(),
    )
    dialogue = VoiceDialogue(workspace, chat, False, Mock())
    failing = set()
    upsert = TranscriptStore.upsert_message

    def flaky(self, **fields):
        content = fields["message"].content
        if content and content[0].text in failing:
            raise sqlite3.OperationalError("locked")
        return upsert(self, **fields)

    monkeypatch.setattr(TranscriptStore, "upsert_message", flaky)

    def shown():
        messages = store.get_page(**chat.identity, limit=100).messages
        states = {m.metadata["qwenpaw_turn_state"]["status"] for m in messages}
        return [m.content[0].text for m in messages], states

    async def speak(line, text):
        """Finish this line while the chat cannot store it, then retry."""
        line.text, line.playing = text, False
        failing.add(text)
        await dialogue.store()
        assert dialogue.lines == [line] and text not in shown()[0]
        failing.clear()

    class Runtime:
        def __init__(self, **_kwargs):
            pass

        async def run(self, _request):
            first = Speech("assistant", playing=True)
            dialogue.say(first)
            await dialogue.store()  # its place, before the answer
            answer = Message(
                role="assistant",
                content=[TextContent(text="here it is")],
            ).completed()
            if main_fails:
                failing.add("here it is")
                try:
                    yield answer
                finally:
                    failing.clear()
            await speak(first, "hello")
            # A reader sees only the input of a running turn, and must not
            # take the turn for one that nobody records any more.
            assert shown() == (["find it"], {"running"})
            yield answer
            await dialogue.store()
            assert not dialogue.lines
            last = Speech("assistant", playing=True)
            dialogue.say(last)
            await dialogue.store()
            yield AgentResponse(status=RunStatus.Completed, output=[answer])
            # The caption of the last words can come after the answer.
            await speak(last, "goodbye")

    monkeypatch.setattr(workspace_module, "Runtime", Runtime)
    monkeypatch.setattr(
        workspace_module,
        "load_agent_config_async",
        AsyncMock(return_value=SimpleNamespace(backend="qwenpaw")),
    )
    stream = workspace_module.Workspace._stream_query(workspace, request)
    try:
        if main_fails:
            with pytest.raises(sqlite3.OperationalError):
                _ = [event async for event in stream]
            (line,) = dialogue.lines
            line.text, line.playing = "hello", False
            await dialogue.store()
            assert shown() == (["find it", "hello"], {"failed"})
        else:
            events = [event async for event in stream]
            assert events[-1].status == RunStatus.Completed
            await dialogue.store()
            texts = ["find it", "hello", "here it is", "goodbye"]
            assert shown() == (texts, {"completed"})
        assert not dialogue.lines
        assert run.inbox.recorder.finished
    finally:
        await stream.aclose()
        store.close()


def test_failure_settlement_rolls_back_and_preserves_applied_attachment(
    tmp_path,
    monkeypatch,
):
    store = TranscriptStore(tmp_path / "chat.db")
    identity = dict(session_id="s", user_id="u", channel="console")
    store.start_turn(**identity, turn_id="t")
    content = [{"type": "file", "file_url": "/uploads/input.txt"}]
    message = Message(
        role="user",
        content=content,
        metadata={"input_kind": "steer", "client_message_id": "applied"},
    ).completed()
    store.apply_steers(
        session_id="s",
        turn_id="t",
        messages=[(message, 0, "applied")],
    )
    original = store.finish_turn

    def broken(**kwargs):
        raise sqlite3.OperationalError("finalization failed")

    monkeypatch.setattr(store, "finish_turn", broken)
    try:
        with pytest.raises(sqlite3.OperationalError):
            store.fail_turn(session_id="s", turn_id="t", error={})
        assert store.has_applied_input("applied")
        page = store.get_page(**identity)
        assert (
            page.messages[0].metadata["qwenpaw_turn_state"]["status"]
            == "running"
        )
        monkeypatch.setattr(store, "finish_turn", original)
        assert store.fail_turn(session_id="s", turn_id="t", error={})
        store.rebuild_projections()
        assert store.has_applied_input("applied")
        page = store.get_page(**identity)
        assert page.messages[0].content == message.content
        assert (
            page.messages[0].metadata["qwenpaw_turn_state"]["status"]
            == "failed"
        )
    finally:
        store.close()
