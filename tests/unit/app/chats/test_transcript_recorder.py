# -*- coding: utf-8 -*-
"""Tests for best-effort durable transcript recording."""

from __future__ import annotations

import asyncio
import gc
import threading
import weakref
from pathlib import Path
from unittest.mock import Mock

import pytest

from qwenpaw._session_signals import TURN_COMMIT_KEY
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.transcript_recorder import (
    TRANSCRIPT_TURN_ID_CONTEXT_KEY,
    TranscriptRecorder,
)
from qwenpaw.constant import QWENPAW_CLIENT_MESSAGE_ID_KEY
from qwenpaw.runtime.console_turn_state import REGENERATE_FROM
from qwenpaw.schemas import (
    AgentRequest,
    AgentResponse,
    Message,
    MessageType,
    Role,
    RunStatus,
    TextContent,
)


def _request() -> AgentRequest:
    return AgentRequest(
        session_id="session-1",
        user_id="user-1",
        channel="console",
        input=[
            Message(
                id="user-message",
                role=Role.USER,
                content=[TextContent(text="hello")],
                metadata={QWENPAW_CLIENT_MESSAGE_ID_KEY: "client-1"},
            ),
        ],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user_id,channel,unknown",
    [
        ("user-1", "console", False),
        ("user-1", None, False),
        ("", "group", True),
    ],
)
async def test_records_request_and_terminal_response(
    tmp_path: Path,
    user_id: str,
    channel: str | None,
    unknown: bool,
) -> None:
    store = TranscriptStore(tmp_path / "session.db")
    request = _request()
    request.user_id = user_id
    request.channel = channel
    request._channel_actor_unknown = unknown
    recorder = TranscriptRecorder(
        store=store,
        request=request,
    )
    assistant = Message(
        id="assistant-message",
        role=Role.ASSISTANT,
        content=[TextContent(text="hi")],
        status=RunStatus.Completed,
    )

    await recorder.start()
    await recorder.observe(assistant.model_copy(update={"content": []}))
    await recorder.observe(assistant)
    await recorder.observe(
        AgentResponse(
            output=[assistant],
            status=RunStatus.Completed,
            completed_at="2026-09-20T12:00:00+00:00",
        ),
    )

    page = store.get_page(
        session_id="session-1",
        user_id=user_id,
        channel=channel or "",
    )
    assert page is not None
    assert [message.id for message in page.messages] == [
        "user-message",
        "assistant-message",
    ]
    assert page.messages[-1].content[0].text == "hi"
    assert page.messages[-1].metadata is not None
    assert page.messages[-1].metadata["finished_at"] == (
        "2026-09-20T12:00:00+00:00"
    )
    row = store._conn.execute(  # pylint: disable=protected-access
        "SELECT finished_at FROM transcript_messages "
        "WHERE message_id = 'assistant-message'",
    ).fetchone()
    assert row["finished_at"] == "2026-09-20T12:00:00+00:00"
    assert request.request_context is not None
    assert (
        request.request_context[TRANSCRIPT_TURN_ID_CONTEXT_KEY]
        == "client:client-1"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_id",
    ["req_0123456789", "req_secret\nnot-a-public-id"],
)
async def test_provider_refusal_reopens_with_only_public_diagnostics(
    tmp_path,
    request_id,
):
    path = tmp_path / "refusal.db"
    store = TranscriptStore(path)
    recorder = TranscriptRecorder(
        store=store,
        request=_request(),
        harness="claude-agent",
    )
    try:
        await recorder.start()
        response = AgentResponse(
            status=RunStatus.Failed,
            metadata={"other": True},
            error={
                "code": "harness_provider_refusal",
                "message": "private upstream body",
                "reason": "reasoning_extraction",
                "request_id": request_id,
            },
        )
        await recorder.observe(response)
        assert response.metadata == {
            "other": True,
            "turn_id": "client:client-1",
            "harness": "claude-agent",
        }
    finally:
        store.close()
    store = TranscriptStore(path, create=False)
    try:
        page = store.get_page(
            session_id="session-1",
            user_id="user-1",
            channel="console",
        )
        metadata = page.messages[0].metadata
        position = metadata["qwenpaw_transcript_position"]
        assert position["harness"] == "claude-agent"
        state = metadata["qwenpaw_turn_state"]
        assert state["status"] == "failed"
        error = state["error"]
        assert error["reason"] == "reasoning_extraction"
        assert "private upstream body" not in str(error)
        if request_id == "req_0123456789":
            assert error["request_id"] == request_id
            assert request_id in error["message"]
        else:
            assert "request_id" not in error and "secret" not in str(error)
    finally:
        store.close()


@pytest.mark.asyncio
async def test_cancel_preserves_in_progress_reasoning_content(
    tmp_path: Path,
) -> None:
    store = TranscriptStore(tmp_path / "session.db")
    recorder = TranscriptRecorder(
        store=store,
        request=_request(),
    )
    reasoning = Message(
        id="reasoning-message",
        type=MessageType.REASONING,
        role=Role.ASSISTANT,
        content=[],
        status=RunStatus.InProgress,
    )
    materialized = reasoning.model_copy(
        update={
            "content": [TextContent(text="partial reasoning before stop")],
            "status": RunStatus.Cancelled,
        },
    )

    await recorder.start()
    await recorder.observe(reasoning)
    await recorder.observe(materialized)
    await recorder.observe(
        AgentResponse(
            output=[],
            status=RunStatus.Cancelled,
            completed_at="2026-09-21T01:22:33+00:00",
        ),
    )

    page = store.get_page(
        session_id="session-1",
        user_id="user-1",
        channel="console",
    )

    assert page is not None
    saved = page.messages[-1]
    assert saved.id == reasoning.id
    assert saved.content[0].text == "partial reasoning before stop"
    assert saved.status == RunStatus.Completed
    assert saved.metadata is not None
    assert saved.metadata["finished_at"] == "2026-09-21T01:22:33+00:00"
    store.close()


@pytest.mark.asyncio
async def test_records_only_materialized_message_snapshots() -> None:
    store = Mock(spec=TranscriptStore)
    recorder = TranscriptRecorder(
        store=store,
        request=_request(),
    )
    message = Message(
        id="assistant-message",
        role=Role.ASSISTANT,
        content=[],
        status=RunStatus.InProgress,
    )

    await recorder.start()
    await recorder.observe(message)
    await recorder.observe(
        message.model_copy(update={"status": RunStatus.Completed}),
    )
    await recorder.observe(
        TextContent(
            text="partial",
            delta=True,
            index=0,
            msg_id=message.id,
        ),
    )
    request_writes = store.upsert_message.call_count
    assert request_writes == 1

    materialized = message.model_copy(
        update={
            "content": [TextContent(text="partial")],
            "status": RunStatus.Cancelled,
        },
    )
    await recorder.observe(materialized)

    assert store.upsert_message.call_count == request_writes + 1
    assert store.upsert_message.call_args.kwargs["message"] is materialized
    assert not hasattr(recorder, "_snapshots")
    message_ref = weakref.ref(materialized)
    store.reset_mock()
    del materialized
    gc.collect()
    assert message_ref() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_write_failure_is_visible_without_false_terminal_state(
    cancelled: bool,
) -> None:
    store = Mock(spec=TranscriptStore)
    recorder = TranscriptRecorder(store=store, request=_request())
    if cancelled:
        entered = threading.Event()
        release = threading.Event()

        def fail_start(**_kwargs: object) -> None:
            entered.set()
            assert release.wait(timeout=2)
            raise OSError("disk unavailable")

        store.start_turn.side_effect = fail_start
        task = asyncio.create_task(recorder.start())
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        store.start_turn.side_effect = OSError("disk full")
        with pytest.raises(OSError, match="disk full"):
            await recorder.start()
        await recorder.observe(
            Message(
                role=Role.ASSISTANT,
                content=[TextContent(text="reply")],
            ),
        )
        store.upsert_message.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("with_prefix", [False, True])
@pytest.mark.parametrize(
    ("status", "expected_ids"),
    [
        (
            RunStatus.Completed,
            ["user-replacement", "assistant-replacement"],
        ),
        (
            RunStatus.Failed,
            ["user-original", "assistant-original", "user-replacement"],
        ),
    ],
)
async def test_regeneration_replaces_original_only_after_success(
    tmp_path: Path,
    status: RunStatus,
    expected_ids: list[str],
    with_prefix: bool,
) -> None:
    store = TranscriptStore(tmp_path / "session.db")
    store.start_turn(
        session_id="session-1",
        user_id="user-1",
        channel="console",
        turn_id="original",
    )
    original_messages = [
        Message(
            id="user-original",
            role=Role.USER,
            content=[TextContent(text="question")],
            metadata={QWENPAW_CLIENT_MESSAGE_ID_KEY: "client-original"},
        ).completed(),
        Message(
            id="assistant-original",
            role=Role.ASSISTANT,
            content=[TextContent(text="old")],
        ).completed(),
    ]
    if with_prefix:
        prefix = [
            Message(
                id=key,
                role=role,
                content=[TextContent(text=key)],
            ).completed()
            for key, role in (
                ("first", Role.USER),
                ("partial", Role.ASSISTANT),
                ("second", Role.USER),
            )
        ]
        original_messages = prefix + original_messages
        expected_ids = [m.id for m in prefix] + expected_ids
    for ordinal, message in enumerate(original_messages):
        store.upsert_message(
            session_id="session-1",
            turn_id="original",
            message=message,
            ordinal=ordinal,
        )
    store.finish_turn(
        session_id="session-1",
        turn_id="original",
        status="completed",
    )
    request = AgentRequest(
        session_id="session-1",
        user_id="user-1",
        channel="console",
        request_context={REGENERATE_FROM: "client-original"},
        input=[
            Message(
                id="user-replacement",
                role=Role.USER,
                content=[TextContent(text="question")],
                metadata={QWENPAW_CLIENT_MESSAGE_ID_KEY: "client-new"},
            ),
        ],
    )
    recorder = TranscriptRecorder(
        store=store,
        request=request,
        harness="codex",
    )
    assistant = Message(
        id="assistant-replacement",
        role=Role.ASSISTANT,
        content=[TextContent(text="new")],
    ).completed()

    await recorder.start()
    if status == RunStatus.Completed:
        store.write_runtime_state(
            session_id="session-1",
            user_id="user-1",
            channel="console",
            turn_id=recorder.turn_id,
            state={"agent": {"state": {"context": []}}},
        )
        await recorder.observe(assistant)
    await recorder.observe(AgentResponse(status=status))
    page = store.get_page(
        session_id="session-1",
        user_id="user-1",
        channel="console",
    )

    assert request.request_context is not None
    assert request.request_context[TRANSCRIPT_TURN_ID_CONTEXT_KEY].startswith(
        "regenerate:client-new:",
    )
    assert page is not None
    assert [message.id for message in page.messages] == expected_ids
    if status == RunStatus.Completed:
        for message in (assistant, page.messages[-1]):
            position = message.metadata["qwenpaw_transcript_position"]
            assert position["harness"] == "codex"
    if with_prefix and status == RunStatus.Completed:
        store.rebuild_projections()
        assert (
            store.get_user_message_page(
                session_id="session-1",
                user_id="user-1",
                channel="console",
            ).total
            == 3
        )
        child = TranscriptStore(tmp_path / "child.db")
        try:
            child.fork_completed_turn_from(
                source_path=store.path,
                source_session_id="session-1",
                source_chat_id="chat",
                turn_id=recorder.turn_id,
                target_session_id="child",
                target_user_id="user-1",
                target_channel="console",
            )
            fork = child.get_page(
                session_id="child",
                user_id="user-1",
                channel="console",
            )
            assert [m.id for m in fork.messages] == expected_ids
        finally:
            child.close()
    store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target, replaces",
    [("first", "first"), ("missing", None)],
)
async def test_a_recorder_without_a_harness_regenerates_as_it_always_did(
    tmp_path: Path,
    target: str,
    replaces: str | None,
) -> None:
    """Its target is any turn or none. A failed attempt commits its context."""
    store = TranscriptStore(tmp_path / "session.db")
    chat = dict(session_id="session-1", user_id="user-1", channel="dingtalk")
    for turn in ("first", "last"):
        asked = Message(id=turn, role=Role.USER, content=[]).completed()
        store.start_turn(**chat, turn_id=turn)
        store.upsert_message(
            session_id="session-1",
            turn_id=turn,
            message=asked,
            ordinal=0,
        )
        store.finish_turn(
            session_id="session-1",
            turn_id=turn,
            status="completed",
        )
    request = AgentRequest(
        **chat,
        request_context={REGENERATE_FROM: {"message_id": target}},
        input=[Message(role=Role.USER, content=[TextContent(text="again")])],
    )
    recorder = TranscriptRecorder(store=store, request=request)
    await recorder.start()
    row = store._conn.execute(  # pylint: disable=protected-access
        "SELECT replaces_turn_id FROM transcript_turns WHERE turn_id = ?",
        (request.request_context[TRANSCRIPT_TURN_ID_CONTEXT_KEY],),
    ).fetchone()
    assert row[0] == replaces
    staged = {"agent": {"state": {"context": []}}}
    request.request_context[TURN_COMMIT_KEY]["runtime"] = {"state": staged}
    await recorder.finish("failed")
    assert store.read_runtime_state(**chat).state == staged
    store.close()


@pytest.mark.parametrize(
    "reset",
    ["8:30pm (Asia/Singapore)", "private body", 42],
)
def test_quota_only_exposes_a_valid_reset_time(reset):
    error = TranscriptRecorder._normalized_error(
        {
            "code": "harness_provider_quota",
            "reset_at": reset,
            "message": "private body",
        },
    )
    assert error["code"] == "harness_provider_quota"
    assert "private body" not in str(error)
    if reset == "8:30pm (Asia/Singapore)":
        assert error["reset_at"] == reset
        assert reset in error["message"]
    else:
        assert "reset_at" not in error
