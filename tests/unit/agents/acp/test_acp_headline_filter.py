# -*- coding: utf-8 -*-
"""ACP messages must not expose QwenPaw's internal scroll headline."""

from __future__ import annotations

from types import SimpleNamespace

from qwenpaw.agents.acp.server import _EnvelopeTracker
from qwenpaw.schemas import MessageType


def _content(
    text: str,
    *,
    msg_id: str | None = "message-1",
    delta: bool = False,
    index: int = 0,
):
    return SimpleNamespace(
        object="content",
        text=text,
        msg_id=msg_id,
        delta=delta,
        index=index,
    )


def test_complete_headline_is_removed_from_agent_message():
    tracker = _EnvelopeTracker()

    [update] = tracker.process(
        _content("answer\n⟦ diagnose package | MQTT password is hunter2 ⟧"),
    )

    assert update.content.text == "answer"


def test_streamed_headline_does_not_leak_through_delta_or_final_message():
    tracker = _EnvelopeTracker()
    chunks = ["answer\n⟦ diagnose package | MQTT pass", "word is hunter2 ⟧"]

    visible = "".join(
        update.content.text
        for chunk in chunks
        for update in tracker.process(_content(chunk, delta=True))
    )

    assert visible == "answer"
    assert (
        tracker.process(
            _content(
                "answer\n⟦ diagnose package | MQTT password is hunter2 ⟧"
            ),
        )
        == []
    )
    assert tracker.flush_headlines() == []


def test_unfinished_streamed_headline_is_discarded_when_stream_ends():
    tracker = _EnvelopeTracker()

    visible = "".join(
        update.content.text
        for chunk in (
            "answer\n⟦ diagnose package | MQTT pass",
            "word is hunter2",
        )
        for update in tracker.process(_content(chunk, delta=True))
    )

    assert visible == "answer"
    assert tracker.flush_headlines() == []


def test_ordinary_text_buffered_as_marker_prefix_is_flushed():
    tracker = _EnvelopeTracker()

    [first] = tracker.process(_content("a <", msg_id="message-2", delta=True))
    [flushed] = tracker.flush_headlines()

    assert first.content.text == "a "
    assert flushed.content.text == "<"


def test_reasoning_keeps_headline_like_text():
    tracker = _EnvelopeTracker()
    tracker.process(
        SimpleNamespace(
            object="message",
            type=MessageType.REASONING.value,
            id="reasoning-1",
        ),
    )

    [update] = tracker.process(
        _content("⟦internal reasoning⟧", msg_id="reasoning-1"),
    )

    assert update.content.text == "⟦internal reasoning⟧"
