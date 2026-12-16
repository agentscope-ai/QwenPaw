# -*- coding: utf-8 -*-
"""Tests for AgentScope event metadata in real-time envelopes."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, AsyncGenerator

import pytest
from agentscope.event import EventType
from agentscope.message import Msg

from qwenpaw.app.chats.utils import agentscope_msg_to_message
from qwenpaw.runtime.envelope import Envelope, _propagate_event_metadata
from qwenpaw.runtime.reply_cycle import ReplyCycleContext
from qwenpaw.schemas import ContentType, MessageType, RunStatus, TextContent


@pytest.mark.asyncio
@pytest.mark.parametrize("run_id", ["", "run-1", "run-2"])
async def test_stream_and_restored_history_share_producer_item_ids(run_id):
    cycle = ReplyCycleContext(run_id, "input") if run_id else None
    envelope = Envelope(reply_cycle_context=cycle)
    blocks = []
    streamed = []

    async def emit(event_type, **fields):
        streamed.extend(
            await _translate(envelope, _event(event_type, **fields))
        )

    # Adjacent reasoning blocks and explicitly repeated tools stay distinct.
    for block_id in ("think-1", "think-2"):
        blocks.append({"type": "thinking", "id": block_id, "thinking": "plan"})
        await emit(EventType.THINKING_BLOCK_START, block_id=block_id)
        await emit(
            EventType.THINKING_BLOCK_DELTA, block_id=block_id, delta="plan"
        )
        await emit(EventType.THINKING_BLOCK_END, block_id=block_id)
    for call_id in ("call-1", "call-2"):
        blocks.extend(
            [
                {
                    "type": "tool_call",
                    "id": call_id,
                    "name": "write_file",
                    "input": "{}",
                },
                {
                    "type": "tool_result",
                    "id": call_id,
                    "name": "write_file",
                    "output": "ok",
                },
            ]
        )
        await emit(
            EventType.TOOL_CALL_START,
            tool_call_id=call_id,
            tool_call_name="write_file",
        )
        await emit(EventType.TOOL_CALL_DELTA, tool_call_id=call_id, delta="{}")
        await emit(EventType.TOOL_CALL_END, tool_call_id=call_id)
        await emit(
            EventType.TOOL_RESULT_START,
            tool_call_id=call_id,
            tool_call_name="write_file",
        )
        await emit(
            EventType.TOOL_RESULT_TEXT_DELTA, tool_call_id=call_id, delta="ok"
        )
        await emit(EventType.TOOL_RESULT_END, tool_call_id=call_id)
    for block_id in ("text-1", "text-2"):
        blocks.append({"type": "text", "id": block_id, "text": "done"})
        await emit(EventType.TEXT_BLOCK_START, block_id=block_id)
        await emit(EventType.TEXT_BLOCK_DELTA, block_id=block_id, delta="done")
        await emit(EventType.TEXT_BLOCK_END, block_id=block_id)
    streamed.extend(await _dump(envelope.finalize()))
    saved = Msg(
        name="assistant",
        role="assistant",
        content=blocks,
        metadata={"run_id": run_id} if run_id else {},
    )
    restored = agentscope_msg_to_message(
        Msg.from_dict(saved.model_dump(mode="json"))
    )
    live = streamed[-1]["output"]
    ids = [item["id"] for item in live]
    assert ids == [item.id for item in restored]
    assert len(set(ids)) == 8
    assert {
        item["msg_id"] for item in streamed if item.get("object") == "content"
    } <= set(ids)
    assert [
        item["id"] for item in streamed if item.get("object") == "message"
    ] == [identity for identity in ids for _ in range(2)]


class _SyntheticEnvelope(Envelope):
    """Envelope with one output for testing metadata propagation."""

    @_propagate_event_metadata
    async def translate_event(
        self,
        event: Any,
    ) -> AsyncGenerator[Any, None]:
        del event
        output = TextContent(
            type=ContentType.TEXT,
            text="synthetic",
            delta=True,
            index=0,
        )
        yield self._tag_seq(output)


def _event(event_type: EventType, **fields: Any) -> SimpleNamespace:
    metadata = fields.pop("metadata", {"event": event_type.value})
    return SimpleNamespace(
        type=event_type.value,
        metadata=metadata,
        **fields,
    )


async def _dump(
    stream: AsyncGenerator[Any, None],
) -> list[dict[str, Any]]:
    """Dump each yielded object immediately, as the SSE consumer does."""
    return [item.model_dump(mode="python") async for item in stream]


async def _translate(
    envelope: Envelope,
    event: SimpleNamespace,
) -> list[dict[str, Any]]:
    return await _dump(envelope.translate_event(event))


def _assert_no_metadata(value: Any) -> None:
    if isinstance(value, dict):
        assert not value.get("metadata")
        for nested in value.values():
            _assert_no_metadata(nested)
    elif isinstance(value, list):
        for nested in value:
            _assert_no_metadata(nested)


@pytest.mark.asyncio
async def test_event_metadata_decorator_applies_to_outputs_by_default():
    envelope = _SyntheticEnvelope()
    event = _event(
        EventType.TEXT_BLOCK_DELTA,
        metadata={"route": "node-a"},
    )

    [payload] = await _translate(envelope, event)

    assert payload["sequence_number"] == 1
    assert payload["metadata"] == {"route": "node-a"}


@pytest.mark.asyncio
async def test_metadata_is_added_to_existing_stream_outputs():
    cases = [
        (
            [
                _event(EventType.TEXT_BLOCK_START, block_id="text"),
                _event(
                    EventType.TEXT_BLOCK_DELTA,
                    block_id="text",
                    delta="hello",
                ),
                _event(EventType.TEXT_BLOCK_END, block_id="text"),
            ],
            [1, 1, 1],
        ),
        (
            [
                _event(EventType.THINKING_BLOCK_START, block_id="thinking"),
                _event(
                    EventType.THINKING_BLOCK_DELTA,
                    block_id="thinking",
                    delta="considering",
                ),
                _event(EventType.THINKING_BLOCK_END, block_id="thinking"),
            ],
            [1, 1, 2],
        ),
        (
            [
                _event(
                    EventType.TOOL_CALL_START,
                    tool_call_id="call",
                    tool_call_name="lookup",
                ),
                _event(
                    EventType.TOOL_CALL_DELTA,
                    tool_call_id="call",
                    delta='{"q":"hello"}',
                ),
                _event(EventType.TOOL_CALL_END, tool_call_id="call"),
            ],
            [2, 1, 2],
        ),
        (
            [
                _event(
                    EventType.TOOL_RESULT_START,
                    tool_call_id="result",
                    tool_call_name="lookup",
                ),
                _event(
                    EventType.TOOL_RESULT_TEXT_DELTA,
                    tool_call_id="result",
                    delta="done",
                ),
                _event(
                    EventType.TOOL_RESULT_DATA_DELTA,
                    tool_call_id="result",
                    block_id="image",
                    media_type="image/png",
                    data="YWJj",
                    url=None,
                ),
                _event(
                    EventType.TOOL_RESULT_END,
                    tool_call_id="result",
                    state="success",
                ),
            ],
            # The first data block emits once to preserve content order;
            # later fragments remain subject to the snapshot gate.
            [2, 1, 1, 2],
        ),
        (
            [
                _event(
                    EventType.DATA_BLOCK_START,
                    block_id="data",
                    media_type="image/png",
                ),
                _event(
                    EventType.DATA_BLOCK_DELTA,
                    block_id="data",
                    data="YWJj",
                ),
                _event(EventType.DATA_BLOCK_END, block_id="data"),
            ],
            [1, 0, 1],
        ),
    ]

    for events, expected_counts in cases:
        envelope = Envelope()
        for event, expected_count in zip(events, expected_counts):
            payloads = await _translate(envelope, event)
            assert len(payloads) == expected_count
            assert all(
                payload["metadata"] == event.metadata for payload in payloads
            )


@pytest.mark.asyncio
async def test_emitted_tool_result_delta_still_carries_metadata():
    """A snapshot the byte gate lets through keeps its event metadata.

    Small tool result deltas are now suppressed, so the data delta that
    used to emit unconditionally has to cross the threshold to be seen.
    """
    envelope = Envelope()
    for event in (
        _event(
            EventType.TOOL_RESULT_START,
            tool_call_id="result",
            tool_call_name="lookup",
        ),
        _event(
            EventType.TOOL_RESULT_TEXT_DELTA,
            tool_call_id="result",
            delta="done",
        ),
    ):
        await _translate(envelope, event)

    data_event = _event(
        EventType.TOOL_RESULT_DATA_DELTA,
        tool_call_id="result",
        block_id="image",
        media_type="image/png",
        data="YWJj" * 512,
        url=None,
    )
    payloads = await _translate(envelope, data_event)

    assert len(payloads) == 1
    assert payloads[0]["metadata"] == data_event.metadata


@pytest.mark.asyncio
async def test_tool_metadata_is_scoped_to_its_own_outputs():
    envelope = Envelope()
    text_metadata = {"route": "text"}
    for event in (
        _event(
            EventType.TEXT_BLOCK_START,
            metadata=text_metadata,
            block_id="text",
        ),
        _event(
            EventType.TEXT_BLOCK_DELTA,
            metadata=text_metadata,
            block_id="text",
            delta="before tool",
        ),
        _event(
            EventType.TEXT_BLOCK_END,
            metadata=text_metadata,
            block_id="text",
        ),
    ):
        await _translate(envelope, event)

    tool_metadata = {"route": "call-a"}
    payloads = await _translate(
        envelope,
        _event(
            EventType.TOOL_CALL_START,
            metadata=tool_metadata,
            tool_call_id="call-a",
            tool_call_name="lookup",
        ),
    )

    # The first payload finalizes the preceding text message and is not
    # produced by the tool call itself.
    assert len(payloads) == 3
    assert payloads[0]["type"] == MessageType.MESSAGE
    assert payloads[0]["metadata"] is None
    assert all(
        payload["metadata"] == tool_metadata for payload in payloads[1:]
    )

    await _translate(
        envelope,
        _event(
            EventType.TOOL_CALL_START,
            metadata={"route": "call-b"},
            tool_call_id="call-b",
            tool_call_name="lookup",
        ),
    )
    for call_id in ("call-b", "call-a"):
        metadata = {"route": call_id}
        [payload] = await _translate(
            envelope,
            _event(
                EventType.TOOL_CALL_DELTA,
                metadata=metadata,
                tool_call_id=call_id,
                delta=call_id,
            ),
        )
        assert payload["metadata"] == metadata
        assert payload["data"] == {"arguments": call_id}


@pytest.mark.asyncio
async def test_metadata_cannot_override_host_fields():
    reserved = {
        "object": "plugin-object",
        "status": "failed",
        "sequence_number": 999,
        "msg_id": "plugin-message",
        "id": "plugin-id",
        "type": "plugin-type",
    }
    message, content = await _translate(
        Envelope(),
        _event(
            EventType.TOOL_CALL_START,
            metadata=reserved,
            tool_call_id="call",
            tool_call_name="lookup",
        ),
    )

    assert message["metadata"] == reserved
    assert message["object"] == "message"
    assert message["status"] == RunStatus.InProgress
    assert message["sequence_number"] == 1
    assert message["id"] != "plugin-id"
    assert message["type"] == MessageType.PLUGIN_CALL

    assert content["metadata"] == reserved
    assert content["object"] == "content"
    assert content["sequence_number"] == 2
    assert content["msg_id"] == message["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("finalizer", ["normal", "cancel", "error"])
async def test_finalize_does_not_promote_event_metadata(finalizer):
    envelope = Envelope()
    metadata = {"temporary_route": "node"}
    await _translate(
        envelope,
        _event(
            EventType.TEXT_BLOCK_DELTA,
            metadata=metadata,
            block_id="text",
            delta="partial",
        ),
    )

    if finalizer == "normal":
        payloads = await _dump(envelope.finalize())
    elif finalizer == "cancel":
        payloads = await _dump(envelope.cancel_envelope())
    else:
        payloads = await _dump(
            envelope.error_envelope("failed", "test_error"),
        )

    _assert_no_metadata(payloads)


@pytest.mark.asyncio
async def test_empty_metadata_keeps_existing_content_shape():
    envelope = Envelope()
    [message, delta] = await _translate(
        envelope,
        _event(
            EventType.TEXT_BLOCK_DELTA,
            metadata={},
            block_id="text",
            delta="hello",
        ),
    )

    assert message["metadata"] is None
    assert "metadata" not in delta


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (f"selected", f"has_marker"),
    [
        ({f"finish_reason": f"stop", f"truncated": False}, True),
        ({f"finish_reason": f"length", f"truncated": True}, True),
        (None, True),
        (None, False),
    ],
)
async def test_reply_completion_preserves_usage_and_unrelated_metadata(
    selected,
    has_marker,
):
    """Only an explicit reply marker overrides the last model's reason."""
    envelope = Envelope()
    key = f"qwenpaw_model_completion"
    previous = {f"finish_reason": f"length", f"truncated": True}
    envelope.response.metadata = {f"custom": f"keep"}
    await _translate(
        envelope,
        _event(
            EventType.MODEL_CALL_END,
            metadata={key: previous},
            input_tokens=17,
            output_tokens=9,
        ),
    )
    await _translate(
        envelope,
        _event(
            EventType.REPLY_END,
            metadata={key: selected} if has_marker else {},
        ),
    )

    final = (await _dump(envelope.finalize()))[-1]
    expected = selected if has_marker else previous
    assert final[f"metadata"].get(key) == expected
    if has_marker and selected is None:
        assert key not in final[f"metadata"]
    assert final[f"metadata"][f"custom"] == f"keep"
    assert final[f"usage"] == {f"input_tokens": 17, f"output_tokens": 9}


@pytest.mark.asyncio
async def test_reply_id_is_preserved_as_timeline_group_metadata():
    envelope = Envelope()
    for event in (
        _event(
            EventType.TEXT_BLOCK_START,
            metadata={},
            reply_id="reply-stable",
            block_id="text",
        ),
        _event(
            EventType.TEXT_BLOCK_DELTA,
            metadata={},
            reply_id="reply-stable",
            block_id="text",
            delta="hello",
        ),
        _event(
            EventType.TEXT_BLOCK_END,
            metadata={},
            reply_id="reply-stable",
            block_id="text",
        ),
    ):
        payloads = await _translate(envelope, event)
        assert all(
            payload.get("metadata", {}).get("timeline_group_id")
            == "reply-stable"
            for payload in payloads
            if payload.get("object") == "message"
        )

    completed = await _dump(envelope.finalize())
    response = completed[-1]
    assert response["metadata"]["timeline_group_id"] == "reply-stable"
    assert all(
        message["metadata"]["timeline_group_id"] == "reply-stable"
        for message in response["output"]
    )


@pytest.mark.asyncio
async def test_envelope_can_rotate_assistant_message_inside_one_response():
    """Characterize the primitive a reply-cycle revision can reuse."""
    envelope = Envelope()
    [first_message] = await _translate(
        envelope,
        _event(
            EventType.TEXT_BLOCK_START,
            metadata={},
            reply_id="reply-stable",
            block_id="text-a",
        ),
    )
    await _translate(
        envelope,
        _event(
            EventType.TEXT_BLOCK_DELTA,
            metadata={},
            reply_id="reply-stable",
            block_id="text-a",
            delta="answer A",
        ),
    )
    await _translate(
        envelope,
        _event(
            EventType.TEXT_BLOCK_END,
            metadata={},
            reply_id="reply-stable",
            block_id="text-a",
        ),
    )

    thinking_outputs = await _translate(
        envelope,
        _event(
            EventType.THINKING_BLOCK_START,
            metadata={},
            reply_id="reply-stable",
            block_id="thinking-b",
        ),
    )
    completed_first = next(
        payload
        for payload in thinking_outputs
        if payload.get("type") == MessageType.MESSAGE
    )
    [second_message] = await _translate(
        envelope,
        _event(
            EventType.TEXT_BLOCK_START,
            metadata={},
            reply_id="reply-stable",
            block_id="text-b",
        ),
    )

    assert completed_first["id"] == first_message["id"]
    assert completed_first["status"] == RunStatus.Completed
    assert second_message["id"] != first_message["id"]


@pytest.mark.asyncio
async def test_reply_cycle_overrides_reply_id_and_rotates_message():
    context = ReplyCycleContext("run-1", "input-a")
    envelope = Envelope(reply_cycle_context=context)
    [first] = await _translate(
        envelope,
        _event(
            EventType.TEXT_BLOCK_START,
            metadata={},
            reply_id="agentscope-reply",
            block_id="text-a",
        ),
    )
    await _translate(
        envelope,
        _event(
            EventType.TEXT_BLOCK_DELTA,
            metadata={},
            reply_id="agentscope-reply",
            block_id="text-a",
            delta="answer A",
        ),
    )
    await _translate(
        envelope,
        _event(
            EventType.TEXT_BLOCK_END,
            metadata={},
            reply_id="agentscope-reply",
            block_id="text-a",
        ),
    )

    context.activate(["input-b", "input-c"])
    switched = await _translate(
        envelope,
        _event(
            EventType.TEXT_BLOCK_START,
            metadata={},
            reply_id="agentscope-reply",
            block_id="text-c",
        ),
    )

    completed_a, started_c = switched
    assert completed_a["id"] == first["id"]
    assert completed_a["metadata"]["timeline_group_id"] == "input-a"
    assert started_c["id"] != first["id"]
    assert started_c["metadata"] == context.snapshot.metadata()


@pytest.mark.asyncio
async def test_late_tool_result_keeps_call_owner_after_cycle_switch():
    orders = iter((2, 4))

    async def reserve_order():
        return next(orders)

    context = ReplyCycleContext("run-1", "input-a", reserve_order)
    await context.start_occurrence()
    envelope = Envelope(reply_cycle_context=context)
    await _translate(
        envelope,
        _event(
            EventType.TOOL_CALL_START,
            metadata={},
            reply_id="agentscope-reply",
            tool_call_id="call-a",
            tool_call_name="slow_tool",
        ),
    )

    context.activate(["input-b"])
    await context.start_occurrence()
    outputs = await _translate(
        envelope,
        _event(
            EventType.TOOL_RESULT_START,
            metadata={},
            reply_id="agentscope-reply",
            tool_call_id="call-a",
            tool_call_name="slow_tool",
        ),
    )

    assert outputs
    assert all(
        output["metadata"]["timeline_group_id"] == "input-a"
        for output in outputs
    )
    assert all(output["metadata"]["timeline_order"] == 2 for output in outputs)
