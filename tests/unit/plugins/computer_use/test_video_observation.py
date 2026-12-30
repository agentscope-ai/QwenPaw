# -*- coding: utf-8 -*-
"""Exercise video feedback through the Computer Use and model APIs."""

import base64
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from agentscope.message import Msg, TextBlock, ToolCallBlock, ToolResultBlock

import computer_use.dispatch as dispatch
from computer_use.client import ComputerUseClient
from qwenpaw.agents.model_factory import _install_model_formatter
from qwenpaw.app.computer_use import set_current_computer_use_turn_id
from qwenpaw.exceptions import ModelFormatterError
from qwenpaw.providers.dashscope_provider import DashScopeProvider


@pytest.mark.asyncio
async def test_automatic_feedback_sends_only_the_current_clip(monkeypatch):
    fixture_dir = Path(__file__).parents[3] / "fixtures" / "pawlive"
    clips = [(fixture_dir / f"order-{i}.mp4").read_bytes() for i in (1, 2, 1)]
    encoded = [base64.b64encode(clip).decode("ascii") for clip in clips]
    native_methods = []
    requests = []

    async def native_request(message, **_kwargs):
        method = message["method"]
        native_methods.append(method)
        if method == "end_turn":
            return {"ok": True, "result": {}}
        index = len(native_methods)
        selector = (
            {"window_id": "28"}
            if index == 1
            else {"observation_id": f"observation-{index - 1}"}
        )
        if method == "click":
            selector.update(
                screenshot_id=f"frame-{index - 1}",
                x=20,
                y=30,
                count=1,
                button="left",
            )
        assert message["params"] == {**selector, "visual_mode": "video"}
        result = {
            "observation_id": f"observation-{index}",
            "window": {"id": "28"},
            "screenshots": [],
        }
        if method == "click":
            result["dispatched"] = True
        if index <= len(encoded):
            result.update(
                visual={
                    "available": True,
                    "kind": "video",
                    "screenshot_id": f"frame-{index}",
                },
                video_b64=encoded[index - 1],
            )
        else:
            result["visual"] = {"available": False}
        return {"ok": True, "result": result}

    async def intercept(_client, request, **_kwargs):
        requests.append(json.loads(request.content)["messages"])
        return httpx.Response(
            200,
            request=request,
            headers={"Content-Type": "text/event-stream"},
            text="data: [DONE]\n\n",
        )

    monkeypatch.setenv("QWENPAW_CU_OBSERVATION", "video")
    monkeypatch.setattr("computer_use.client.sys.platform", "darwin")
    monkeypatch.setattr(httpx.AsyncClient, "send", intercept)
    monkeypatch.setattr(dispatch, "_check_rate_limit", lambda *_: None)
    client = ComputerUseClient("video-test")
    client._transport = SimpleNamespace(request=native_request)
    monkeypatch.setattr(dispatch, "get_computer_use_client", lambda: client)
    monkeypatch.setattr(
        dispatch,
        "get_computer_use_feature_state",
        lambda: SimpleNamespace(is_enabled=lambda: True),
    )
    set_current_computer_use_turn_id("video-test-turn")
    provider = DashScopeProvider(
        id="test",
        name="Test",
        api_key="test",
        base_url="https://example.invalid/v1",
    )
    model = provider.get_chat_model_instance("qwen3.8-omni-flash")
    formatter = _install_model_formatter(model, provider_id=provider.id)
    history = [
        Msg(name="user", role="user", content=[TextBlock(text="Observe.")]),
    ]
    try:
        await dispatch.computer_use(action="wait", wait_ms=0)
        assert not native_methods
        actions = (
            {"action": "select_window", "window_id": "28"},
            {"action": "click", "screenshot_id": "frame-1", "x": 20, "y": 30},
            {"action": "wait", "wait_ms": 0},
        )
        for i, (args, clip) in enumerate(zip(actions, clips), 1):
            chunk = await dispatch.computer_use(**args)
            assert all(isinstance(b, TextBlock) for b in chunk.content)
            tool_data = json.loads(chunk.content[0].text)
            assert (
                tool_data["ok"]
                and tool_data["visual"]["screenshot_id"] == f"frame-{i}"
            )
            assert "video_b64" not in tool_data
            history.append(
                Msg(
                    name="assistant",
                    role="assistant",
                    content=[
                        ToolCallBlock(
                            id=str(i),
                            name="computer_use",
                            input="{}",
                        ),
                        ToolResultBlock(
                            id=str(i),
                            name="computer_use",
                            output=chunk.content,
                        ),
                    ],
                ),
            )
            result = await model(messages=history)
            await result.aclose()
            assert _videos(requests[-1]) == [clip]
            assert all(video not in str(history) for video in encoded)

        assert native_methods == ["observe_window", "click", "observe_window"]
        formatter.max_bytes = len(clips[-1]) - 1
        with pytest.raises(ModelFormatterError, match="video"):
            await model(messages=history)
        assert len(requests) == 3

        # Missing video must preserve the receipt and clear the older clip.
        chunk = await dispatch.computer_use(
            action="click",
            screenshot_id="frame-3",
            x=20,
            y=30,
        )
        tool_data = json.loads(chunk.content[0].text)
        assert tool_data["ok"] and tool_data["dispatched"]
        assert not tool_data["visual"]["available"]
        result = await model(messages=history)
        await result.aclose()
        assert _videos(requests[-1]) == []

        await client.end_turn()
        assert native_methods[-1] == "end_turn"
        assert _videos(await formatter.format(history)) == []
    finally:
        await client.end_turn()
        set_current_computer_use_turn_id(None)
        await model.client.close()


def _videos(messages):
    blocks = [
        block
        for message in messages
        for block in (
            message["content"]
            if isinstance(message.get("content"), list)
            else []
        )
    ]
    assert not any(block["type"] == "image_url" for block in blocks)
    return [
        base64.b64decode(block["video_url"]["url"].split(",", 1)[1])
        for block in blocks
        if block["type"] == "video_url"
    ]
