# -*- coding: utf-8 -*-
"""Only the matching current PawLive clip reaches the Omni request."""

import base64
from pathlib import Path

import pytest
from agentscope.message import Msg, TextBlock, ToolCallBlock, ToolResultBlock

from qwenpaw.agents.model_factory import _install_model_formatter
from qwenpaw.app.desktop_media import (
    clear_clip,
    get_clip,
    put_clip,
    set_turn_id,
)
from qwenpaw.providers.dashscope_provider import DashScopeProvider


@pytest.mark.asyncio
async def test_clip_matches_tool_and_stays_out_of_history():
    turn = "pawlive-media-test"
    clip = (
        Path(__file__).parents[3] / "fixtures/pawlive/order-1.mp4"
    ).read_bytes()
    encoded = base64.b64encode(clip).decode("ascii")
    payload = '{"visual":{"kind":"video","id":"same"}}'
    history = [
        Msg(name="user", role="user", content=[TextBlock(text="Inspect.")]),
    ]
    for tool in ("pawlive", "computer_use"):
        history.append(
            Msg(
                name="agent",
                role="assistant",
                content=[
                    ToolCallBlock(id=tool, name=tool, input="{}"),
                    ToolResultBlock(
                        id=tool,
                        name=tool,
                        output=[TextBlock(text=payload)],
                    ),
                ],
            ),
        )
    provider = DashScopeProvider(id="test", name="Test", api_key="test")
    model = provider.get_chat_model_instance("qwen3.8-omni-flash")
    formatter = _install_model_formatter(model, provider_id=provider.id)
    set_turn_id(turn)
    put_clip(turn, "pawlive", "same", encoded)
    try:
        clear_clip(turn, "computer_use")
        wire = await formatter.format(history)
        videos = [
            part["video_url"]["url"]
            for msg in wire
            if isinstance(msg.get("content"), list)
            for part in msg["content"]
            if part.get("type") == "video_url"
        ]
        assert videos == ["data:video/mp4;base64," + encoded]
        assert encoded not in str(history)
        assert get_clip("another-request") is None
    finally:
        clear_clip(turn, "pawlive")
        set_turn_id(None)
        await model.client.close()
    assert get_clip(turn) is None
