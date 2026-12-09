# -*- coding: utf-8 -*-
"""Unit tests for Phase 4 unified config dispatch, dedup, and collisions."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from qwenpaw.app import agent_config_watcher as watcher_module
from qwenpaw.app.channels.base import BaseChannel
from qwenpaw.app.channels.config_apply import (
    ChannelApplyStatus,
    canonicalize_channel_config,
)
from qwenpaw.app.channels.manager import ChannelManager
from qwenpaw.app.multi_agent_manager import MultiAgentManager
from qwenpaw.app.routers import config as config_router
from qwenpaw.app.task_tracker import TaskTracker
from qwenpaw.config.config import (
    AgentProfileConfig,
    ChannelConfig,
    HeartbeatConfig,
    QQConfig,
)
from tests.channel_support.process import eventually


class _ControllableChannel(BaseChannel):
    """Minimal controllable channel for MultiAgentManager dispatch tests."""

    def __init__(
        self,
        channel_key: str,
        config: dict[str, Any],
        process,
        *,
        generation: int = 1,
        on_consume=None,
    ):
        super().__init__(
            process=process,
            access_control_group=bool(
                config.get("access_control_group", False),
            ),
        )
        self.channel = channel_key
        self.enabled = bool(config.get("enabled", True))
        self.config = dict(config)
        self.generation = generation
        self.started = False
        self.stopped = False
        self._on_consume = on_consume

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def send(self, to_handle: str, text: str, meta=None) -> None:
        return None

    async def consume_one(self, payload: Any) -> None:
        if self._on_consume is not None:
            await self._on_consume(self, payload)

    async def _consume_one_request(self, payload: Any) -> None:
        await self.consume_one(payload)


def _agent_profile(
    *,
    qq_app_id: str = "v1",
    qq_enabled: bool = True,
    qq_acl_group: bool = False,
    heartbeat_enabled: bool = False,
) -> AgentProfileConfig:
    profile = AgentProfileConfig(
        id="agent",
        name="Agent",
        channels=ChannelConfig(
            qq=QQConfig(
                enabled=qq_enabled,
                app_id=qq_app_id,
                access_control_group=qq_acl_group,
            ),
        ),
        heartbeat=HeartbeatConfig(enabled=heartbeat_enabled),
    )
    profile.running.light_context_config.strategy = "native"
    return profile


def _mock_workspace(
    profile: AgentProfileConfig,
    manager: ChannelManager | None,
) -> MagicMock:
    ws = MagicMock()
    ws.agent_id = profile.id
    ws._config = profile
    ws.config = profile
    ws.channel_manager = manager
    ws.task_tracker = TaskTracker()
    ws.workspace_dir = "/tmp/ws/agent"
    ws.start = AsyncMock()
    ws.stop = AsyncMock()
    ws.start_history_retention = AsyncMock()
    ws.cancel_active_requests = AsyncMock()
    ws.set_manager = MagicMock()
    ws.set_task_tracker = MagicMock()
    ws.set_reusable_components = AsyncMock()
    ws.driver_manager = None
    ws._service_manager.services.get.return_value = None
    ws._service_manager.get_reusable_services.return_value = {}
    if manager is not None:
        manager.set_workspace(ws)
    return ws


@pytest.mark.asyncio
async def test_api_and_watcher_dedup_no_generation_bump(
    tmp_path,
    monkeypatch,
):
    """API save + watcher poll dedup cleanly with zero generation bump."""
    qq_started = asyncio.Event()
    qq_release = asyncio.Event()
    gen_counter = {"qq": 1}

    async def on_consume(ch: _ControllableChannel, _payload: Any) -> None:
        if ch.generation == 1:
            qq_started.set()
            await qq_release.wait()

    async def dummy_process(_req):
        if False:
            yield None

    initial_profile = _agent_profile(qq_app_id="v1")
    disk_state = {"profile": initial_profile}

    qq_v1 = _ControllableChannel(
        "qq",
        initial_profile.channels.qq.model_dump(),
        dummy_process,
        generation=1,
        on_consume=on_consume,
    )
    cm = ChannelManager([qq_v1])
    cm._process = dummy_process
    cm._applied_channel_configs = {
        "qq": canonicalize_channel_config(initial_profile.channels.qq),
        "console": canonicalize_channel_config(
            initial_profile.channels.console,
        ),
    }

    mgr = MultiAgentManager()
    ws = _mock_workspace(initial_profile, cm)
    ws._manager = mgr
    mgr.agents["agent"] = ws
    mgr._record_applied_workspace_config("agent", ws)
    reload_spy = AsyncMock(return_value=True)
    monkeypatch.setattr(mgr, "reload_agent", reload_spy)
    monkeypatch.setattr(
        "qwenpaw.app.multi_agent_manager.load_agent_config",
        lambda _aid: disk_state["profile"],
    )
    monkeypatch.setattr(
        "qwenpaw.app.multi_agent_manager.load_config",
        lambda: SimpleNamespace(show_tool_details=True),
    )

    def fake_instantiate(key, workspace_config, **_kwargs):
        raw = workspace_config.channels[key]
        gen_counter[key] = gen_counter.get(key, 1) + 1
        return _ControllableChannel(
            key,
            raw,
            dummy_process,
            generation=gen_counter[key],
            on_consume=on_consume,
        )

    monkeypatch.setattr(
        "qwenpaw.app.channels.manager.instantiate_channel",
        fake_instantiate,
    )
    monkeypatch.setattr(
        "qwenpaw.app.channels.registry.selected_process_channels",
        lambda: frozenset(),
    )

    config_path = tmp_path / "agent.json"
    config_path.write_text('{"rev": 1}', encoding="utf-8")
    watcher = watcher_module.AgentConfigWatcher("agent", tmp_path, ws)
    monkeypatch.setattr(
        watcher_module,
        "load_agent_config",
        lambda _aid: disk_state["profile"],
    )
    await watcher._snapshot()

    await cm.start_all()
    await eventually(lambda: qq_v1.started)
    try:
        # Make QQ busy so Layer B enters waiting_drain.
        await cm._queue_manager.enqueue(
            "qq",
            "qq:s1",
            20,
            {"session_id": "qq:s1", "text": "busy"},
        )
        await qq_started.wait()

        # Save #1 via API (app_id="v2").
        disk_state["profile"] = _agent_profile(qq_app_id="v2")
        config_path.write_text('{"rev": 2}', encoding="utf-8")
        res_api = await mgr.apply_agent_config_change(
            "agent",
            reason="api",
            target_channels={"qq"},
        )
        assert res_api == "channel_applied"
        assert mgr._config_generations.get("agent", 0) == 0
        reload_spy.assert_not_awaited()

        # Watcher polls the same disk write -> deduped to noop, stays enabled!
        await watcher._check()
        assert watcher._disabled is False
        assert mgr._config_generations.get("agent", 0) == 0
        reload_spy.assert_not_awaited()

        # Acceptance 3: Save #2 via API (app_id="v3") while still busy ->
        # coalesced, and watcher poll for v3 is also noop.
        disk_state["profile"] = _agent_profile(qq_app_id="v3")
        config_path.write_text('{"rev": 3}', encoding="utf-8")
        res_api_2 = await mgr.apply_agent_config_change(
            "agent",
            reason="api",
            target_channels={"qq"},
        )
        assert res_api_2 == "channel_applied"
        await watcher._check()
        assert watcher._disabled is False

        # Release busy turn -> final running QQ must have app_id == "v3".
        qq_release.set()
        await eventually(
            lambda: cm.get_config_apply_status("qq")["state"] == "applied",
            timeout=5.0,
        )
        qq_final = await cm.get_channel("qq")
        assert qq_final is not None and qq_final.config["app_id"] == "v3"
        assert mgr._config_generations.get("agent", 0) == 0
    finally:
        qq_release.set()
        await cm.stop_all()


@pytest.mark.asyncio
async def test_full_reload_and_single_channel_collision_both_directions(
    monkeypatch,
):
    """Both collision directions guarantee final state matches latest save."""
    qq_started = asyncio.Event()
    qq_release = asyncio.Event()

    async def on_consume(_ch, _payload):
        qq_started.set()
        await qq_release.wait()

    async def dummy_process(_req):
        if False:
            yield None

    profile_v1 = _agent_profile(qq_app_id="v1", heartbeat_enabled=False)
    qq_v1 = _ControllableChannel(
        "qq",
        profile_v1.channels.qq.model_dump(),
        dummy_process,
        on_consume=on_consume,
    )
    cm = ChannelManager([qq_v1])
    cm._process = dummy_process
    cm._applied_channel_configs = {
        "qq": canonicalize_channel_config(profile_v1.channels.qq),
        "console": canonicalize_channel_config(profile_v1.channels.console),
    }

    mgr = MultiAgentManager()
    ws_old = _mock_workspace(profile_v1, cm)
    ws_old._manager = mgr
    mgr.agents["agent"] = ws_old
    mgr._record_applied_workspace_config("agent", ws_old)

    disk_state = {"profile": profile_v1}
    monkeypatch.setattr(
        "qwenpaw.app.multi_agent_manager.load_agent_config",
        lambda _aid: disk_state["profile"],
    )
    fake_root_cfg = SimpleNamespace(
        show_tool_details=True,
        agents=SimpleNamespace(
            profiles={"agent": SimpleNamespace(workspace_dir="/tmp/ws/agent")},
        ),
    )
    monkeypatch.setattr(
        "qwenpaw.app.multi_agent_manager.load_config",
        lambda: fake_root_cfg,
    )
    monkeypatch.setattr(mgr, "_graceful_stop_old_instance", AsyncMock())
    monkeypatch.setattr(
        mgr,
        "_mark_rejected_reusable_services_for_cleanup",
        MagicMock(),
    )

    await cm.start_all()
    await eventually(lambda: qq_v1.started)
    try:
        # Direction A: single-channel waiting_drain -> non-channel change
        # cancels the pending single-channel task and runs full reload.
        await cm._queue_manager.enqueue(
            "qq",
            "qq:s1",
            20,
            {"session_id": "qq:s1", "text": "busy"},
        )
        await qq_started.wait()
        disk_state["profile"] = _agent_profile(
            qq_app_id="v2",
            heartbeat_enabled=False,
        )
        assert (
            await mgr.apply_agent_config_change(
                "agent",
                target_channels={"qq"},
            )
            == "channel_applied"
        )
        assert cm.has_pending_config_applies()

        # Non-channel heartbeat changes -> full reload cancels single-channel.
        profile_v3 = _agent_profile(qq_app_id="v2", heartbeat_enabled=True)
        disk_state["profile"] = profile_v3
        ws_reloaded = _mock_workspace(profile_v3, None)
        mgr._create_workspace = lambda **_kwargs: ws_reloaded
        qq_release.set()

        outcome = await mgr.apply_agent_config_change("agent", reason="api")
        assert outcome == "reloaded"
        assert not cm.has_pending_config_applies()
        assert mgr.agents["agent"] is ws_reloaded

        # Direction B: full reload mid-build -> pure channel save invalidates
        # stale reload and serializes a fresh reload with latest config.
        build_gate = asyncio.Event()
        stale_ws = _mock_workspace(profile_v3, None)

        async def gated_start():
            await build_gate.wait()

        stale_ws.start = gated_start
        profile_v4 = _agent_profile(qq_app_id="v4", heartbeat_enabled=True)
        fresh_ws = _mock_workspace(profile_v4, None)
        created = [stale_ws, fresh_ws]
        mgr._create_workspace = lambda **_kwargs: created.pop(0)

        reload_task = asyncio.create_task(mgr.reload_agent("agent"))
        await asyncio.sleep(0)
        assert mgr._reloading_agents.get("agent", 0) == 1

        disk_state["profile"] = profile_v4
        channel_save_task = asyncio.create_task(
            mgr.apply_agent_config_change(
                "agent",
                reason="api",
                target_channels={"qq"},
            ),
        )
        await asyncio.sleep(0)
        build_gate.set()

        assert await reload_task is False
        assert await channel_save_task == "reloaded"
        assert mgr.agents["agent"] is fresh_ws
    finally:
        qq_release.set()
        await cm.stop_all()


@pytest.mark.asyncio
async def test_lifecycle_guards_cancel_pending_channel_applies(monkeypatch):
    """reserve_agent_restore/uninstall and stop_agent cancel pending waits."""
    qq_started = asyncio.Event()
    qq_release = asyncio.Event()

    async def on_consume(_ch, _payload):
        qq_started.set()
        await qq_release.wait()

    async def dummy_process(_req):
        if False:
            yield None

    profile_v1 = _agent_profile(qq_app_id="v1")
    qq_v1 = _ControllableChannel(
        "qq",
        profile_v1.channels.qq.model_dump(),
        dummy_process,
        on_consume=on_consume,
    )
    cm = ChannelManager([qq_v1])
    cm._process = dummy_process
    cm._applied_channel_configs = {
        "qq": canonicalize_channel_config(profile_v1.channels.qq),
        "console": canonicalize_channel_config(profile_v1.channels.console),
    }
    mgr = MultiAgentManager()
    ws = _mock_workspace(profile_v1, cm)
    ws._manager = mgr
    mgr.agents["agent"] = ws
    mgr._record_applied_workspace_config("agent", ws)

    profile_v2 = _agent_profile(qq_app_id="v2")
    monkeypatch.setattr(
        "qwenpaw.app.multi_agent_manager.load_agent_config",
        lambda _aid: profile_v2,
    )
    monkeypatch.setattr(
        "qwenpaw.app.multi_agent_manager.load_config",
        lambda: SimpleNamespace(show_tool_details=True),
    )

    await cm.start_all()
    await eventually(lambda: qq_v1.started)
    try:
        await cm._queue_manager.enqueue(
            "qq",
            "qq:s1",
            20,
            {"session_id": "qq:s1", "text": "busy"},
        )
        await qq_started.wait()
        assert (
            await mgr.apply_agent_config_change(
                "agent",
                target_channels={"qq"},
            )
            == "channel_applied"
        )
        assert cm.has_pending_config_applies()

        # reserve_agent_restore cancels pending single-channel apply tasks.
        mgr.reserve_agent_restore(["agent"])
        await eventually(lambda: not cm.has_pending_config_applies())
        mgr.release_agent_restore(["agent"])

        # Re-schedule and verify reserve_agent_uninstall also cancels.
        assert (
            await mgr.apply_agent_config_change(
                "agent",
                target_channels={"qq"},
            )
            == "channel_applied"
        )
        assert cm.has_pending_config_applies()
        mgr.reserve_agent_uninstall(["agent"])
        await eventually(lambda: not cm.has_pending_config_applies())
        mgr.release_agent_uninstall(["agent"])
    finally:
        qq_release.set()
        await cm.stop_all()


@pytest.mark.asyncio
async def test_channel_schemas_exposes_config_apply_status(monkeypatch):
    """GET /config/channels/schemas attaches per-channel config_apply state."""
    cm = ChannelManager([])
    cm._config_apply_statuses["qq"] = ChannelApplyStatus(
        state="waiting_drain",
        mode="graceful_replace",
        deadline_at=1234567890.0,
    )
    fake_agent = SimpleNamespace(
        agent_id="default",
        config=_agent_profile(),
        channel_manager=cm,
        workspace_dir=None,
    )
    fake_request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(plugin_loader=None)),
    )

    monkeypatch.setattr(
        "qwenpaw.app.agent_context.get_agent_for_request",
        AsyncMock(return_value=fake_agent),
    )
    monkeypatch.setattr(
        config_router,
        "get_configurable_channel_catalog_async",
        AsyncMock(
            return_value={
                "qq": {"plugin_id": "qq", "process_mode": "runner_process"},
                "console": {"plugin_id": "console", "process_mode": "in_proc"},
            },
        ),
    )

    schemas = await config_router.list_channel_schemas(fake_request)
    assert schemas["qq"]["config_apply"]["state"] == "waiting_drain"
    assert schemas["qq"]["config_apply"]["deadline_at"] == 1234567890.0
    assert schemas["console"]["config_apply"]["state"] == "idle"
