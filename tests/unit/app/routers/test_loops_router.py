# -*- coding: utf-8 -*-
"""Tests for custom loop mode persistence endpoints."""

# pylint: disable=redefined-outer-name
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from qwenpaw.app.routers.loops import router
from qwenpaw.app.agent_context import get_current_session_id
from qwenpaw.app.chats import api as chats_api
from qwenpaw.app.chats.api import create_chat, update_chat
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec, ChatUpdate
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.app.chats.session import DatabaseSession, SafeJSONSession
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.task_tracker import RunUnavailableError, TaskTracker
from qwenpaw.modes.goal.goal_mode import GoalMode, GoalSession
from qwenpaw.modes.advisor import AdvisorMode
from qwenpaw.config.config import (
    CustomLoopModeConfig,
    GateInstanceConfig,
    LoopConfig,
)
from qwenpaw.app.workspace.workspace_plugins import WorkspacePlugins
from qwenpaw.modes.base import AgentMode
from qwenpaw.modes.default import DefaultMode as BuiltinDefaultMode
from qwenpaw.runtime.slash_command_registry import CommandSpec
from qwenpaw.modes.custom_loop.mode import (
    DeclarativeLoopMode,
    LoopModeActivationStore,
)
from qwenpaw.modes.mission import MissionMode


def _mode(mode_id: str = "quality") -> CustomLoopModeConfig:
    return CustomLoopModeConfig(
        id=mode_id,
        name="Quality",
        slash_command=mode_id,
        enabled=True,
        gates=[
            GateInstanceConfig(
                id="limit",
                type="iteration",
                params={"max_iterations": 20},
            ),
        ],
    )


@pytest.fixture
def workspace() -> SimpleNamespace:
    return SimpleNamespace(
        agent_id="default",
        config=SimpleNamespace(
            running=SimpleNamespace(
                loop=LoopConfig(),
            ),
        ),
        plugins=WorkspacePlugins(),
    )


@pytest.fixture
def client(workspace: SimpleNamespace):
    app = FastAPI()
    app.include_router(router, prefix="/api")
    with (
        patch(
            "qwenpaw.app.routers.loops.get_agent_for_request",
            new=AsyncMock(return_value=workspace),
        ),
        patch("qwenpaw.app.routers.loops.save_agent_config") as save,
        patch("qwenpaw.app.routers.loops.schedule_agent_reload") as reload,
    ):
        yield TestClient(app), save, reload


def test_loop_status_reports_active_mode_and_restores_context(
    client,
    workspace,
) -> None:
    """Status inspection uses the requested session without leaking it."""

    class PluginMode(AgentMode):
        name = "review"
        loop_entry = f"review"

        @staticmethod
        def commands():
            async def handler(_ctx, _args):
                return None

            return [CommandSpec(name="review", handler=handler)]

        @staticmethod
        def is_active(ctx):
            return (
                ctx.session_id == "session-a"
                and get_current_session_id() == "session-a"
            )

    workspace.plugins.register_mode(PluginMode(), workspace)

    response = client[0].get(
        "/api/loops/status",
        params={"session_id": "session-a"},
    )

    assert response.status_code == 200
    assert response.json()["state"] == "awaiting_user"
    assert response.json()["mode"]["id"] == "plugin:review"
    assert get_current_session_id() is None


@pytest.mark.parametrize(
    ("run_status", "expected_state"),
    [("running", "running"), ("idle", "awaiting_user")],
)
def test_loop_status_reports_chat_execution_phase(
    client,
    workspace,
    run_status,
    expected_state,
) -> None:
    """Chat execution and persistent mode lifecycle remain distinct."""

    class PluginMode(AgentMode):
        name = "review"
        loop_entry = f"review"

        @staticmethod
        def commands():
            async def handler(_ctx, _args):
                return None

            return [CommandSpec(name="review", handler=handler)]

        @staticmethod
        def is_active(_ctx):
            return True

    chat = SimpleNamespace(
        id="chat-a",
        loop_mode_id="default",
        session_id="session-a",
        user_id="user-a",
        channel="console",
    )
    workspace.plugins.register_mode(PluginMode(), workspace)
    workspace.chat_manager = SimpleNamespace(
        get_chat=AsyncMock(return_value=chat),
    )
    workspace.task_tracker = SimpleNamespace(
        get_status=AsyncMock(return_value=run_status),
    )
    workspace.session = SimpleNamespace(
        get_session_state_dict=AsyncMock(return_value={}),
    )

    response = client[0].get(
        "/api/loops/status",
        params={"chat_id": "chat-a"},
    )

    assert response.status_code == 200
    assert response.json()["state"] == expected_state
    assert response.json()["mode"]["id"] == "plugin:review"
    assert response.json()["selected_mode_id"] == "default"


def test_loop_status_treats_default_as_idle(client, workspace) -> None:
    """Default is the absence of an explicit persistent mode."""

    class DefaultMode(BuiltinDefaultMode):
        name = "default"

        @staticmethod
        def is_active(_ctx):
            return True

    workspace.plugins.register_mode(DefaultMode(), workspace)

    response = client[0].get(
        "/api/loops/status",
        params={"session_id": "session-a"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "state": "idle",
        "mode": None,
        "selected_mode_id": "default",
    }


@pytest.mark.asyncio
async def test_chat_loop_preference_survives_reload(
    client,
    workspace,
    tmp_path,
):
    """Creation, changes and reset persist independently of active loops."""
    path = tmp_path / "chats.json"
    manager = ChatManager(repo=JsonChatRepository(path))
    workspace.plugins.register_mode(MissionMode(), workspace)
    workspace.task_tracker = TaskTracker()
    workspace.session = SimpleNamespace(
        get_session_state_dict=AsyncMock(return_value={}),
    )
    first = await create_chat(
        ChatSpec(session_id="a", user_id="u", loop_mode_id="mission"),
        mgr=manager,
    )
    second = await create_chat(
        ChatSpec(session_id="b", user_id="u"),
        mgr=manager,
    )

    def selection(chat):
        workspace.chat_manager = ChatManager(repo=JsonChatRepository(path))
        response = client[0].get(
            "/api/loops/status",
            params={"chat_id": chat.id},
        )
        assert response.status_code == 200
        assert response.json()["state"] == "idle"
        assert response.json()["mode"] is None
        return response.json()["selected_mode_id"]

    assert selection(first) == "mission"
    assert selection(second) == "default"
    workspace.chat_manager = manager
    await update_chat(
        first.id,
        ChatUpdate(loop_mode_id="default"),
        workspace=workspace,
    )
    await update_chat(
        second.id,
        ChatUpdate(loop_mode_id="mission"),
        workspace=workspace,
    )
    await update_chat(
        second.id, ChatUpdate(name="renamed"), workspace=workspace
    )
    assert selection(first) == "default"
    assert selection(second) == "mission"
    workspace.plugins = WorkspacePlugins()
    assert selection(second) == "default"


@pytest.fixture
async def chat(workspace, tmp_path, client):
    workspace.task_tracker = TaskTracker()
    workspace.session = SafeJSONSession(str(tmp_path))
    workspace.chat_manager = ChatManager(
        repo=JsonChatRepository(tmp_path / "chats.json"),
    )
    workspace.plugins.register_mode(GoalMode(), workspace)
    app = client[0].app
    app.include_router(chats_api.router, prefix="/api")
    app.dependency_overrides[chats_api.get_workspace] = lambda: workspace
    return await workspace.chat_manager.create_chat(
        ChatSpec(session_id="s", user_id="u", channel="console"),
    )


@pytest.mark.parametrize("nested", [True, False])
async def test_exit_mission_preserves_history_and_files(
    client,
    workspace,
    chat,
    tmp_path,
    nested,
):
    mission = MissionMode()
    workspace.plugins.register_mode(mission, workspace)
    artifact = tmp_path / "prd.md"
    artifact.write_text("project plan")
    state = {
        "mode_state": {
            "mission": {"active": True, "loop_dir": str(tmp_path)},
            "other": {"value": 42},
        },
        "messages": ["history"],
    }
    catalog = TranscriptCatalog(tmp_path)
    try:
        catalog.write_runtime_state(
            session_id="s",
            user_id="u",
            channel="console",
            state={"agent": state} if nested else state,
        )
        workspace.session = DatabaseSession(
            catalog=catalog,
            legacy_save_dir=str(tmp_path / "legacy"),
        )
        if nested:
            mission.start_internal_mission("s", tmp_path)
        response = client[0].put(
            f"/api/chats/{chat.id}?expected_active_mode_id=mission",
            json={"loop_mode_id": "goal"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["loop_mode_id"] == "goal"
        snapshot = await workspace.session.get_session_state_dict(
            "s",
            "u",
            "console",
        )
        agent = snapshot["agent"] if nested else snapshot
        assert agent["mode_state"] == {"other": {"value": 42}}
        assert agent["messages"] == ["history"]
        assert artifact.read_text() == "project plan"
        status = client[0].get(
            "/api/loops/status", params={"chat_id": chat.id}
        )
        assert status.json() == {
            "state": "idle",
            "mode": None,
            "selected_mode_id": "goal",
        }
    finally:
        catalog.close()


@pytest.mark.parametrize("mode_id", ["goal", "advisor", "custom:quality"])
async def test_exit_only_target_session(client, workspace, chat, mode_id):
    workspace.config.advisor_mode = SimpleNamespace(enabled=True)
    advisor = AdvisorMode()
    store = LoopModeActivationStore()
    workspace.plugins.register_mode(advisor, workspace)
    workspace.plugins.register_mode(
        DeclarativeLoopMode(_mode(), store),
        workspace,
    )
    goal = workspace.plugins.modes[0]
    for session_id in ("s", "other"):
        if mode_id == "goal":
            goal.sessions[session_id] = GoalSession(goal="test")
        elif mode_id == "advisor":
            advisor.session_state(session_id).override = True
        else:
            store.activate(session_id, "quality")
    response = client[0].put(
        f"/api/chats/{chat.id}",
        params={"expected_active_mode_id": mode_id},
        json={"loop_mode_id": "default"},
    )
    assert response.status_code == 200, response.text
    for session_id, expected in (("s", "idle"), ("other", "awaiting_user")):
        status = client[0].get(
            "/api/loops/status",
            params={"session_id": session_id},
        )
        assert status.json()["state"] == expected
    assert get_current_session_id() is None


async def test_stale_or_invalid_switch_keeps_waiting_goal(
    client,
    workspace,
    chat,
):
    goal = workspace.plugins.modes[0]
    session = goal.sessions["s"] = GoalSession(goal="keep")
    for params, target, code in (
        ({}, "default", 409),
        ({"expected_active_mode_id": "mission"}, "default", 409),
        ({"expected_active_mode_id": "goal"}, "missing", 422),
        ({"expected_active_mode_id": "goal"}, "goal", 200),
    ):
        response = client[0].put(
            f"/api/chats/{chat.id}",
            params=params,
            json={"loop_mode_id": target},
        )
        assert response.status_code == code
        assert goal.sessions["s"] is session


@pytest.mark.parametrize("supports_exit", [True, False])
async def test_plugin_exit_or_rollback(client, workspace, chat, supports_exit):
    class ReviewMode(AgentMode):
        name = "review"
        loop_entry = "review"
        active = True

        def commands(self):
            return [CommandSpec(name="review", handler=AsyncMock())]

        def is_active(self, ctx):
            return self.active

        async def on_conversation_reset(self, ctx):
            assert ctx.session_id == get_current_session_id() == "s"
            assert ctx.request.user_id == "u"
            assert ctx.request.channel == "console"
            assert ctx.agent_id == "default"
            ctx.mode_state[self.name].clear()
            if supports_exit:
                self.active = False

    workspace.plugins.register_mode(ReviewMode(), workspace)
    await workspace.session.update_session_state(
        "s",
        ["mode_state", "review"],
        {"step": 2},
        "u",
        "console",
    )
    response = client[0].put(
        f"/api/chats/{chat.id}",
        params={"expected_active_mode_id": "plugin:review"},
        json={"loop_mode_id": "goal"},
    )
    assert response.status_code == (200 if supports_exit else 409)
    updated = await workspace.chat_manager.get_chat(chat.id)
    assert updated.loop_mode_id == ("goal" if supports_exit else "default")
    saved = await workspace.session.get_session_state_dict("s", "u", "console")
    assert saved["mode_state"] == (
        {} if supports_exit else {"review": {"step": 2}}
    )


async def test_switch_excludes_runs_and_session_writers(workspace, chat):
    tracker = workspace.task_tracker
    identity = ("s", "u", "console")

    async def choose_goal():
        return await update_chat(
            chat.id,
            ChatUpdate(loop_mode_id="goal"),
            workspace=workspace,
        )

    done = asyncio.Event()
    task = tracker.start_background_task(
        chat.id,
        lambda: asyncio.create_task(done.wait()),
    )
    try:
        with pytest.raises(HTTPException) as error:
            await choose_goal()
        assert error.value.status_code == 409
        assert not task.done()
    finally:
        done.set()
        await task
    async with tracker.session_execution(
        identity, AsyncMock(return_value=True)
    ):
        with pytest.raises(HTTPException) as error:
            await choose_goal()
        assert error.value.status_code == 409
    async with tracker.reserve_idle_session(chat.id, identity):
        with pytest.raises(RunUnavailableError, match="busy"):
            await tracker.attach_or_start(chat.id, None, AsyncMock())
        with pytest.raises(RunUnavailableError):
            async with tracker.session_execution(
                identity, AsyncMock(return_value=True)
            ):
                pytest.fail("writer admitted during switch")
        with pytest.raises(RunUnavailableError):
            tracker.start_background_task(
                chat.id, lambda: pytest.fail("started")
            )
    assert (await choose_goal()).loop_mode_id == "goal"


async def test_failed_snapshot_write_keeps_mission(workspace, chat):
    workspace.plugins.register_mode(MissionMode(), workspace)
    await workspace.session.update_session_state(
        "s",
        ["agent", "mode_state", "mission"],
        {"active": True},
        "u",
        "console",
    )
    with (
        patch.object(
            workspace.session, "update_session_state", side_effect=OSError
        ),
        pytest.raises(OSError),
    ):
        await update_chat(
            chat.id,
            ChatUpdate(loop_mode_id="goal"),
            workspace=workspace,
            expected_active_mode_id="mission",
        )
    assert (
        await workspace.chat_manager.get_chat(chat.id)
    ).loop_mode_id == "default"
    saved = await workspace.session.get_session_state_dict("s", "u", "console")
    assert saved["agent"]["mode_state"]["mission"]["active"]


def test_loop_status_restores_stage_one_mission(client, workspace) -> None:
    """Persisted Mission Stage 1 remains visible after mode reload."""
    chat = SimpleNamespace(
        id="chat-a",
        loop_mode_id="default",
        session_id="session-a",
        user_id="user-a",
        channel="console",
    )
    workspace.plugins.register_mode(MissionMode(), workspace)
    workspace.chat_manager = SimpleNamespace(
        get_chat=AsyncMock(return_value=chat),
    )
    workspace.task_tracker = SimpleNamespace(
        get_status=AsyncMock(return_value="idle"),
    )
    workspace.session = SimpleNamespace(
        get_session_state_dict=AsyncMock(
            return_value={
                "agent": {
                    "mode_state": {
                        "mission": {
                            "active": True,
                            "loop_dir": "/tmp/mission-stage-one",
                            "phase": "prd_generation",
                        },
                    },
                },
            },
        ),
    )

    response = client[0].get(
        "/api/loops/status",
        params={"chat_id": "chat-a"},
    )

    assert response.status_code == 200
    assert response.json()["state"] == "awaiting_user"
    assert response.json()["mode"]["id"] == "mission"


def test_loop_status_reports_custom_mode(client, workspace) -> None:
    """Declarative custom activation is exposed with its original copy."""
    config = _mode()
    store = LoopModeActivationStore()
    custom_mode = DeclarativeLoopMode(config, store)
    store.activate("session-a", config.id)
    workspace.config.running.loop.custom_modes = [config]
    workspace.plugins.register_mode(custom_mode, workspace)

    response = client[0].get(
        "/api/loops/status",
        params={"session_id": "session-a"},
    )

    assert response.status_code == 200
    assert response.json()["mode"] == {
        "id": "custom:quality",
        "name": "Quality",
        "slash_command": "quality",
        "description": "",
        "source": "custom",
        "name_i18n": None,
        "description_i18n": None,
    }


def test_create_custom_mode_persists_and_schedules_reload(client) -> None:
    test_client, save, reload = client

    response = test_client.post(
        "/api/loops/custom",
        json=_mode().model_dump(),
    )

    assert response.status_code == 201, response.text
    save.assert_called_once()
    reload.assert_called_once()


def test_duplicate_custom_mode_is_available_immediately(
    client,
    workspace,
) -> None:
    """Copies with active gates remain available to the current agent."""
    workspace.config.running.loop.custom_modes = [_mode()]

    response = client[0].post("/api/loops/custom/quality/duplicate")

    assert response.status_code == 201, response.text
    assert response.json()["enabled"] is True


def test_duplicate_custom_mode_keeps_fields_within_limits(
    client,
    workspace,
) -> None:
    """Boundary-length source values produce a valid persisted copy."""
    source = CustomLoopModeConfig(
        id="a" * 64,
        name="N" * 80,
        slash_command="b" * 64,
        enabled=False,
    )
    workspace.config.running.loop.custom_modes = [source]

    response = client[0].post(
        f"/api/loops/custom/{source.id}/duplicate",
    )

    assert response.status_code == 201, response.text
    duplicate = CustomLoopModeConfig.model_validate(response.json())
    assert len(duplicate.id) <= 64
    assert len(duplicate.name) <= 80
    assert len(duplicate.slash_command) <= 64


def test_create_rejects_unknown_gate_even_when_disabled(client) -> None:
    test_client, save, reload = client
    payload = _mode().model_dump()
    payload["enabled"] = False
    payload["gates"][0]["enabled"] = False
    payload["gates"][0]["type"] = "user_python_gate"

    response = test_client.post("/api/loops/custom", json=payload)

    assert response.status_code == 422
    assert "Unknown built-in gate type" in response.json()["detail"]
    save.assert_not_called()
    reload.assert_not_called()


def test_create_rejects_registered_command(client, workspace) -> None:
    test_client, save, _ = client
    workspace.plugins.slash_command_registry.register(
        CommandSpec(name=f"quality", handler=AsyncMock()),
    )

    response = test_client.post(
        "/api/loops/custom",
        json=_mode().model_dump(),
    )

    assert response.status_code == 409
    save.assert_not_called()


def test_create_rejects_duplicate_normalized_name(client, workspace) -> None:
    """The persistence API rejects ambiguous display names."""
    test_client, save, reload = client
    workspace.config.running.loop.custom_modes = [_mode()]
    duplicate = _mode("quality-copy")
    duplicate.name = " quality "

    response = test_client.post(
        "/api/loops/custom",
        json=duplicate.model_dump(),
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Mode name exists"
    save.assert_not_called()
    reload.assert_not_called()


def test_create_rejects_unicode_casefold_name(client, workspace) -> None:
    """Save-time uniqueness matches reload-time Unicode normalization."""
    test_client, save, reload = client
    existing = _mode()
    existing.name = "Straße"
    workspace.config.running.loop.custom_modes = [existing]
    duplicate = _mode("quality-copy")
    duplicate.name = "STRASSE"

    response = test_client.post(
        "/api/loops/custom",
        json=duplicate.model_dump(),
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Mode name exists"
    save.assert_not_called()
    reload.assert_not_called()


def test_loop_catalog_lists_advisor_mode(client, workspace) -> None:
    """Advisor Mode is selectable from the composer like /goal once it is
    switched on for the agent."""
    from qwenpaw.config.config import AgentProfileConfig
    from qwenpaw.modes.advisor import AdvisorMode

    cfg = AgentProfileConfig(id="default", name="Agent")
    cfg.running = workspace.config.running
    cfg.advisor_mode.enabled = True
    workspace.config = cfg
    workspace.plugins.register_mode(AdvisorMode(), workspace)

    response = client[0].get("/api/loops")

    assert response.status_code == 200
    advisor = next(m for m in response.json() if m["id"] == "advisor")
    assert advisor["slash_command"] == "advisor"
    assert advisor["name"] == "advisor"
    assert (
        advisor["source"] == "builtin"
    ), "bundled mode, listed with built-ins"


def test_loop_catalog_hides_modes_switched_off_for_the_agent(
    client,
    workspace,
) -> None:
    """Advisor is offered in the composer only once it is switched on for
    the agent."""
    from qwenpaw.config.config import AgentProfileConfig
    from qwenpaw.modes.advisor import AdvisorMode

    cfg = AgentProfileConfig(id="default", name="Agent")
    cfg.running = workspace.config.running
    workspace.config = cfg
    workspace.plugins.register_mode(AdvisorMode(), workspace)

    ids = [m["id"] for m in client[0].get("/api/loops").json()]
    assert "advisor" not in ids, "off by default"

    cfg.advisor_mode.enabled = True
    ids = [m["id"] for m in client[0].get("/api/loops").json()]
    assert "advisor" in ids
