# -*- coding: utf-8 -*-
"""Tests for materialized third-party Agent sessions."""

from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentscope.state import AgentState

from qwenpaw.app.chats.session import DatabaseSession, SafeJSONSession
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.app.chats.utils import agentscope_msg_to_message
from qwenpaw.constant import STEERING_HISTORY
from qwenpaw.runtime._state_utils import StateProxy
from qwenpaw.runtime.backends.session import HarnessSessionBridge
from qwenpaw.runtime.console_turn_state import (
    REGENERATE_FROM,
    prepare_console_regeneration,
)
from qwenpaw.runtime.message_convert import _request_input_to_msgs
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
from tests.unit.app.harness_chat import CHAT, said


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
                metadata={"qwenpaw_client_message_id": "test-receipt"},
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

    assert state.context[0].id == request.input[0].id
    assert (
        state.context[0].metadata["qwenpaw_client_message_id"]
        == "test-receipt"
    )
    assert [message.type for message in restored] == [
        MessageType.MESSAGE,
        MessageType.REASONING,
        MessageType.PLUGIN_CALL,
        MessageType.PLUGIN_CALL_OUTPUT,
        MessageType.MESSAGE,
    ]
    assert restored[1].content[0].text == "Checking"
    assert restored[3].content[0].data["output"] == "1 passed"


@pytest.mark.asyncio
async def test_bridge_replaces_the_turn_a_harness_regenerates(
    tmp_path: Path,
) -> None:
    session = DatabaseSession(
        catalog=TranscriptCatalog(tmp_path),
        legacy_save_dir=str(tmp_path / "sessions"),
    )
    bridge = HarnessSessionBridge(session)

    async def turn(answer, status=RunStatus.Completed, **context):
        question = Message(
            role=Role.USER,
            content=[TextContent(text="Fix it")],
            metadata={"qwenpaw_client_message_id": "receipt"},
        )
        reply = Message(
            type=MessageType.MESSAGE,
            role=Role.ASSISTANT,
            status=RunStatus.Completed,
            content=[TextContent(text=answer)],
        )
        await bridge.append_turn(
            request=AgentRequest(
                session_id="chat-1",
                user_id="user-1",
                channel="console",
                input=[question],
                request_context=context,
            ),
            response=AgentResponse(id=answer, output=[reply], status=status),
            backend="codex",
            # The host found the turn to replace before sending.
            legacy=[] if context else None,
        )
        saved = await session.get_session_state_dict(
            "chat-1",
            "user-1",
            "console",
        )
        return [
            message["content"][0]["text"]
            for message in saved["agent"]["state"]["context"]
            if message["role"] == "assistant"
        ]

    assert await turn("first") == ["first"]
    again = {"qwenpaw_regenerate_from": "receipt"}
    # A failed replacement keeps the answer it was meant to replace.
    assert await turn("partial", RunStatus.Failed, **again) == ["first"]
    assert await turn("second", **again) == ["second"]
    # A turn that took a correction while the built-in agent replied is
    # answered again from its question: the correction goes with the answer.
    chat = dict(session_id="chat-1", user_id="user-1", channel="console")
    saved = (await session.get_session_state_dict(*chat.values()))["agent"]
    answer = saved["state"]["context"][-1]
    answer["content"].append({"type": "hint", "id": "hint", "hint": "No, B"})
    answer["metadata"] = {
        **(answer.get("metadata") or {}),
        STEERING_HISTORY: {"hint": {"id": "correction", "metadata": {}}},
    }
    proxy = StateProxy()
    proxy.data = saved
    await session.save_session_state(**chat, agent=proxy)
    assert await turn("third", **again) == ["third"]
    saved = (await session.get_session_state_dict(*chat.values()))["agent"]
    question, answer = saved["state"]["context"]
    assert (question["role"], answer["role"]) == ("user", "assistant")
    # An input of its own after the question keeps the turn out of reach.
    other = {**question, "id": "other", "metadata": {}}
    held = saved["state"]["context"] = [question, other, answer]
    proxy.data = saved
    await session.save_session_state(**chat, agent=proxy)
    request = AgentRequest(**chat, input=[], request_context=again)
    found = await bridge.prepare_rewind(
        request,
        lambda **_: list(held),
        turn_id="fourth",
        **chat,
    )
    assert found is None


@pytest.mark.asyncio
async def test_a_migrated_turn_is_regenerated_under_the_id_its_context_has(
    tmp_path: Path,
) -> None:
    legacy = str(tmp_path / "sessions")
    old = [said("old question"), said("old answer", "assistant")]
    agent = StateProxy()
    agent.data = {
        "state": AgentState(
            context=_request_input_to_msgs(old),
        ).model_dump(mode="json"),
    }
    await SafeJSONSession(legacy).save_session_state(**CHAT, agent=agent)
    catalog = TranscriptCatalog(tmp_path)
    session = DatabaseSession(catalog=catalog, legacy_save_dir=legacy)

    async def saved():
        return (await session.get_session_state_dict(**CHAT))["agent"]

    with closing(catalog):
        await session.ensure_legacy_migrated(**CHAT)
        # The Console asks again with the id it is given here.
        target = catalog.regeneration_input(**CHAT, turn_id="legacy:1")
        request = AgentRequest(
            **CHAT,
            input=[said("old question")],
            request_context={
                REGENERATE_FROM: {"message_id": target["message_id"]},
            },
        )
        # The built-in agent goes back to before the question.
        rewound = await saved()
        prepare_console_regeneration(rewound, request)
        assert rewound["state"]["context"] == []
        # A Harness puts its own turn in the place of the old one.
        recorder = TranscriptRecorder(
            store=catalog,
            request=request,
            harness="codex",
        )
        await recorder.start()
        response = AgentResponse(
            id="new",
            output=[said("new answer", "assistant")],
            status=RunStatus.Completed,
        )
        await HarnessSessionBridge(session).append_turn(
            request=request,
            response=response,
            backend="codex",
            legacy=[],
        )
        await recorder.observe(response)
        assert [
            message["content"][0]["text"]
            for message in (await saved())["state"]["context"]
        ] == ["old question", "new answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("own", [False, True])
async def test_migration_matches_codex_turns_outside_a_console_chat(
    tmp_path: Path,
    own: bool,
) -> None:
    """A chat that a user opened in the Console matches them when it is
    continued or forked. Any other session does when it is imported."""
    legacy = str(tmp_path / "sessions")
    agent = StateProxy()
    context = _request_input_to_msgs([said("old question")])
    agent.data = {"state": AgentState(context=context).model_dump(mode="json")}
    await SafeJSONSession(legacy).save_session_state(**CHAT, agent=agent)
    bindings = tmp_path / "harnesses"
    bindings.mkdir()
    (bindings / "codex_sessions.json").write_text('{"chat": "native"}')
    runtime = SimpleNamespace(
        own_chat=AsyncMock(return_value=own),
        call=AsyncMock(return_value=[]),
    )
    catalog = TranscriptCatalog(tmp_path)
    session = DatabaseSession(
        catalog=catalog,
        legacy_save_dir=legacy,
        backend_runtime=lambda: runtime,
    )
    with closing(catalog):
        await session.ensure_legacy_migrated(**CHAT)
    runtime.own_chat.assert_awaited_once_with(*CHAT.values())
    assert runtime.call.await_count == (0 if own else 1)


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
