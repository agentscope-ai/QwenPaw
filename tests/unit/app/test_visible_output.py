# -*- coding: utf-8 -*-
"""Visible output must agree across live deltas, snapshots and replay."""

from qwenpaw.app.visible_output import VisibleOutput
from qwenpaw.schemas import AgentResponse, Message, TextContent, TextSegment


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
