# -*- coding: utf-8 -*-
"""Terminal materialization tests for the native runtime envelope."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, AsyncGenerator

import pytest
from agentscope.event import (
    EventType,
    ModelCallEndEvent,
    ModelCallStartEvent,
    ToolCallDeltaEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
    ToolResultEndEvent,
    ToolResultStartEvent,
)

from qwenpaw.agents.react_agent import _defer_tool_call_ends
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


REPLY = {"reply_id": "reply"}
MODEL_START = ModelCallStartEvent(model_name="model", **REPLY)
MODEL_END = ModelCallEndEvent(input_tokens=0, output_tokens=0, **REPLY)
CALL, OUTPUT = MessageType.PLUGIN_CALL, MessageType.PLUGIN_CALL_OUTPUT


def _arguments(call_id: str, fragment: str) -> list[Any]:
    """What the SDK emits for a chunk with arguments of one call."""
    return [
        ToolCallStartEvent(tool_call_id=call_id, tool_call_name="w", **REPLY),
        ToolCallDeltaEvent(tool_call_id=call_id, delta=fragment, **REPLY),
    ]


def _end(call_id: str) -> ToolCallEndEvent:
    return ToolCallEndEvent(tool_call_id=call_id, **REPLY)


async def _sample(envelope: Envelope, events: list[Any]) -> list[str]:
    """Pass a model call on as the agent does. Return what it completed."""

    async def stream():
        for event in events:
            yield event

    return [
        output.id
        async for event in _defer_tool_call_ends(stream())
        async for output in envelope.translate_event(event)
        if isinstance(output, Message) and output.status == RunStatus.Completed
    ]


def _calls(messages: list[Message]) -> list[tuple[Any, ...]]:
    return [
        (m.type, m.status, m.content[0].data.get("arguments"))
        for m in messages
    ]


# A middleware exchange: its call has run, so its result follows at once.
EXCHANGE = [
    *_arguments("p", "{}"),
    _end("p"),
    ToolResultStartEvent(tool_call_id="p", tool_call_name="w", **REPLY),
    ToolResultEndEvent(tool_call_id="p", state="success", **REPLY),
]
MODEL_CALLS = {
    # The second call starts before the first has all of its arguments.
    "interleaved": [
        MODEL_START,
        *_arguments("a", "{"),
        *_arguments("b", "{}"),
        _end("a"),
        *_arguments("a", "}"),
        _end("b"),
        _end("a"),
        MODEL_END,
    ],
    "exchange-in-call": [
        MODEL_START,
        *EXCHANGE,
        *_arguments("a", "{}"),
        _end("a"),
        MODEL_END,
    ],
    "exchange-before-call": [
        *EXCHANGE,
        MODEL_START,
        *_arguments("a", "{}"),
        _end("a"),
        MODEL_END,
    ],
}


@pytest.mark.parametrize("shape", MODEL_CALLS)
async def test_a_completed_model_call_delivers_each_tool_call_once(shape):
    envelope = Envelope(session_id="s")
    completed = await _sample(envelope, MODEL_CALLS[shape])
    output = envelope.response.output
    assert completed == [m.id for m in output]
    done = RunStatus.Completed
    if shape == "interleaved":
        assert _calls(output) == [(CALL, done, "{}"), (CALL, done, "{}")]
    else:
        assert _calls(output) == [
            (CALL, done, "{}"),
            (OUTPUT, done, None),
            (CALL, done, "{}"),
        ]


@pytest.mark.parametrize("stopped", [False, True], ids=["follow-up", "stop"])
async def test_an_unfinished_model_call_completes_no_tool_call(stopped):
    envelope = Envelope(session_id="s")
    # The arguments of the first call ended when the second began.
    events = [
        MODEL_START,
        *_arguments("a", "{}"),
        *_arguments("b", '{"x":'),
        _end("a"),
    ]
    assert not await _sample(envelope, events)
    if stopped:
        closed = await _collect(envelope.cancel_envelope())
    else:
        closed = await _collect(envelope.close_input_segment(preempted=True))
    calls = [m for m in closed if isinstance(m, Message)]
    assert [m.status for m in calls] == [RunStatus.Cancelled] * 2
    if stopped:
        # A stop keeps what the user saw of calls that did not run.
        assert [m.content[0].data["arguments"] for m in calls] == [
            "{}",
            '{"x":',
        ]
        assert all("segment_end" not in (m.metadata or {}) for m in calls)
        return
    assert all(
        m.metadata["segment_end"] == "preempted" and not m.content
        for m in calls
    )
    assert not (await _collect(envelope.finalize()))[-1].output


@pytest.mark.parametrize("published", [True, False])
async def test_a_follow_up_retires_only_what_its_model_call_left_open(
    published,
):
    envelope = Envelope(session_id="s")

    def text(block, value, then=()):
        delta = _event(EventType.TEXT_BLOCK_DELTA, block_id=block, delta=value)
        return [delta, *then, _event(EventType.TEXT_BLOCK_END, block_id=block)]

    thinking = _event(EventType.THINKING_BLOCK_DELTA, block_id="t", delta="?")
    # A tool call makes the text before it public.
    public = [*text("b2", "public"), *_arguments("a", "{")]
    for event in (
        # An earlier step left its text open. The model has it already.
        *text("b1", "earlier"),
        MODEL_END,
        MODEL_START,
        *(public if published else []),
        # This text ends, but only after the thinking that follows began.
        *text("b3", "draft", then=[thinking]),
    ):
        await _collect(envelope.translate_event(event))
    closed = await _collect(envelope.close_input_segment(preempted=True))

    assert envelope.take_published_text() == (["public"] if published else [])
    assert envelope.take_published_text() == []
    retired = [m for m in closed if m.status == RunStatus.Cancelled]
    assert all(
        m.metadata["segment_end"] == "preempted" and not m.content
        for m in retired
    )
    assert {m.type for m in retired} == {
        MessageType.REASONING,
        *([MessageType.MESSAGE, CALL] if published else []),
    }
    terminal = (await _collect(envelope.finalize()))[-1]
    assert [
        (m.status, [part.text for part in m.content]) for m in terminal.output
    ] == [
        (
            RunStatus.Completed,
            ["earlier", "public"] if published else ["earlier"],
        ),
    ]
