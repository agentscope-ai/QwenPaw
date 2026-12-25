# -*- coding: utf-8 -*-
"""Tests for ACP session registration in workspace chats.json."""

# pylint: disable=protected-access

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from acp import text_block

from qwenpaw.agents.acp.meta import ACP_EPHEMERAL_META_KEY
from qwenpaw.agents.acp.server import QwenPawACPAgent
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatUpdate
from qwenpaw.app.chats.repo.json_repo import JsonChatRepository
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.schemas import RunStatus


class _FakeConn:
    def __init__(self) -> None:
        self.updates = []

    async def session_update(self, session_id, update):  # noqa: ANN001
        self.updates.append((session_id, update))


class _FakeWorkspace:
    def __init__(
        self,
        chat_manager: ChatManager,
        catalog: TranscriptCatalog | None = None,
    ) -> None:
        self.chat_manager = chat_manager
        self.catalog = catalog
        self.requests = []

    async def stream_query(self, request):  # noqa: ANN001
        self.requests.append(request)
        if self.catalog is not None and not (
            isinstance(request.request_context, dict)
            and request.request_context.get(ACP_EPHEMERAL_META_KEY) is True
        ):
            self.catalog.write_runtime_state(
                session_id=str(request.session_id or ""),
                user_id=str(request.user_id or ""),
                channel=str(getattr(request, "channel", "") or ""),
                state={"turn_count": len(self.requests)},
            )
        yield SimpleNamespace(
            object="response",
            status=RunStatus.Completed,
            stop_reason="end_turn",
        )


def _make_agent(
    monkeypatch,
    workspace: _FakeWorkspace,
) -> QwenPawACPAgent:
    agent = QwenPawACPAgent(agent_id="default")
    monkeypatch.setattr(agent, "_require_mcp", AsyncMock())
    monkeypatch.setattr(agent, "_advertise_commands", AsyncMock())
    agent.on_connect(_FakeConn())

    async def _fake_workspace():
        return workspace

    monkeypatch.setattr(agent, "_ensure_workspace", _fake_workspace)
    return agent


async def test_acp_prompt_registers_chat_and_shares_transcript_storage_id(
    monkeypatch,
    tmp_path,
) -> None:
    chats_path = tmp_path / "chats.json"
    chat_manager = ChatManager(repo=JsonChatRepository(chats_path))
    catalog = TranscriptCatalog(tmp_path)
    try:
        workspace = _FakeWorkspace(chat_manager=chat_manager, catalog=catalog)
        agent = _make_agent(monkeypatch, workspace)

        session = await agent.new_session(cwd=str(tmp_path))
        result = await agent.prompt(
            prompt=[text_block("Summarize the repository layout")],
            session_id=session.session_id,
        )

        assert result.stop_reason == "end_turn"
        chats = await chat_manager.list_chats()
        assert len(chats) == 1
        chat = chats[0]
        assert chat.session_id == session.session_id
        assert chat.user_id == f"acp_{session.session_id[:8]}"
        assert chat.channel == ""
        assert chat.name == "Summarize the repository layout"
        assert chat.last_finished_at is not None

        storage_id = catalog.storage_id_for(
            session_id=chat.session_id,
            user_id=chat.user_id,
            channel="",
        )
        assert storage_id == chat.storage_id

        persisted = json.loads(chats_path.read_text(encoding="utf-8"))
        assert len(persisted["chats"]) == 1
        assert persisted["chats"][0]["storage_id"] == storage_id
    finally:
        catalog.close()


async def test_acp_subsequent_prompt_preserves_name_and_refreshes_updated_at(
    monkeypatch,
    tmp_path,
) -> None:
    chats_path = tmp_path / "chats.json"
    chat_manager = ChatManager(repo=JsonChatRepository(chats_path))
    workspace = _FakeWorkspace(chat_manager=chat_manager)
    agent = _make_agent(monkeypatch, workspace)

    session = await agent.new_session(cwd=str(tmp_path))
    await agent.prompt(
        prompt=[text_block("First prompt")],
        session_id=session.session_id,
    )

    chats = await chat_manager.list_chats()
    assert len(chats) == 1
    chat = chats[0]
    renamed = await chat_manager.patch_chat(
        chat.id,
        ChatUpdate(name="Renamed in Console"),
    )
    assert renamed is not None
    # Backdate updated_at so we can deterministically verify touch_chat().
    stale_time = datetime.now(timezone.utc) - timedelta(minutes=5)
    repo = JsonChatRepository(chats_path)
    chats_file = await repo.load()
    chats_file.chats[0] = chats_file.chats[0].model_copy(
        update={"updated_at": stale_time},
    )
    await repo.save(chats_file)

    await agent.prompt(
        prompt=[text_block("Second prompt")],
        session_id=session.session_id,
    )

    chats_after = await chat_manager.list_chats()
    assert len(chats_after) == 1
    assert chats_after[0].id == chat.id
    assert chats_after[0].name == "Renamed in Console"
    assert chats_after[0].updated_at > stale_time


async def test_acp_load_session_links_preexisting_transcript_storage_id(
    monkeypatch,
    tmp_path,
) -> None:
    chats_path = tmp_path / "chats.json"
    chat_manager = ChatManager(repo=JsonChatRepository(chats_path))
    catalog = TranscriptCatalog(tmp_path)
    try:
        session_id = "f7aeb9e91234567890abcdef12345678"
        user_id = f"acp_{session_id[:8]}"
        catalog.write_runtime_state(
            session_id=session_id,
            user_id=user_id,
            channel="",
            state={"preexisting": True},
        )
        existing_storage_id = catalog.storage_id_for(
            session_id=session_id,
            user_id=user_id,
            channel="",
        )
        assert existing_storage_id is not None

        workspace = _FakeWorkspace(chat_manager=chat_manager, catalog=catalog)
        agent = _make_agent(monkeypatch, workspace)
        await agent.load_session(cwd=str(tmp_path), session_id=session_id)
        await agent.prompt(
            prompt=[text_block("Continue earlier ACP session")],
            session_id=session_id,
        )

        chats = await chat_manager.list_chats()
        assert len(chats) == 1
        assert chats[0].id == existing_storage_id
        assert chats[0].storage_id == existing_storage_id
        assert chats[0].session_id == session_id
        assert chats[0].user_id == user_id
        assert chats[0].channel == ""
    finally:
        catalog.close()


async def test_acp_ephemeral_session_does_not_register_chat(
    monkeypatch,
    tmp_path,
) -> None:
    chats_path = tmp_path / "chats.json"
    chat_manager = ChatManager(repo=JsonChatRepository(chats_path))
    workspace = _FakeWorkspace(chat_manager=chat_manager)
    agent = _make_agent(monkeypatch, workspace)

    session = await agent.new_session(
        cwd=str(tmp_path),
        **{ACP_EPHEMERAL_META_KEY: True},
    )
    await agent.prompt(
        prompt=[text_block("Ephemeral prompt")],
        session_id=session.session_id,
    )

    assert await chat_manager.list_chats() == []
    assert not chats_path.exists()


async def test_acp_prompt_uses_raw_user_text_not_mode_prefix_as_chat_name(
    monkeypatch,
    tmp_path,
) -> None:
    chats_path = tmp_path / "chats.json"
    chat_manager = ChatManager(repo=JsonChatRepository(chats_path))
    workspace = _FakeWorkspace(chat_manager=chat_manager)
    agent = _make_agent(monkeypatch, workspace)
    monkeypatch.setattr(
        agent,
        "_apply_agent_mode",
        lambda text, _sid, _ws: f"[INTERNAL MODE PREFIX]\n{text}",
    )

    session = await agent.new_session(cwd=str(tmp_path))
    await agent.prompt(
        prompt=[text_block("Check deployment logs")],
        session_id=session.session_id,
    )

    chats = await chat_manager.list_chats()
    assert len(chats) == 1
    assert chats[0].name == "Check deployment logs"


async def test_acp_prompt_continues_when_chat_registration_raises(
    monkeypatch,
    tmp_path,
) -> None:
    chat_manager = SimpleNamespace(
        get_or_create_chat=AsyncMock(side_effect=OSError("disk full")),
    )
    workspace = _FakeWorkspace(chat_manager=chat_manager)
    agent = _make_agent(monkeypatch, workspace)

    session = await agent.new_session(cwd=str(tmp_path))
    result = await agent.prompt(
        prompt=[text_block("Still run despite chats.json error")],
        session_id=session.session_id,
    )

    assert result.stop_reason == "end_turn"
    assert len(workspace.requests) == 1
    chat_manager.get_or_create_chat.assert_awaited_once()
