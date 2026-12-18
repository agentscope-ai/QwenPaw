# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Tests for ACP liveness and task-level error termination."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import openai
import pytest
from google.genai import errors as genai_errors

from qwenpaw.agents.acp.server import (
    ACPClientDisconnected,
    QwenPawACPAgent,
    _EnvelopeTracker,
    _prompt_failure_stop_reason,
)
from qwenpaw.schemas import MessageType, RunStatus


def _provider_error(message: str) -> openai.BadRequestError:
    request = httpx.Request(
        "POST",
        "https://example.test/v1/chat/completions",
    )
    response = httpx.Response(400, request=request)
    return openai.BadRequestError(
        message,
        response=response,
        body={"error": {"message": message}},
    )


def _tool_start(call_id: str = "call-1"):
    return SimpleNamespace(
        object="message",
        type=MessageType.PLUGIN_CALL.value,
        status=RunStatus.Completed,
        content=[
            SimpleNamespace(
                data={
                    "call_id": call_id,
                    "name": "Bash",
                    "arguments": "{}",
                },
            ),
        ],
    )


def _tool_output(call_id: str = "call-1"):
    return SimpleNamespace(
        object="message",
        type=MessageType.PLUGIN_CALL_OUTPUT.value,
        status=RunStatus.Completed,
        content=[SimpleNamespace(data={"call_id": call_id, "output": "ok"})],
    )


@pytest.mark.parametrize(f"call_id", [f"call-1", None])
def test_completed_tool_stops_heartbeats(call_id):
    tracker = _EnvelopeTracker()
    tracker.process(_tool_start(call_id))
    tracker.process(_tool_output(call_id))

    assert (
        tracker.process(
            SimpleNamespace(object="message", type="heartbeat"),
        )
        == []
    )


@pytest.mark.parametrize(
    f"error",
    [
        _provider_error(f"400 data_inspection_failed: inappropriate content"),
        genai_errors.ClientError(
            400,
            {f"error": {f"message": f"inappropriate content"}},
        ),
    ],
)
def test_content_moderation_returns_refusal(error):
    assert _prompt_failure_stop_reason(error) == f"refusal"


def test_internal_error_text_is_not_content_safety():
    assert _prompt_failure_stop_reason(KeyError("moderation")) is None
    assert (
        _prompt_failure_stop_reason(
            NameError("name 'content_policy' is not defined"),
        )
        is None
    )


@pytest.mark.parametrize(
    (f"error", f"expected"),
    [
        (ConnectionError(f"connection closed"), ACPClientDisconnected),
        (BrokenPipeError(), ACPClientDisconnected),
        (ConnectionResetError(), ACPClientDisconnected),
        (OSError(22, f"Invalid argument"), OSError),
    ],
)
def test_send_update_wraps_transport_failure(error, expected):
    agent = QwenPawACPAgent(agent_id=f"default")
    agent.on_connect(
        SimpleNamespace(
            session_update=AsyncMock(side_effect=error),
        ),
    )

    with pytest.raises(expected) as caught:
        asyncio.run(agent._send_update(f"session", object()))
    if expected is OSError:
        assert caught.value is error


def _content_event(
    text: str,
    *,
    msg_id: str = "msg-1",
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


def _collected_text(updates: list[object]) -> str:
    parts: list[str] = []
    for upd in updates:
        content = getattr(upd, "content", None)
        if content is not None and getattr(content, "text", None):
            parts.append(content.text)
    return "".join(parts)


def test_envelope_tracker_strips_headline_from_complete_text():
    tracker = _EnvelopeTracker()
    updates = tracker.process(
        _content_event(
            "Masked reply: MQTT_PASSWORD=ab***.\n"
            "⟦ share check | verified no secret-value-12345 ⟧",
            msg_id="m-complete",
            delta=False,
        ),
    )
    assert _collected_text(updates) == "Masked reply: MQTT_PASSWORD=ab***."

    only_headline = tracker.process(
        _content_event(
            "⟦ internal headline only ⟧",
            msg_id="m-only",
            delta=False,
        ),
    )
    assert only_headline == []


def test_envelope_tracker_strips_streamed_headline_and_flushes_plain_prefix():
    tracker = _EnvelopeTracker()
    updates: list[object] = []
    for chunk in [
        "Checked archive safely.",
        "\n⟦ check | MQTT_PASS",
        "WORD=super-secret ⟧",
    ]:
        updates.extend(
            tracker.process(
                _content_event(chunk, msg_id="m-plain", delta=True),
            ),
        )
    # Final non-delta duplicate for the streamed message flushes nothing.
    updates.extend(
        tracker.process(
            _content_event(
                "Checked archive safely.\n"
                "⟦ check | MQTT_PASSWORD=super-secret ⟧",
                msg_id="m-plain",
                delta=False,
            ),
        ),
    )
    updates.extend(tracker.flush())
    rendered = _collected_text(updates)
    assert rendered == "Checked archive safely."
    assert "super-secret" not in rendered
    assert "⟦" not in rendered

    # Legacy HTML-comment headline split across chunks is also stripped.
    legacy_tracker = _EnvelopeTracker()
    legacy_updates: list[object] = []
    for chunk in ["Visible body.\n<!", "-- ⟦ hidden ", "token ⟧ --", ">"]:
        legacy_updates.extend(
            legacy_tracker.process(
                _content_event(chunk, msg_id="m-legacy", delta=True),
            ),
        )
    legacy_updates.extend(legacy_tracker.flush())
    assert _collected_text(legacy_updates) == "Visible body.\n"

    # Unclosed trailing headline stays suppressed on flush.
    unclosed_tracker = _EnvelopeTracker()
    unclosed_updates: list[object] = []
    for chunk in ["Body text", "\n⟦ unclosed secret-leak"]:
        unclosed_updates.extend(
            unclosed_tracker.process(
                _content_event(chunk, msg_id="m-unclosed", delta=True),
            ),
        )
    unclosed_updates.extend(unclosed_tracker.flush())
    assert _collected_text(unclosed_updates) == "Body text"

    # Non-headline trailing "<" prefix is preserved when flushed.
    prefix_tracker = _EnvelopeTracker()
    prefix_updates = prefix_tracker.process(
        _content_event("x <", msg_id="m-prefix", delta=True),
    )
    prefix_updates.extend(prefix_tracker.flush())
    assert _collected_text(prefix_updates) == "x <"


def test_envelope_tracker_strips_headline_from_reasoning_blocks():
    tracker = _EnvelopeTracker()
    tracker.process(
        SimpleNamespace(
            object="message",
            type=MessageType.REASONING.value,
            id="r-1",
            status=RunStatus.InProgress,
        ),
    )
    updates = tracker.process(
        _content_event(
            "Internal thought\n⟦ hidden note ⟧",
            msg_id="r-1",
            delta=False,
        ),
    )
    assert _collected_text(updates) == "Internal thought"


def test_scroll_prompt_forbids_secret_values_in_headlines():
    from qwenpaw.agents.context.scroll.prompt import (
        SCROLL_SYSTEM_PROMPT,
        SCROLL_SYSTEM_PROMPT_ZH,
    )

    assert "secret" in SCROLL_SYSTEM_PROMPT.lower()
    assert "敏感凭据原文" in SCROLL_SYSTEM_PROMPT_ZH
