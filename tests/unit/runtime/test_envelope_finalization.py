# -*- coding: utf-8 -*-
"""Terminal materialization tests for the native runtime envelope."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, AsyncGenerator

import httpx
import pytest
from agentscope.event import EventType

from qwenpaw.exceptions import StreamIdleTimeoutError
from qwenpaw.hooks.error.error_hook import ErrorNormalizeHook
from qwenpaw.runtime.envelope import Envelope
from qwenpaw.schemas import (
    Message,
    MessageType,
    RunStatus,
)


async def _collect(stream: AsyncGenerator[Any, None]) -> list[Any]:
    return [item async for item in stream]


def _event(event_type: EventType, **kwargs: Any) -> SimpleNamespace:
    return SimpleNamespace(type=event_type.value, metadata=None, **kwargs)


@pytest.mark.asyncio
async def test_cancel_materializes_open_reasoning_before_response() -> None:
    envelope = Envelope(session_id="session-1")
    await _collect(
        envelope.translate_event(
            _event(
                EventType.THINKING_BLOCK_DELTA,
                block_id="reasoning-1",
                delta="partial reasoning",
            ),
        ),
    )

    finalized = await _collect(envelope.cancel_envelope())

    reasoning = next(
        item
        for item in finalized
        if isinstance(item, Message) and item.type == MessageType.REASONING
    )
    assert reasoning.status == RunStatus.Cancelled
    assert reasoning.content[0].text == "partial reasoning"
    assert finalized.index(reasoning) < len(finalized) - 1
    assert finalized[-1].status == RunStatus.Cancelled


@pytest.mark.asyncio
async def test_error_materializes_open_tool_call_and_output() -> None:
    envelope = Envelope(session_id="session-1", run_id="run-a")
    events = [
        _event(
            EventType.TOOL_CALL_START,
            tool_call_id="tool-1",
            tool_call_name="shell",
        ),
        _event(
            EventType.TOOL_CALL_DELTA,
            tool_call_id="tool-1",
            delta='{"command":"pytest',
        ),
        _event(
            EventType.TOOL_RESULT_START,
            tool_call_id="tool-1",
            tool_call_name="shell",
        ),
        _event(
            EventType.TOOL_RESULT_TEXT_DELTA,
            tool_call_id="tool-1",
            delta="1 passed",
        ),
    ]
    for event in events:
        await _collect(envelope.translate_event(event))

    finalized = await _collect(
        envelope.error_envelope("provider failed", "provider_error"),
    )

    messages = [item for item in finalized if isinstance(item, Message)]
    assert [message.type for message in messages] == [
        MessageType.PLUGIN_CALL,
        MessageType.PLUGIN_CALL_OUTPUT,
    ]
    assert all(message.status == RunStatus.Failed for message in messages)
    assert messages[0].content[0].data["arguments"] == ('{"command":"pytest')
    assert all(m.content[0].data["run_id"] == "run-a" for m in messages)
    assert messages[1].content[0].data["output"] == "1 passed"
    assert finalized[-1].status == RunStatus.Failed


@pytest.mark.parametrize(
    ("error", "code", "message_parts"),
    [
        pytest.param(
            StreamIdleTimeoutError(
                "unit:stream-model",
                30,
                "QWENPAW_LLM_STREAM_IDLE_TIMEOUT",
                cleanup_deferred=True,
            ),
            "MODEL_TIMEOUT",
            ("unit:stream-model", "30s", "QWENPAW_LLM_STREAM_IDLE_TIMEOUT"),
            id="watchdog",
        ),
        pytest.param(
            httpx.RemoteProtocolError("incomplete chunked read"),
            "MODEL_STREAM_INTERRUPTED",
            ("stream-model", "ended early"),
            id="disconnect",
        ),
    ],
)
async def test_model_stream_failure_preserves_partial_text_and_error_code(
    error,
    code,
    message_parts,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "qwenpaw.app.chats.query_error_dump.write_query_error_dump",
        lambda *_: None,
    )
    context = SimpleNamespace(
        error=error,
        request=None,
        agent=SimpleNamespace(model=SimpleNamespace(model="stream-model")),
        extras={},
    )
    await ErrorNormalizeHook().run(context)  # type: ignore[arg-type]
    envelope = Envelope(session_id="session-1")
    await _collect(
        envelope.translate_event(
            _event(
                EventType.TEXT_BLOCK_DELTA,
                block_id="text-1",
                delta="partial reply",
            ),
        ),
    )

    finalized = await _collect(
        envelope.error_envelope(
            context.extras["_error_text"],
            context.extras["_error_code"],
        ),
    )

    response = finalized[-1]
    assert response.status == RunStatus.Failed
    assert response.error["code"] == code
    assert all(part in response.error["message"] for part in message_parts)
    assert response.output[-1].content[0].text == "partial reply"


@pytest.mark.asyncio
async def test_steer_boundary_preserves_old_text_and_starts_new_message():
    from qwenpaw.schemas import TextContent

    envelope = Envelope(session_id="s")
    envelope.input_anchor = "u1"
    for event in (
        _event(EventType.TEXT_BLOCK_DELTA, block_id="b1", delta="before"),
        _event(EventType.TEXT_BLOCK_END, block_id="b1"),
    ):
        await _collect(envelope.translate_event(event))
    boundary = await _collect(envelope.close_input_segment())
    old = boundary[0]
    steer = Message(
        id="s1",
        role="user",
        content=[TextContent(text="change")],
    ).completed()
    envelope.publish_input_boundary("hint", boundary)
    envelope.publish_steer("hint", steer)
    assert await _collect(
        envelope.translate_event(
            _event(EventType.HINT_BLOCK, block_id="hint"),
        ),
    ) == [old, steer]
    for event in (
        _event(EventType.TEXT_BLOCK_DELTA, block_id="b2", delta="after"),
        _event(EventType.TEXT_BLOCK_END, block_id="b2"),
    ):
        await _collect(envelope.translate_event(event))
    terminal = (await _collect(envelope.finalize()))[-1]
    assert [m.content[0].text for m in terminal.output] == [
        "before",
        "change",
        "after",
    ]
    assert terminal.final_answer is terminal.output[2]
    # A serialized transcript cannot authorize external delivery on replay.
    replay = type(terminal).model_validate_json(terminal.model_dump_json())
    assert replay.final_answer is None
    assert terminal.output[0].id == old.id
    assert terminal.output[2].id != old.id
    assert terminal.output[0].metadata["after_user_message_id"] == "u1"
    assert terminal.output[2].metadata["after_user_message_id"] == "s1"
    assert old.metadata["segment_end"] == "steering"
    assert "segment_end" not in terminal.output[2].metadata
