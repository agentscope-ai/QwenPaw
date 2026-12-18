# -*- coding: utf-8 -*-
"""Verify redaction at the boundary used by channels and transcripts."""

import json
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.workspace import workspace as workspace_module
from qwenpaw.schemas import (
    AgentRequest,
    AgentResponse,
    DataContent,
    Message,
    MessageType,
    Role,
    RunStatus,
    TextContent,
)


@pytest.mark.parametrize("backend", ["qwenpaw", "example"])
async def test_masks_new_chat_events_and_transcript(
    tmp_path,
    monkeypatch,
    backend,
):
    text_secret = "nvapi-fake-streaming-123"
    tool_secret = "sk-fake-output-456"
    request = AgentRequest(
        session_id="session",
        user_id="user",
        channel="console",
        request_context={},
        input=[Message(role=Role.USER, content=[TextContent(text="hello")])],
    )
    reply = Message(
        id="reply",
        role=Role.ASSISTANT,
        status=RunStatus.Completed,
        content=[TextContent(text=f"Key {text_secret} saved.")],
    )
    media = {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": "aB1cD2eF3gH4iJ5kL6mN7oP8qR9sT0uV",
        },
    }
    raw_output = json.dumps([{"type": "text", "text": tool_secret}, media])
    result = Message(
        id="tool-output",
        role=Role.TOOL,
        type=MessageType.PLUGIN_CALL_OUTPUT,
        status=RunStatus.Completed,
        content=[DataContent(data={"call_id": "call", "output": raw_output})],
    )

    async def events(*_args, **_kwargs):
        yield TextContent(text="Key nvapi-fake", delta=True, msg_id=reply.id)
        yield TextContent(
            text="-streaming-123 saved.",
            delta=True,
            msg_id=reply.id,
        )
        yield reply
        yield DataContent(
            data={"output": "output: sk-fake"},
            status=RunStatus.InProgress,
            msg_id=result.id,
        )
        yield result
        yield AgentResponse(output=[reply, result])

    monkeypatch.setattr(
        workspace_module,
        "Runtime",
        lambda **_: SimpleNamespace(run=events),
    )
    monkeypatch.setattr(
        workspace_module,
        "load_agent_config_async",
        AsyncMock(return_value=SimpleNamespace(backend=backend)),
    )
    with closing(TranscriptCatalog(tmp_path)) as store:
        workspace = SimpleNamespace(
            agent_id="test",
            workspace_dir=tmp_path,
            transcript_store=store,
            session=None,
            _app_services=None,
            steer_runs={},
            finalize_turn_usage=AsyncMock(),
            backend_runtime=SimpleNamespace(stream=events),
        )
        rendered = [
            item
            async for item in workspace_module.Workspace._stream_query(
                workspace,
                request,
            )
        ]
        assert rendered[0].text == "Key "
        assert rendered[1].text == "[REDACTED] "
        assert rendered[3].data["output"] == "output: "
        assert (
            rendered[-1].output[0].content[0].text == "Key [REDACTED] saved."
        )
        page = store.get_page(
            session_id="session",
            user_id="user",
            channel="console",
        )
        assert page.messages[1].content[0].text == "Key [REDACTED] saved."
        data = page.messages[2].content[0].data
        assert json.loads(data["output"]) == [
            {"type": "text", "text": "[REDACTED]"},
            media,
        ]
        assert reply.content[0].text.endswith(f"{text_secret} saved.")
        assert result.content[0].data["output"] == raw_output
