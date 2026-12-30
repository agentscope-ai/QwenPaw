# -*- coding: utf-8 -*-
"""Tests for materialized third-party Agent sessions."""

from pathlib import Path

import pytest
from agentscope.message import Msg
from agentscope.state import AgentState

from qwenpaw.app.chats.session import DatabaseSession
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.chats.utils import agentscope_msg_to_message
from qwenpaw.plugins.harnesses import HarnessHistoryItem, HarnessHistoryKind
from qwenpaw.runtime.backends.session import HarnessSessionBridge
from qwenpaw.schemas import (
    AgentRequest,
    AgentResponse,
    AudioContent,
    DataContent,
    FileContent,
    ImageContent,
    Message,
    MessageType,
    Role,
    RunStatus,
    TextContent,
    VideoContent,
)


@pytest.mark.asyncio
async def test_bridge_persists_refreshable_reasoning_and_tools(
    tmp_path: Path,
) -> None:
    session = DatabaseSession(
        catalog=TranscriptCatalog(tmp_path),
        legacy_save_dir=str(tmp_path / "sessions"),
    )
    bridge = HarnessSessionBridge(session)
    request = AgentRequest(
        session_id="chat-1",
        user_id="user-1",
        input=[
            Message(
                role=Role.USER,
                content=[TextContent(text="Fix it")],
            ),
        ],
    )
    reasoning = Message(
        type=MessageType.REASONING,
        role=Role.ASSISTANT,
        status=RunStatus.Completed,
        content=[TextContent(text="Checking")],
    )
    tool_call = Message(
        type=MessageType.PLUGIN_CALL,
        role=Role.ASSISTANT,
        status=RunStatus.Completed,
        content=[
            DataContent(
                data={
                    "call_id": "tool-1",
                    "name": "shell",
                    "arguments": '{"command":"pytest"}',
                },
            ),
        ],
    )
    tool_output = Message(
        type=MessageType.PLUGIN_CALL_OUTPUT,
        role=Role.TOOL,
        status=RunStatus.Completed,
        content=[
            DataContent(
                data={
                    "call_id": "tool-1",
                    "name": "shell",
                    "output": "1 passed",
                    "status": "failed",
                    "duration_ms": 0,
                    "provider_type": "commandExecution",
                },
            ),
        ],
    )
    answer = Message(
        type=MessageType.MESSAGE,
        role=Role.ASSISTANT,
        status=RunStatus.Completed,
        content=[TextContent(text="Done")],
    )
    response = AgentResponse(
        id="response-1",
        output=[reasoning, tool_call, tool_output, answer],
        status=RunStatus.Completed,
    )

    await bridge.append_turn(
        request=request,
        response=response,
        backend="codex",
    )

    persisted = await session.get_session_state_dict(
        "chat-1",
        "user-1",
    )
    state = AgentState.model_validate(persisted["agent"]["state"])
    restored = agentscope_msg_to_message(list(state.context))

    assert [message.type for message in restored] == [
        MessageType.MESSAGE,
        MessageType.REASONING,
        MessageType.PLUGIN_CALL,
        MessageType.PLUGIN_CALL_OUTPUT,
        MessageType.MESSAGE,
    ]
    assert restored[1].content[0].text == "Checking"
    result = restored[3].content[0].data
    assert result["output"] == "1 passed"
    assert result["state"] == "error"
    assert result["provider_type"] == "commandExecution"
    assert result["duration_ms"] == 0


@pytest.mark.asyncio
async def test_bridge_persists_attachment_only_message(
    tmp_path: Path,
) -> None:
    session = DatabaseSession(
        catalog=TranscriptCatalog(tmp_path),
        legacy_save_dir=str(tmp_path / "sessions"),
    )
    bridge = HarnessSessionBridge(session)
    image_path = tmp_path / "screen.png"
    file_path = tmp_path / "notes.txt"
    audio_path = tmp_path / "voice.mp3"
    video_path = tmp_path / "demo.mp4"
    request = AgentRequest(
        session_id="chat-1",
        user_id="user-1",
        input=[
            Message(
                role=Role.USER,
                content=[
                    ImageContent(image_url=str(image_path)),
                    FileContent(
                        filename="notes.txt",
                        file_url=str(file_path),
                    ),
                    AudioContent(data=str(audio_path), format="mp3"),
                    VideoContent(video_url=str(video_path)),
                ],
            ),
        ],
    )
    response = AgentResponse(
        id="response-1",
        output=[],
        status=RunStatus.Completed,
    )

    await bridge.append_turn(
        request=request,
        response=response,
        backend="codex",
    )

    persisted = await session.get_session_state_dict(
        "chat-1",
        "user-1",
    )
    state = AgentState.model_validate(persisted["agent"]["state"])
    restored = agentscope_msg_to_message(list(state.context))

    assert len(restored) == 1
    assert [content.type for content in restored[0].content] == [
        "image",
        "file",
        "audio",
        "video",
    ]
    assert Path(restored[0].content[0].image_url) == image_path
    assert Path(restored[0].content[1].file_url) == file_path
    assert Path(restored[0].content[2].data) == audio_path
    assert Path(restored[0].content[3].video_url) == video_path


@pytest.mark.asyncio
async def test_import_tool_results_keep_block_local_evidence(tmp_path):
    session = DatabaseSession(
        catalog=TranscriptCatalog(tmp_path),
        legacy_save_dir=str(tmp_path / "sessions"),
    )
    cases = [
        ({"status": "completed", "duration_ms": 42}, "success"),
        ({"is_error": True, "status": "completed"}, "error"),
        ({"is_error": False}, "success"),
        ({"is_error": True, "permission_denied": True}, "denied"),
        ({"status": "declined"}, "denied"),
        ({"status": "cancelled", "is_error": True}, "interrupted"),
        ({"status": "failed", "is_error": False}, "error"),
        ({"is_error": "false"}, "running"),
        ({}, "running"),
    ]
    history = [
        HarnessHistoryItem(
            kind=HarnessHistoryKind.TOOL_OUTPUT,
            item_id="reused",
            tool_name="shell",
            text="success",
            data={"provider_type": "cmd", **data},
        )
        for data, _ in cases
    ]
    await HarnessSessionBridge(session).hydrate(
        session_id="s",
        user_id="u",
        channel="console",
        backend="codex",
        history=history,
    )
    persisted = await session.get_session_state_dict("s", "u", "console")
    state = AgentState.model_validate(persisted["agent"]["state"])
    messages = agentscope_msg_to_message(list(state.context))
    data = [m.content[0].data for m in messages]
    assert [d["state"] for d in data] == [v for _, v in cases]
    assert data[0]["duration_ms"] == 42
    assert all("duration_ms" not in d for d in data[1:])


@pytest.mark.parametrize("duration", [-1, True, 1.5, "3", 2**53, None])
def test_invalid_tool_timing_is_not_persisted(duration):
    item = HarnessHistoryItem(
        kind=HarnessHistoryKind.TOOL_OUTPUT,
        item_id="x",
        text="ok",
        data={"provider_type": "cmd", "duration_ms": duration},
    )
    raw = HarnessSessionBridge._history_messages([item], "codex")[0]
    block = raw["content"][0]
    assert "duration_ms" not in block["metadata"]
    block["metadata"].update(provider_type="cmd", duration_ms=duration)
    result = agentscope_msg_to_message(Msg.model_validate(raw))[0]
    assert "duration_ms" not in result.content[0].data
