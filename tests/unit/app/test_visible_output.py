# -*- coding: utf-8 -*-
"""Visible output must agree across live deltas, snapshots and replay."""

from unittest.mock import AsyncMock

import pytest

from qwenpaw.app.channels.console.channel import ConsoleChannel
from qwenpaw.app.visible_output import VisibleOutput, review_output
from qwenpaw.exceptions import ModelQuotaExceededException
from qwenpaw.plugins.errors import SDKError
from qwenpaw.schemas import (
    AgentRequest,
    AgentResponse,
    Message,
    TextContent,
    TextSegment,
)


@pytest.mark.parametrize("failure", [SDKError, ModelQuotaExceededException])
async def test_review_hides_error_details_in_response_and_console(failure):
    async def failing():
        yield AgentResponse(
            object="response",
            status="failed",
            error={"code": "failed_review", "message": "private event"},
        )
        raise failure("private exception")

    def process(request):
        if request._publish_answer:
            return review_output(failing(), request._publish_answer)
        return failing()

    channel = ConsoleChannel(process, enabled=True, bot_prefix="")
    channel._get_free_model_alternatives = lambda: []
    request = AgentRequest(session_id="test")
    ordinary = "".join([s async for s in channel.stream_one(request)])
    assert "private event" in ordinary and "private exception" in ordinary
    request._publish_answer = AsyncMock(return_value=False)
    private = "".join([s async for s in channel.stream_one(request)])
    assert "failed_review" in private and "private" not in private


async def test_empty_review_is_valid_only_when_nothing_was_promised():
    async def empty():
        answer = Message(
            role="assistant",
            content=[TextContent(text="⟦ first ⟧\n〚 second 〛")],
        ).completed()
        answer._segment = TextSegment()
        yield AgentResponse(object="response", output=[answer])

    for requested in (False, True):
        publish = AsyncMock(return_value=requested)
        [response] = [item async for item in review_output(empty(), publish)]
        assert response.status == ("failed" if requested else "completed")
        assert not response.output


def test_interleaved_blocks_keep_independent_headlines_and_literal_text():
    output = VisibleOutput()
    seen = {}

    def feed(msg_id, index, text):
        event = TextContent(msg_id=msg_id, index=index, text=text, delta=True)
        for part in output.events(event):
            seen.setdefault((part.msg_id, part.index), []).append(part.text)

    feed("a", 0, "first\n<!")
    feed("b", 0, "compare ")
    feed("a", 1, "second\n⟦ hidden")
    feed("a", 0, "-- ⟦ private ⟧ -->")
    feed("b", 0, "⟦left⟧ and ⟦right⟧")
    feed("a", 1, " checkpoint ⟧")
    assert "".join(seen["a", 0]) == "first\n"
    assert "".join(seen["a", 1]).strip() == "second"
    assert "".join(seen["b", 0]) == "compare ⟦left⟧ and ⟦right⟧"


def test_response_keeps_user_and_tool_text_and_live_steer_ownership():
    literal = "⟦ quoted example ⟧"
    user = Message(role="user", content=[TextContent(text=literal)])
    tool = Message(role="tool", content=[TextContent(text=literal)])
    raw = "answer\n⟦ first ⟧\n〚 second 〛"
    answer = Message(
        role="assistant",
        content=[TextContent(text=raw)],
    ).completed()
    answer._segment = TextSegment()
    response = AgentResponse(output=[user, tool, answer])
    (visible,) = VisibleOutput().events(response)
    assert [m.content[0].text for m in visible.output] == [
        literal,
        literal,
        "answer",
    ]
    assert answer.content[0].text == raw
    assert visible.final_answer is not None
    answer._segment.superseded = True
    assert visible.final_answer is None


def test_final_snapshot_closes_only_its_own_delta_stream():
    output = VisibleOutput()
    text = "⟦x⟧ = 1"
    events = [
        TextContent(msg_id="a", index=0, delta=True, text=text),
        TextContent(msg_id="a", index=1, delta=True, text="⟦ secret ⟦x⟧"),
        TextContent(msg_id="a", index=0, delta=False, text=text),
        TextContent(msg_id="a", index=1, delta=True, text=" hidden ⟧"),
        Message(id="a", role="assistant").completed(),
    ]
    segment = events[0]._segment = TextSegment()
    parts = [
        event
        for raw in events
        for event in output.events(raw)
        if isinstance(event, TextContent) and event.text
    ]
    assert parts[0]._segment is segment
    assert [(part.delta, part.text) for part in parts] == [
        (True, text),
        (False, text),
    ]
