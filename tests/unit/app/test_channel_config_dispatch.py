# -*- coding: utf-8 -*-
"""Unit tests for Phase 4 unified config dispatch, dedup, and collisions."""

from __future__ import annotations

import asyncio
import threading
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
    *,
    workspace_dir: str = "",
) -> MagicMock:
    ws = MagicMock()
    ws.agent_id = profile.id
    ws._config = profile
    ws.config = profile
    ws.channel_manager = manager
    ws.task_tracker = TaskTracker()
    ws.workspace_dir = workspace_dir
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
    ws = _mock_workspace(initial_profile, cm, workspace_dir=str(tmp_path))
    ws._manager = mgr
    mgr.agents["agent"] = ws
    mgr._record_applied_workspace_config("agent", ws)
    reload_spy = AsyncMock(return_value=True)
    monkeypatch.setattr(mgr, "reload_agent", reload_spy)
    dispatch_calls: list[tuple[str, str]] = []
    orig_apply = mgr.apply_agent_config_change

    async def spy_apply(*args, **kwargs):
        outcome = await orig_apply(*args, **kwargs)
        dispatch_calls.append((kwargs.get("reason", "api"), outcome))
        return outcome

    monkeypatch.setattr(mgr, "apply_agent_config_change", spy_apply)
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

        # Save #1 via API (app_id="v2"). Use distinct file lengths so the
        # watcher fingerprint always changes even within coarse mtime ticks.
        disk_state["profile"] = _agent_profile(qq_app_id="v2")
        config_path.write_text('{"rev": 2, "pad": "aa"}', encoding="utf-8")
        res_api = await mgr.apply_agent_config_change(
            "agent",
            reason="api",
            target_channels={"qq"},
        )
        assert res_api == "channel_applied"
        assert mgr._config_generations.get("agent", 0) == 0
        reload_spy.assert_not_awaited()

        # Watcher polls the same disk write -> genuinely dispatches & dedups!
        await watcher._check()
        assert dispatch_calls[-1] == ("watcher", "noop")
        assert watcher._disabled is False
        assert mgr._config_generations.get("agent", 0) == 0
        reload_spy.assert_not_awaited()

        # Acceptance 3: Save #2 via API (app_id="v3") while still busy ->
        # coalesced, and watcher poll for v3 is also deduped to noop.
        disk_state["profile"] = _agent_profile(qq_app_id="v3")
        config_path.write_text(
            '{"rev": 3, "pad": "bbbbbbbb"}',
            encoding="utf-8",
        )
        res_api_2 = await mgr.apply_agent_config_change(
            "agent",
            reason="api",
            target_channels={"qq"},
        )
        assert res_api_2 == "channel_applied"
        await watcher._check()
        assert dispatch_calls[-1] == ("watcher", "noop")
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
    tmp_path,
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
    ws_old = _mock_workspace(profile_v1, cm, workspace_dir=str(tmp_path))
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
            profiles={
                "agent": SimpleNamespace(workspace_dir=str(tmp_path)),
            },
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
        ws_reloaded = _mock_workspace(
            profile_v3,
            None,
            workspace_dir=str(tmp_path),
        )
        mgr._create_workspace = lambda **_kwargs: ws_reloaded
        qq_release.set()

        outcome = await mgr.apply_agent_config_change("agent", reason="api")
        assert outcome == "reloaded"
        assert not cm.has_pending_config_applies()
        assert mgr.agents["agent"] is ws_reloaded

        # Direction B: full reload mid-build -> pure channel save invalidates
        # stale reload and serializes a fresh reload with latest config.
        build_gate = asyncio.Event()
        stale_ws = _mock_workspace(
            profile_v3,
            None,
            workspace_dir=str(tmp_path),
        )

        async def gated_start():
            await build_gate.wait()

        stale_ws.start = gated_start
        profile_v4 = _agent_profile(qq_app_id="v4", heartbeat_enabled=True)
        fresh_ws = _mock_workspace(
            profile_v4,
            None,
            workspace_dir=str(tmp_path),
        )
        created = [stale_ws, fresh_ws]
        mgr._create_workspace = lambda **_kwargs: created.pop(0)

        reload_task = asyncio.create_task(mgr.reload_agent("agent"))
        await asyncio.sleep(0)
        assert mgr._reloading_agents.get("agent", 0) == 1
        gen_before = mgr._config_generations.get("agent", 0)

        disk_state["profile"] = profile_v4
        channel_save_task = asyncio.create_task(
            mgr.apply_agent_config_change(
                "agent",
                reason="api",
                target_channels={"qq"},
            ),
        )
        await eventually(
            lambda: mgr._config_generations.get("agent", 0) > gen_before,
            timeout=3.0,
        )
        build_gate.set()

        assert await reload_task is False
        assert await channel_save_task == "reloaded"
        assert mgr.agents["agent"] is fresh_ws
    finally:
        qq_release.set()
        await cm.stop_all()


@pytest.mark.asyncio
async def test_lifecycle_guards_cancel_pending_channel_applies(
    tmp_path,
    monkeypatch,
):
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
    ws = _mock_workspace(profile_v1, cm, workspace_dir=str(tmp_path))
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


@pytest.mark.asyncio
async def test_watcher_full_reload_does_not_deadlock_and_releases_lock(
    tmp_path,
    monkeypatch,
):
    """Blocker 1: real watcher.start() -> heartbeat edit -> reload commits cleanly."""
    config_path = tmp_path / "agent.json"
    config_path.write_text('{"hb": false}', encoding="utf-8")
    profile_v1 = _agent_profile(heartbeat_enabled=False)
    profile_v2 = _agent_profile(heartbeat_enabled=True)
    profile_v3 = _agent_profile(heartbeat_enabled=False)
    disk_state = {"profile": profile_v1}

    mgr = MultiAgentManager()
    ws_old = _mock_workspace(profile_v1, None, workspace_dir=str(tmp_path))
    ws_old._manager = mgr
    watcher = watcher_module.AgentConfigWatcher(
        "agent",
        tmp_path,
        ws_old,
        poll_interval=0.05,
    )
    # Register old watcher on ws_old so _complete_reload_handoff calls stop()!
    ws_old._service_manager.services = {"agent_config_watcher": watcher}
    mgr.agents["agent"] = ws_old
    mgr._record_applied_workspace_config("agent", ws_old)

    ws_new = _mock_workspace(profile_v2, None, workspace_dir=str(tmp_path))
    ws_new._manager = mgr
    ws_third = _mock_workspace(profile_v3, None, workspace_dir=str(tmp_path))
    ws_third._manager = mgr
    candidates = [ws_new, ws_third]
    mgr._create_workspace = lambda **_kwargs: candidates.pop(0)

    monkeypatch.setattr(
        watcher_module,
        "load_agent_config",
        lambda _aid: disk_state["profile"],
    )
    monkeypatch.setattr(
        "qwenpaw.app.multi_agent_manager.load_agent_config",
        lambda _aid: disk_state["profile"],
    )
    fake_root_cfg = SimpleNamespace(
        show_tool_details=True,
        agents=SimpleNamespace(
            profiles={
                "agent": SimpleNamespace(workspace_dir=str(tmp_path)),
            },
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

    await watcher.start()
    try:
        # Edit heartbeat on disk; real poll loop triggers full reload.
        disk_state["profile"] = profile_v2
        config_path.write_text('{"hb": true, "pad": "1234"}', encoding="utf-8")

        await eventually(
            lambda: mgr.agents.get("agent") is ws_new,
            timeout=5.0,
        )
        await eventually(
            lambda: watcher._disabled
            and not mgr._operation_locks["agent"].locked(),
            timeout=5.0,
        )

        # Second save after reload must also succeed without hanging.
        disk_state["profile"] = profile_v3
        config_path.write_text(
            '{"hb": false, "pad": "12345678"}',
            encoding="utf-8",
        )
        outcome = await asyncio.wait_for(
            mgr.apply_agent_config_change("agent", reason="api"),
            timeout=5.0,
        )
        assert outcome == "reloaded"
        assert mgr.agents.get("agent") is ws_third
        assert not mgr._operation_locks["agent"].locked()
    finally:
        await watcher.stop()


@pytest.mark.asyncio
async def test_watcher_observes_next_edit_after_failed_reload_candidate(
    tmp_path,
    monkeypatch,
):
    """Blocker 1b: failed candidate leaves old watcher alive for next edit."""
    config_path = tmp_path / "agent.json"
    config_path.write_text('{"hb": false}', encoding="utf-8")
    profile_v1 = _agent_profile(heartbeat_enabled=False)
    profile_v2 = _agent_profile(heartbeat_enabled=True)
    disk_state = {"profile": profile_v1}

    mgr = MultiAgentManager()
    ws_old = _mock_workspace(profile_v1, None, workspace_dir=str(tmp_path))
    ws_old._manager = mgr
    watcher = watcher_module.AgentConfigWatcher(
        "agent",
        tmp_path,
        ws_old,
        poll_interval=0.05,
    )
    ws_old._service_manager.services = {"agent_config_watcher": watcher}
    mgr.agents["agent"] = ws_old
    mgr._record_applied_workspace_config("agent", ws_old)

    ws_fail = _mock_workspace(profile_v2, None, workspace_dir=str(tmp_path))
    ws_fail.start = AsyncMock(side_effect=RuntimeError("CANDIDATE_BOOM"))
    ws_ok = _mock_workspace(profile_v2, None, workspace_dir=str(tmp_path))
    candidates = [ws_fail, ws_ok]
    mgr._create_workspace = lambda **_kwargs: candidates.pop(0)

    monkeypatch.setattr(
        watcher_module,
        "load_agent_config",
        lambda _aid: disk_state["profile"],
    )
    monkeypatch.setattr(
        "qwenpaw.app.multi_agent_manager.load_agent_config",
        lambda _aid: disk_state["profile"],
    )
    fake_root_cfg = SimpleNamespace(
        show_tool_details=True,
        agents=SimpleNamespace(
            profiles={
                "agent": SimpleNamespace(workspace_dir=str(tmp_path)),
            },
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

    await watcher.start()
    try:
        # First edit fails candidate startup -> old watcher stays active.
        disk_state["profile"] = profile_v2
        config_path.write_text('{"hb": true, "try": 1}', encoding="utf-8")
        await eventually(lambda: len(candidates) == 1, timeout=5.0)
        await eventually(
            lambda: not mgr._is_reload_in_progress("agent"),
            timeout=5.0,
        )
        assert mgr.agents["agent"] is ws_old
        assert watcher._disabled is False

        # Second edit is observed by the surviving old watcher and succeeds.
        config_path.write_text(
            '{"hb": true, "try": 2, "more": "ok"}',
            encoding="utf-8",
        )
        await eventually(lambda: mgr.agents["agent"] is ws_ok, timeout=5.0)
        assert watcher._disabled is True
    finally:
        await watcher.stop()


@pytest.mark.asyncio
async def test_out_of_order_reads_and_same_digest_single_full_reload(
    tmp_path,
    monkeypatch,
):
    """Blocker 2: older save cannot overwrite newer; same digest builds once."""

    async def dummy_process(_req):
        if False:
            yield None

    profile_off = _agent_profile(qq_acl_group=False)
    profile_off.record_source_digest(b"digest-off")
    profile_on = _agent_profile(qq_acl_group=True)
    profile_on.record_source_digest(b"digest-on")
    profile_off_disk = _agent_profile(qq_acl_group=False)
    profile_off_disk.record_source_digest(b"digest-off")

    qq = _ControllableChannel(
        "qq",
        profile_off.channels.qq.model_dump(),
        dummy_process,
    )
    cm = ChannelManager([qq])
    cm._process = dummy_process
    cm._applied_channel_configs = {
        "qq": canonicalize_channel_config(profile_off.channels.qq),
        "console": canonicalize_channel_config(profile_off.channels.console),
    }

    mgr = MultiAgentManager()
    ws = _mock_workspace(profile_off, cm, workspace_dir=str(tmp_path))
    ws._manager = mgr
    mgr.agents["agent"] = ws
    mgr._record_applied_workspace_config("agent", ws)

    # Part A: Pause task 1 right after reading "on", save "off" & run task 2,
    # then release task 1 -> serialized dispatch guarantees final ACL is "off".
    disk_state = {"profile": profile_on}
    root_gate_entered = threading.Event()
    root_gate_release = threading.Event()
    first_root_call = {"done": False}

    def gated_load_config():
        if not first_root_call["done"]:
            first_root_call["done"] = True
            root_gate_entered.set()
            root_gate_release.wait(timeout=5.0)
        return SimpleNamespace(
            show_tool_details=True,
            agents=SimpleNamespace(
                profiles={
                    "agent": SimpleNamespace(workspace_dir=str(tmp_path)),
                },
            ),
        )

    monkeypatch.setattr(
        "qwenpaw.app.multi_agent_manager.load_agent_config",
        lambda _aid: disk_state["profile"],
    )
    monkeypatch.setattr(
        "qwenpaw.app.multi_agent_manager.load_config",
        gated_load_config,
    )

    await cm.start_all()
    try:
        task_open = asyncio.create_task(
            mgr.apply_agent_config_change(
                "agent",
                reason="api",
                target_channels={"qq"},
            ),
        )
        await asyncio.wait_for(
            asyncio.to_thread(root_gate_entered.wait, 5.0),
            timeout=6.0,
        )

        # User immediately saves "off" while task_open is still running.
        disk_state["profile"] = profile_off_disk
        task_close = asyncio.create_task(
            mgr.apply_agent_config_change(
                "agent",
                reason="watcher",
            ),
        )
        await asyncio.sleep(0.05)
        root_gate_release.set()

        await asyncio.gather(task_open, task_close)
        # Final runtime value MUST match last persisted disk config ("off").
        assert qq.access_control_group is False

        # Part B: Same non-channel digest seen by API + watcher during in-flight
        # full reload builds ONLY ONE candidate workspace.
        hb_profile = _agent_profile(heartbeat_enabled=True)
        hb_profile.record_source_digest(b"digest-hb-same")
        disk_state["profile"] = hb_profile

        build_gate = asyncio.Event()
        created_workspaces: list[MagicMock] = []

        def create_candidate(**_kwargs):
            cand = _mock_workspace(
                hb_profile,
                None,
                workspace_dir=str(tmp_path),
            )
            cand._manager = mgr

            async def gated_start():
                await build_gate.wait()

            cand.start = gated_start
            created_workspaces.append(cand)
            return cand

        mgr._create_workspace = create_candidate
        monkeypatch.setattr(mgr, "_graceful_stop_old_instance", AsyncMock())
        monkeypatch.setattr(
            mgr,
            "_mark_rejected_reusable_services_for_cleanup",
            MagicMock(),
        )

        api_reload = asyncio.create_task(
            mgr.apply_agent_config_change("agent", reason="api"),
        )
        await eventually(lambda: len(created_workspaces) == 1, timeout=5.0)
        gen_before = mgr._config_generations.get("agent", 0)

        # Watcher observes the exact same digest while reload is building.
        watcher_outcome = await mgr.apply_agent_config_change(
            "agent",
            reason="watcher",
            wait_for_reload=False,
        )
        assert watcher_outcome == "noop"
        assert mgr._config_generations.get("agent", 0) == gen_before

        build_gate.set()
        assert await api_reload == "reloaded"
        assert len(created_workspaces) == 1
        assert mgr.agents["agent"] is created_workspaces[0]
    finally:
        root_gate_release.set()
        await cm.stop_all()


@pytest.mark.asyncio
async def test_failed_target_clears_on_revert_and_double_failure_recovers(
    tmp_path,
    monkeypatch,
):
    """Adjacent 1 & 2: revert clears failed target; double failure recovers."""

    async def dummy_process(_req):
        if False:
            yield None

    profile_v1 = _agent_profile(qq_app_id="v1")
    profile_v2 = _agent_profile(qq_app_id="v2")
    fail_ids = {"v2"}

    qq_v1 = _ControllableChannel(
        "qq",
        profile_v1.channels.qq.model_dump(),
        dummy_process,
    )
    cm = ChannelManager([qq_v1])
    cm._process = dummy_process
    cm._applied_channel_configs = {
        "qq": canonicalize_channel_config(profile_v1.channels.qq),
        "console": canonicalize_channel_config(profile_v1.channels.console),
    }

    mgr = MultiAgentManager()
    ws = _mock_workspace(profile_v1, cm, workspace_dir=str(tmp_path))
    ws._manager = mgr
    mgr.agents["agent"] = ws
    mgr._record_applied_workspace_config("agent", ws)

    def fake_instantiate(key, workspace_config, **_kwargs):
        raw = workspace_config.channels[key]
        ch = _ControllableChannel(key, raw, dummy_process)
        if raw.get("app_id") in fail_ids:

            async def fail_start():
                raise RuntimeError("TEMP_OUTAGE")

            ch.start = fail_start
        return ch

    monkeypatch.setattr(
        "qwenpaw.app.channels.manager.instantiate_channel",
        fake_instantiate,
    )
    monkeypatch.setattr(
        "qwenpaw.app.channels.registry.selected_process_channels",
        lambda: frozenset(),
    )
    disk_state = {"profile": profile_v2}
    monkeypatch.setattr(
        "qwenpaw.app.multi_agent_manager.load_agent_config",
        lambda _aid: disk_state["profile"],
    )
    monkeypatch.setattr(
        "qwenpaw.app.multi_agent_manager.load_config",
        lambda: SimpleNamespace(show_tool_details=True),
    )

    await cm.start_all()
    await eventually(lambda: qq_v1.started)
    try:
        # Case 1: v2 fails and rolls back to v1.
        assert (
            await mgr.apply_agent_config_change(
                "agent",
                target_channels={"qq"},
            )
            == "channel_applied"
        )
        await eventually(
            lambda: cm.get_config_apply_status("qq")["state"] == "failed",
            timeout=5.0,
        )
        assert cm.get_config_apply_status("qq")["rolled_back"] is True

        # Duplicate v2 poll stays noop.
        assert (
            await mgr.apply_agent_config_change("agent", reason="watcher")
            == "noop"
        )

        # User reverts to v1 -> clears v2 failure marker; then v2 works & retries!
        disk_state["profile"] = profile_v1
        assert (
            await mgr.apply_agent_config_change("agent", reason="watcher")
            == "noop"
        )
        fail_ids.clear()
        disk_state["profile"] = profile_v2
        assert (
            await mgr.apply_agent_config_change("agent", reason="watcher")
            == "channel_applied"
        )
        await eventually(
            lambda: cm.get_config_apply_status("qq")["state"] == "applied",
            timeout=5.0,
        )
        assert (await cm.get_channel("qq")).config["app_id"] == "v2"

        # Case 2: Both v3 and rollback v2 fail -> channel stops -> outage clears
        # -> user reverts disk to v2 -> watcher recovers the stopped channel!
        profile_v3 = _agent_profile(qq_app_id="v3")
        fail_ids.update({"v2", "v3"})
        disk_state["profile"] = profile_v3
        assert (
            await mgr.apply_agent_config_change("agent", reason="watcher")
            == "channel_applied"
        )
        await eventually(
            lambda: cm.get_config_apply_status("qq")["state"] == "failed",
            timeout=5.0,
        )
        assert cm.get_config_apply_status("qq")["rolled_back"] is False
        assert await cm.get_channel("qq") is None

        fail_ids.clear()
        disk_state["profile"] = profile_v2
        assert (
            await mgr.apply_agent_config_change("agent", reason="watcher")
            == "channel_applied"
        )
        await eventually(
            lambda: cm.get_config_apply_status("qq")["state"] == "applied",
            timeout=5.0,
        )
        recovered = await cm.get_channel("qq")
        assert recovered is not None and recovered.config["app_id"] == "v2"
    finally:
        await cm.stop_all()
