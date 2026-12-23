# -*- coding: utf-8 -*-
"""Check display policy before raw completed text reaches the worker."""

# pylint: disable=protected-access

from types import SimpleNamespace

import pytest

from qwenpaw.app.channels.isolated_proxy import IsolatedChannelProxy
from qwenpaw.app.channels.renderer import ChannelDisplayConfig
from qwenpaw.channel_protocol.models import RAW_COMPLETED_TEXT_CAPABILITY
from qwenpaw.channel_protocol.response_policy import ResponsePolicy
from qwenpaw.schemas import Message, MessageType, RunStatus, TextContent


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["content", "text_sources"])
@pytest.mark.parametrize("show_thinking", [False, True])
async def test_completed_reasoning_respects_display_setting(
    mode,
    show_thinking,
):
    proxy = object.__new__(IsolatedChannelProxy)
    proxy.descriptor = SimpleNamespace(
        capabilities=(RAW_COMPLETED_TEXT_CAPABILITY,),
    )
    proxy._display_config = ChannelDisplayConfig(show_thinking=show_thinking)
    sent = []

    async def policy(_to_handle, _send_meta):
        return ResponsePolicy(streaming=False, raw_completed_text=mode)

    async def send(to_handle, _send_meta, operation, **fields):
        sent.append((to_handle, operation, fields))

    proxy._response_policy = policy
    proxy._send_operation = send
    reasoning = Message(
        type=MessageType.REASONING,
        role="assistant",
        content=[TextContent(text="private reasoning")],
        status=RunStatus.Completed,
    )
    final = Message(
        type=MessageType.MESSAGE,
        role="assistant",
        content=[TextContent(text="final answer")],
        status=RunStatus.Completed,
    )

    await proxy._send_completed_event(None, "sip:alice", reasoning, {})
    expected = [f"private reasoning"] if show_thinking else []
    assert len(sent) == len(expected)

    await proxy._send_completed_event(None, "sip:alice", final, {})
    expected.append(f"final answer")
    for (target, operation, fields), text in zip(sent, expected, strict=True):
        assert (target, operation) == (f"sip:alice", f"message.create")
        assert fields[f"content_source"] == f"event"
        assert fields[f"content_parts"] == [
            {f"type": f"text", f"text": text, f"role": f"message"},
        ]
        if mode == f"text_sources":
            sources = fields[f"raw_completed_text_sources"]
            assert sources[f"top_texts"] == [text]
        else:
            assert f"raw_completed_text_sources" not in fields
