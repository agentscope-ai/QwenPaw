# -*- coding: utf-8 -*-
"""Check the same permission choice at selection, submission and dispatch."""

from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from qwenpaw.app.chats.api import (
    SessionBackendUpdate,
    check_harness_admission,
    get_chat_harness,
    set_chat_harness,
)
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.routers import console
from qwenpaw.app.workspace.workspace import Workspace
from qwenpaw.runtime.backends.approval import resolve_approval
from qwenpaw.runtime.backends.execution import BackendExecution
from qwenpaw.schemas import AgentRequest


@pytest.fixture
def specs():
    root = Path(__file__).resolve().parents[4] / "plugins" / "harness"
    registered = {}
    for name in ("codex", "claude-agent"):
        plugin = run_path(str(root / name / "main.py"))["Plugin"]()
        plugin.register(
            SimpleNamespace(
                register_harness=lambda spec: registered.update(
                    {spec.id: spec}
                ),
            ),
        )
    return registered


def test_partial_agent_settings_custom_values_and_menu_order(specs):
    presets = specs["codex"].capabilities.approval_presets[::-1]
    settings = {"model": "other"}
    profile = SimpleNamespace(
        backend="qwenpaw",
        other_backend_settings={"codex": settings},
    )
    assert resolve_approval(profile, "codex", presets).key == "ask"
    settings["sandbox"] = "read-only"
    assert resolve_approval(profile, "codex", presets).key == "read-only"
    settings["approval_policy"] = "never"
    custom = resolve_approval(profile, "codex", presets)
    assert custom.key.startswith("custom:")
    settings["model"] = "new"
    assert resolve_approval(profile, "codex", presets).accepts(
        custom.key, presets
    )
    settings["approval_policy"] = "on-failure"
    assert not resolve_approval(profile, "codex", presets).accepts(
        custom.key, presets
    )


@pytest.fixture
async def chat(tmp_path, monkeypatch, specs):
    manager = ChatManager(repo=JsonChatRepository(tmp_path / "chats.json"))
    saved = await manager.create_chat(
        ChatSpec(session_id="s", user_id="u", channel="console", name="test"),
    )
    workspace = Workspace("test", str(tmp_path))
    workspace._service_manager.services.update(chat_manager=manager)
    workspace._config = SimpleNamespace(
        backend="codex",
        backend_settings={"sandbox": "read-only"},
    )
    monkeypatch.setattr(
        "qwenpaw.app.workspace.workspace.load_agent_config_async",
        AsyncMock(return_value=workspace.config),
    )
    registry = SimpleNamespace(
        require=lambda name: SimpleNamespace(spec=specs[name]),
        describe=lambda name: SimpleNamespace(
            status="available",
            capabilities=specs[name].capabilities,
        ),
    )
    workspace._backend_runtime = BackendExecution(tmp_path, registry=registry)
    workspace.harness_project = AsyncMock(return_value=tmp_path)
    return workspace, saved


async def choose(workspace, saved, backend, **settings):
    return await set_chat_harness(
        saved.id,
        SessionBackendUpdate(backend_id=backend, settings=settings),
        workspace,
    )


async def test_switch_previews_the_gap_until_the_target_catches_up(
    chat, tmp_path
):
    workspace, saved = chat
    store = TranscriptCatalog(tmp_path)
    workspace._service_manager.services.update(transcript_store=store)
    identity = dict(session_id="s", user_id="u", channel="console")
    try:
        empty = await choose(workspace, saved, "qwenpaw")
        assert not empty["needs_handoff"]
        store.start_turn(**identity, turn_id="one", harness="qwenpaw")
        store.finish_turn(**identity, turn_id="one", status="completed")
        first = await choose(workspace, saved, "codex")
        assert first["needs_handoff"]
        assert (await get_chat_harness(saved.id, workspace))["needs_handoff"]
        # Selecting a Harness without sending must not advance its coverage.
        back = await choose(workspace, saved, "qwenpaw")
        assert not back["needs_handoff"]
        assert (await choose(workspace, saved, "codex"))["needs_handoff"]
        store.start_turn(**identity, turn_id="two", harness="codex")
        binding = {"provider": "codex", "external_session_id": "thread"}
        for kind in ("session_bound", "turn_boundary"):
            store.record_provider_fact(
                **identity, turn_id="two", kind=kind, data=binding
            )
        store.finish_turn(**identity, turn_id="two", status="completed")
        caught_up = await get_chat_harness(saved.id, workspace)
        assert not caught_up["needs_handoff"]
        assert (await choose(workspace, saved, "qwenpaw"))["needs_handoff"]
    finally:
        store.close()


async def test_switch_preserves_explicit_choice_and_allows_explicit_reset(
    chat,
):
    workspace, saved = chat
    view = await get_chat_harness(saved.id, workspace)
    assert view["effective_approval"] == "read-only"
    assert not view["settings"] and not view["approval_mode"]
    await choose(workspace, saved, "codex", approval_preset="read-only")
    view = await choose(workspace, saved, "claude-agent")
    assert view["effective_approval"] == "read-only"
    # Claude's "ask" requires approval for edits. Codex's identically
    # named preset would silently allow workspace writes.
    await choose(workspace, saved, "claude-agent", approval_preset="ask")
    view = await choose(workspace, saved, "codex")
    assert view["effective_approval"] == "read-only"
    view = await choose(workspace, saved, "qwenpaw")
    assert view["effective_approval"] == "unavailable"
    with pytest.raises(HTTPException) as blocked:
        await check_harness_admission(
            workspace,
            await workspace.chat_manager.get_chat(saved.id),
        )
    assert blocked.value.detail["code"] == "harness_approval_unavailable"
    view = await choose(workspace, saved, "qwenpaw", approval_preset=None)
    assert view["effective_approval"] is None and not view["settings"]


async def test_switch_and_reset_require_the_confirmed_chat_permissions(chat):
    workspace, saved = chat
    await choose(workspace, saved, "codex", approval_preset="ask")
    switch = SessionBackendUpdate(
        backend_id="qwenpaw",
        settings={"approval_preset": None},
        expected_switch={
            "source": "codex", "source_approval": "ask",
            "chat_mode": "workspace-ask", "target": "qwenpaw",
            "target_approval": None,
        },
    )
    await choose(workspace, saved, "codex", approval_preset="read-only")
    with pytest.raises(HTTPException) as blocked:
        await set_chat_harness(saved.id, switch, workspace)
    assert blocked.value.status_code == 409
    view = await get_chat_harness(saved.id, workspace)
    assert (view["effective_harness"], view["approval_mode"]) == ("codex", "read-only")
    switch.expected_switch.source_approval = "read-only"
    switch.expected_switch.chat_mode = "read-only"
    view = await set_chat_harness(saved.id, switch, workspace)
    assert view["effective_harness"] == "qwenpaw"
    assert not view["approval_mode"] and not view["settings"]


async def test_dispatch_uses_tighter_current_permissions_even_with_controls(
    chat,
):
    workspace, saved = chat
    context = {
        "expected_session_backend": "codex",
        "expected_approval": "ask",
        "backend_controls": "full-access",
    }
    request = AgentRequest(
        session_id="s",
        user_id="u",
        channel="console",
        input=[],
        request_context=context,
    )
    result = await check_harness_admission(
        workspace,
        saved,
        expected="codex",
        expected_approval="ask",
    )
    assert result["effective_approval"] == "read-only"

    async def stream(backend, request, settings, **kwargs):
        yield settings

    workspace.backend_runtime.stream = stream
    assert [s async for s in workspace._stream_query(request)] == [
        {"sandbox": "read-only", "approval_policy": "on-request"},
    ]
    await choose(workspace, saved, "codex", approval_preset="full-access")
    with pytest.raises(ValueError, match="permissions changed"):
        await anext(workspace._stream_query(request))


@pytest.mark.parametrize("during_admission", [False, True])
async def test_broader_permissions_block_post_before_dispatch(
    chat,
    monkeypatch,
    during_admission,
):
    workspace, saved = chat
    channel = SimpleNamespace(
        resolve_session_id=lambda **kwargs: "s",
        stream_one=AsyncMock(),
    )
    workspace._service_manager.services.update(
        channel_manager=SimpleNamespace(
            get_channel=AsyncMock(return_value=channel)
        ),
    )
    monkeypatch.setattr(
        console,
        "get_agent_for_request",
        AsyncMock(return_value=workspace),
    )

    async def widen(**kwargs):
        await choose(workspace, saved, "codex", approval_preset="ask")

    if during_admission:

        async def verify(*args, **kwargs):
            await widen()

        workspace.backend_runtime.resume_binding = verify
    else:
        await widen()

    with pytest.raises(HTTPException) as blocked:
        await console.post_console_chat(
            {
                "session_id": "s",
                "user_id": "u",
                "channel": "console",
                "input": [
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": "check"}],
                    }
                ],
                "request_context": {
                    "expected_session_backend": "codex",
                    # The second case tightens at admission and widens again
                    # just before the tracker registers the run.
                    "expected_approval": "ask"
                    if during_admission
                    else "read-only",
                },
            },
            SimpleNamespace(headers={}),
        )
    assert blocked.value.status_code == 409
    assert blocked.value.detail["code"] == "harness_approval_changed"
    assert blocked.value.detail["effective_approval"] == "ask"
    channel.stream_one.assert_not_called()
