# -*- coding: utf-8 -*-
"""Completed-message FIFO against the real durable transcript writer."""

import asyncio
import json
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest

from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.app.replay_persistence import ReplayEvent, replay_receipt
from qwenpaw.app.replay_snapshot import ReplayPrefix, materialize_replay
from qwenpaw.app.replay_store import ReplayStore
from qwenpaw.app.sessions import SessionRegistry
from qwenpaw.app.sessions.runtime import RunRequest
from qwenpaw.runtime.envelope import Envelope
from qwenpaw.schemas import AgentRequest, Message, RunStatus, TextContent


def wire(value: dict) -> str:
    return f"data: {json.dumps(value)}\n\n"


def response(status: str = "in_progress") -> str:
    return wire(
        {
            "id": "response",
            "object": "response",
            "status": status,
            "output": [],
        },
    )


def message(index: int, *, completed: bool = True) -> Message:
    return Message(
        id=f"message-{index}",
        role="assistant",
        object="message",
        content=[TextContent(text=f"answer-{index}")] if completed else [],
        status=RunStatus.Completed if completed else RunStatus.InProgress,
        sequence_number=100 + index if completed else index + 1,
    )


async def record(recorder, replay, value) -> str:
    await recorder.observe(value)
    event = f"data: {value.model_dump_json()}\n\n"
    replay.append(event, replay_receipt.get())
    return event


def setup(tmp_path: Path):
    store = TranscriptStore(tmp_path / "session.db")
    recorder = TranscriptRecorder(
        store=store,
        request=AgentRequest(
            session_id="session",
            user_id="user",
            channel="console",
        ),
    )
    replay = ReplayStore()
    replay.append(response())
    return store, recorder, replay


@pytest.mark.asyncio
async def test_fifo_restores_evicted_messages_in_creation_order(tmp_path):
    store, recorder, replay = setup(tmp_path)
    try:
        await recorder.start()
        for index in range(12):
            await record(recorder, replay, message(index, completed=False))
        # Completion order differs from creation order, as with tools.
        for position, index in enumerate(reversed(range(12))):
            item = message(index)
            if position == 0:
                # This completed message will be read back from disk.
                item.content[0].text += "\n⟦ checkpoint ⟧"
            item.sequence_number = 100 + position
            await record(recorder, replay, item)
        prefix = replay.capture()
        assert isinstance(prefix, ReplayPrefix)
        assert len(prefix.messages) == 5
        events = [event async for event in prefix]
        output = json.loads(materialize_replay(events)[0][6:])["output"]
        assert [item["id"] for item in output] == [
            f"message-{index}" for index in range(12)
        ]
        assert [item["content"][0]["text"] for item in output] == [
            f"answer-{index}" for index in range(12)
        ]
        sizes = []
        for index in range(12, 112):
            await record(recorder, replay, message(index))
            if index >= 22:
                sizes.append(replay.approx_bytes())
        assert max(sizes) - min(sizes) < 1000
        full_terminal = wire(
            {
                "id": "response",
                "object": "response",
                "status": "completed",
                "output": [
                    message(index).model_dump() for index in range(112)
                ],
            },
        )
        replay.append(ReplayEvent(full_terminal, response("completed")))
        prefix = replay.capture()
        assert len(prefix.messages) == 5
        assert prefix.header["status"] == "completed"
        assert replay.approx_bytes() < 12_000
        events = [event async for event in prefix]
        assert (
            len(json.loads(materialize_replay(events)[0][6:])["output"]) == 112
        )
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["write", "pre-message"])
async def test_failed_persistence_never_authorizes_fifo_completion(
    tmp_path,
    failure,
):
    store, recorder, replay = setup(tmp_path)
    try:
        await recorder.start()
        if failure == "write":
            for index in range(8):
                await record(
                    recorder,
                    replay,
                    message(index, completed=False),
                )
            with patch.object(store, "upsert_message", side_effect=OSError):
                with pytest.raises(OSError):
                    await record(recorder, replay, message(0))
            receipt = replay_receipt.get()
            assert receipt is not None and not receipt.committed
            assert not replay.has_evicted
            output = json.loads(list(replay.replay())[0][6:])["output"]
            assert len(output) == 8
        else:
            for index in range(5):
                await record(recorder, replay, message(index))
            await record(recorder, replay, message(5, completed=False))
            await recorder.observe(message(5))
            replay.append(
                wire(
                    {
                        "object": "content",
                        "msg_id": "message-5",
                        "type": "text",
                        "delta": True,
                        "text": "partial",
                    },
                ),
                replay_receipt.get(),
            )
            assert not replay.has_evicted
            replay.append(
                f"data: {message(5).model_dump_json()}\n\n",
                replay_receipt.get(),
            )
            assert replay.has_evicted
            prefix = replay.capture()
            events = [event async for event in prefix]
            output = json.loads(materialize_replay(events)[0][6:])["output"]
            assert len(output) == 6
            assert output[-1]["content"][0]["text"] == "answer-5"
    finally:
        store.close()


@pytest.mark.asyncio
async def test_subscription_boundary_excludes_future_db_completions(tmp_path):
    store, recorder, _ = setup(tmp_path)
    sessions = SessionRegistry()
    ready = asyncio.Event()
    release = asyncio.Event()

    async def stream(_):
        await recorder.start()
        yield response()
        for index in range(8):
            item = message(index)
            await recorder.observe(item)
            yield f"data: {item.model_dump_json()}\n\n"
        ready.set()
        await release.wait()
        item = message(8)
        await recorder.observe(item)
        yield f"data: {item.model_dump_json()}\n\n"

    try:
        sessions.start_if_idle(
            "chat",
            RunRequest(None, stream, owner=object()),
        )
        await asyncio.wait_for(ready.wait(), 5)
        prefix, queue = await sessions.attach_materialized("chat")
        release.set()
        event = await asyncio.wait_for(queue.get(), 5)
        assert json.loads(event[6:])["id"] == "message-8"
        assert await asyncio.wait_for(queue.get(), 5) is None
        events = [item async for item in prefix]
        output = json.loads(materialize_replay(events)[0][6:])["output"]
        assert [item["id"] for item in output] == [
            f"message-{index}" for index in range(8)
        ]
    finally:
        release.set()
        await sessions.wait_all_done(timeout=5)
        store.close()


@pytest.mark.asyncio
async def test_reconnect_restores_completed_fifo(tmp_path):
    store, recorder, _ = setup(tmp_path)
    sessions = SessionRegistry()

    async def stream(_):
        await recorder.start()
        yield response()
        for index in range(9):
            item = message(index)
            await recorder.observe(item)
            yield f"data: {item.model_dump_json()}\n\n"

    try:
        sessions.start_if_idle(
            "chat",
            RunRequest(None, stream, owner=object()),
        )
        await sessions.wait_all_done(timeout=5)
        prefix, queue = await sessions.attach_materialized("chat")
        events = [item async for item in queue.events(prefix)]
        output = json.loads(materialize_replay(events)[0][6:])["output"]
        assert len(output) == 9
        assert json.loads(events[-1][6:]) == {"type": "replay_end"}
    finally:
        store.close()


def test_unfinished_overflow_is_explicit_and_releases_state():
    replay = ReplayStore(max_bytes=1024)
    replay.append(response())
    replay.append(wire(message(0, completed=False).model_dump()))
    replay.append(
        wire(
            {
                "object": "content",
                "msg_id": "message-0",
                "type": "text",
                "delta": True,
                "text": "x" * 2048,
                "index": 0,
            },
        ),
    )
    assert replay.recovery_unavailable
    assert replay.requires_resync
    assert replay.approx_bytes() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [RunStatus.Cancelled, RunStatus.Failed])
async def test_terminal_partial_messages_survive_fifo(tmp_path, status):
    store, recorder, replay = setup(tmp_path)
    try:
        await recorder.start()
        for index in range(9):
            item = message(index)
            item.status = status
            if index == 0:
                item.content[0].text += "\n⟦ interrupted checkpoint"
            await record(recorder, replay, item)
        prefix = replay.capture()
        events = [event async for event in prefix]
        output = json.loads(materialize_replay(events)[0][6:])["output"]
        assert len(output) == 9
        assert output[0]["content"][0]["text"] == "answer-0"
        assert all(item["status"] == status for item in output)
    finally:
        store.close()


@pytest.mark.asyncio
async def test_bound_turn_metadata_still_enables_fifo(tmp_path):
    """The real first event must materialize despite its turn metadata."""
    store, recorder, _ = setup(tmp_path)
    replay = ReplayStore(max_bytes=64 * 1024)
    envelope = Envelope(session_id=str(uuid4()))
    envelope.bind_turn(f"turn:{uuid4()}", str(uuid4()))
    try:
        await recorder.start()
        async for event in envelope.emit_response_created():
            sse = f"data: {event.model_dump_json()}\n\n"
            # Guards the premise: the marker sits past the old window.
            assert '"response"' not in sse[:256]
            replay.append(sse)
        assert replay.is_materialized
        for index in range(40):
            item = message(index)
            item.content = [TextContent(text=f"{index}:" + "x" * 4096)]
            await record(recorder, replay, item)
        assert not replay.requires_resync
        assert replay.has_evicted
        events = [event async for event in replay.capture()]
        output = json.loads(materialize_replay(events)[0][6:])["output"]
        assert [item["id"] for item in output] == [
            f"message-{index}" for index in range(40)
        ]
    finally:
        store.close()
