# -*- coding: utf-8 -*-
"""Display policy applies before raw completed text crosses the worker boundary."""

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
    mode, show_thinking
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
    if show_thinking:
        assert len(sent) == 1
        assert sent[0][2]["content_parts"] == [
            {"type": "text", "text": "private reasoning", "role": "message"},
        ]
    else:
        assert sent == []

    await proxy._send_completed_event(None, "sip:alice", final, {})
    assert sent[-1][:2] == ("sip:alice", "message.create")
    assert sent[-1][2]["content_parts"] == [
        {"type": "text", "text": "final answer", "role": "message"},
    ]
    assert len(sent) == (2 if show_thinking else 1)
