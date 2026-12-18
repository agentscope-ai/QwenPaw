# -*- coding: utf-8 -*-
"""The tool-call output SSE must not be buffered by reverse proxies."""
from __future__ import annotations

import asyncio
from contextlib import aclosing
from types import SimpleNamespace

import pytest
from agentscope.message import TextBlock
from agentscope.tool import ToolChunk, ToolResponse
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qwenpaw.app.routers.tool_calls import router
from qwenpaw.tool_calls._stream import ToolStream


class _Stream:
    async def subscribe(self):
        if False:  # pragma: no cover - empty async generator
            yield None


def test_tool_call_stream_disables_proxy_buffering() -> None:
    entry = SimpleNamespace(
        ctx=SimpleNamespace(session_id="s1"),
        stream=_Stream(),
    )
    coordinator = SimpleNamespace(get=lambda _tool_call_id: entry)
    app = FastAPI()
    app.state.app_services = SimpleNamespace(tool_coordinator=coordinator)
    app.include_router(router)

    response = TestClient(app).get("/tool-calls/s1/tc1/stream")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-accel-buffering"] == "no"


async def test_late_subscriber_does_not_receive_part_of_a_key() -> None:
    stream = ToolStream(tool_call_id="tc1", session_id="s1")
    agent_queue = asyncio.Queue()
    stream.add_subscriber(agent_queue)
    await stream.append(
        ToolChunk(content=[TextBlock(text="Bearer dummy-")], is_last=False),
    )
    assert agent_queue.get_nowait().content[0].text == "Bearer dummy-"

    async with aclosing(stream.subscribe()) as visible:
        pending = asyncio.create_task(anext(visible))
        await asyncio.sleep(0)
        await stream.append(ToolChunk(content=[TextBlock(text="token")]))
        assert (await asyncio.wait_for(pending, timeout=2)).content[
            0
        ].text == "[REDACTED]"
        assert agent_queue.get_nowait().content[0].text == "token"
        await stream.close()


@pytest.mark.parametrize(
    ("is_closed", "text", "expected"),
    [
        (False, "output: nvapi-fake", "output: "),
        (True, "output: nvapi-fake-test-123", "output: [REDACTED]"),
    ],
)
def test_tool_output_snapshot_masks_credentials(is_closed, text, expected):
    entry = SimpleNamespace(
        ctx=SimpleNamespace(session_id="s1"),
        stream=SimpleNamespace(is_closed=is_closed),
        end_state=None,
        final_response=ToolResponse(content=[TextBlock(text=text)]),
    )
    coordinator = SimpleNamespace(get=lambda _tool_call_id: entry)
    app = FastAPI()
    app.state.app_services = SimpleNamespace(tool_coordinator=coordinator)
    app.include_router(router)

    response = TestClient(app).get("/tool-calls/s1/tc1/output")

    assert response.status_code == 200
    assert response.json()["content"][0]["text"] == expected
    assert entry.final_response.content[0].text == text
