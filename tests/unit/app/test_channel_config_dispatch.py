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
from qwenpaw.app.sessions import SessionRegistry
from qwenpaw.app.sessions.runtime import RunRequest
from qwenpaw.config.config import (
    AgentProfileConfig,
    ChannelConfig,
    HeartbeatConfig,
    QQConfig,
)
from tests.channel_support.process import eventually


async def _dummy_process(_req):
    if False:
        yield None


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
    ws.sessions = SessionRegistry()
    ws.workspace_dir = workspace_dir
    ws.start = AsyncMock()
    ws.stop = AsyncMock()
    ws.start_history_retention = AsyncMock()
    ws.cancel_active_requests = AsyncMock()
    ws.set_manager = MagicMock()
    ws.set_sessions = MagicMock()
    ws.set_reusable_components = AsyncMock()
    ws.driver_manager = None
    ws._service_manager.services.get.return_value = None
    ws._service_manager.get_reusable_services.return_value = {}
    if manager is not None:
        manager.set_workspace(ws)
    return ws


def _setup_dispatch_env(
    tmp_path,
    monkeypatch,
    profile: AgentProfileConfig,
    *,
    with_channel: bool = True,
    on_consume=None,
    fail_app_ids: set[str] | None = None,
) -> SimpleNamespace:
    """Create a MultiAgentManager + workspace + optional QQ channel fixture."""
    disk_state = {"profile": profile}
    gen_counter = {"qq": 1}
    cm: ChannelManager | None = None
    qq_v1: _ControllableChannel | None = None

    if with_channel:
        qq_v1 = _ControllableChannel(
            "qq",
            profile.channels.qq.model_dump(),
            _dummy_process,
            generation=1,
            on_consume=on_consume,
        )
        cm = ChannelManager([qq_v1])
        cm._process = _dummy_process
        cm._applied_channel_configs = {
            "qq": canonicalize_channel_config(profile.channels.qq),
            "console": canonicalize_channel_config(profile.channels.console),
        }

        def fake_instantiate(key, workspace_config, **_kwargs):
            raw = workspace_config.channels[key]
            gen_counter[key] = gen_counter.get(key, 1) + 1
            ch = _ControllableChannel(
                key,
                raw,
                _dummy_process,
                generation=gen_counter[key],
                on_consume=on_consume,
            )
            if fail_app_ids is not None and raw.get("app_id") in fail_app_ids:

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

    mgr = MultiAgentManager()
    ws = _mock_workspace(profile, cm, workspace_dir=str(tmp_path))
    ws._manager = mgr
    mgr.agents["agent"] = ws
    mgr._record_applied_workspace_config("agent", ws)

    fake_root_cfg = SimpleNamespace(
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
        lambda: fake_root_cfg,
    )
    monkeypatch.setattr(mgr, "_graceful_stop_old_instance", AsyncMock())
    monkeypatch.setattr(
        mgr,
        "_mark_rejected_reusable_services_for_cleanup",
        MagicMock(),
    )
    return SimpleNamespace(
        mgr=mgr,
        ws=ws,
        cm=cm,
        qq=qq_v1,
        disk_state=disk_state,
    )


@pytest.mark.asyncio
async def test_api_and_watcher_dedup_no_generation_bump(
    tmp_path,
    monkeypatch,
):
    """API save + watcher poll dedup cleanly with zero generation bump."""
    qq_started = asyncio.Event()
    qq_release = asyncio.Event()

    async def on_consume(ch: _ControllableChannel, _payload: Any) -> None:
        if ch.generation == 1:
            qq_started.set()
            await qq_release.wait()

    env = _setup_dispatch_env(
        tmp_path,
        monkeypatch,
        _agent_profile(qq_app_id="v1"),
        on_consume=on_consume,
    )
    reload_spy = AsyncMock(return_value=True)
    monkeypatch.setattr(env.mgr, "reload_agent", reload_spy)

    dispatch_calls: list[tuple[str, str]] = []
    orig_apply = env.mgr.apply_agent_config_change

    async def spy_apply(*args, **kwargs):
        outcome = await orig_apply(*args, **kwargs)
        dispatch_calls.append((kwargs.get("reason", "api"), outcome))
        return outcome

    monkeypatch.setattr(env.mgr, "apply_agent_config_change", spy_apply)

    config_path = tmp_path / "agent.json"
    config_path.write_text('{"rev": 1}', encoding="utf-8")
    watcher = watcher_module.AgentConfigWatcher("agent", tmp_path, env.ws)
    monkeypatch.setattr(
        watcher_module,
        "load_agent_config",
        lambda _aid: env.disk_state["profile"],
    )
    await watcher._snapshot()

    await env.cm.start_all()
    await eventually(lambda: env.qq.started)
    try:
        await env.cm._queue_manager.enqueue(
            "qq",
            "qq:s1",
            20,
            {"session_id": "qq:s1", "text": "busy"},
        )
        await qq_started.wait()

        # Save #1 via API (app_id="v2") with distinct file length so watcher
        # fingerprint changes even within coarse mtime ticks.
        env.disk_state["profile"] = _agent_profile(qq_app_id="v2")
        config_path.write_text('{"rev": 2, "pad": "aa"}', encoding="utf-8")
        assert (
            await env.mgr.apply_agent_config_change(
                "agent",
                reason="api",
                target_channels={"qq"},
            )
            == "channel_applied"
        )
        assert env.mgr._config_generations.get("agent", 0) == 0
        reload_spy.assert_not_awaited()

        # Watcher polls the same disk write -> dispatches & dedups to noop.
        await watcher._check()
        assert dispatch_calls[-1] == ("watcher", "noop")
        assert watcher._disabled is False
        assert env.mgr._config_generations.get("agent", 0) == 0
        reload_spy.assert_not_awaited()

        # Acceptance 3: Save #2 (v3) coalesces, and watcher poll is noop.
        env.disk_state["profile"] = _agent_profile(qq_app_id="v3")
        config_path.write_text(
            '{"rev": 3, "pad": "bbbbbbbb"}',
            encoding="utf-8",
        )
        assert (
            await env.mgr.apply_agent_config_change(
                "agent",
                reason="api",
                target_channels={"qq"},
            )
            == "channel_applied"
        )
        await watcher._check()
        assert dispatch_calls[-1] == ("watcher", "noop")
        assert watcher._disabled is False

        qq_release.set()
        await eventually(
            lambda: env.cm.get_config_apply_status("qq")["state"] == "applied",
            timeout=5.0,
        )
        qq_final = await env.cm.get_channel("qq")
        assert qq_final is not None and qq_final.config["app_id"] == "v3"
        assert env.mgr._config_generations.get("agent", 0) == 0
    finally:
        qq_release.set()
        await env.cm.stop_all()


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

    env = _setup_dispatch_env(
        tmp_path,
        monkeypatch,
        _agent_profile(qq_app_id="v1", heartbeat_enabled=False),
        on_consume=on_consume,
    )
    await env.cm.start_all()
    await eventually(lambda: env.qq.started)
    try:
        # Direction A: waiting_drain -> non-channel change cancels single-
        # channel wait and commits a full reload.
        await env.cm._queue_manager.enqueue(
            "qq",
            "qq:s1",
            20,
            {"session_id": "qq:s1", "text": "busy"},
        )
        await qq_started.wait()
        env.disk_state["profile"] = _agent_profile(
            qq_app_id="v2",
            heartbeat_enabled=False,
        )
        assert (
            await env.mgr.apply_agent_config_change(
                "agent",
                target_channels={"qq"},
            )
            == "channel_applied"
        )
        assert env.cm.has_pending_config_applies()

        profile_v3 = _agent_profile(qq_app_id="v2", heartbeat_enabled=True)
        env.disk_state["profile"] = profile_v3
        ws_reloaded = _mock_workspace(
            profile_v3,
            None,
            workspace_dir=str(tmp_path),
        )
        env.mgr._create_workspace = lambda **_kwargs: ws_reloaded
        qq_release.set()

        assert (
            await env.mgr.apply_agent_config_change("agent", reason="api")
            == "reloaded"
        )
        assert not env.cm.has_pending_config_applies()
        assert env.mgr.agents["agent"] is ws_reloaded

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
        env.mgr._create_workspace = lambda **_kwargs: created.pop(0)

        reload_task = asyncio.create_task(env.mgr.reload_agent("agent"))
        await asyncio.sleep(0)
        assert env.mgr._reloading_agents.get("agent", 0) == 1
        gen_before = env.mgr._config_generations.get("agent", 0)

        env.disk_state["profile"] = profile_v4
        channel_save_task = asyncio.create_task(
            env.mgr.apply_agent_config_change(
                "agent",
                reason="api",
                target_channels={"qq"},
            ),
        )
        await eventually(
            lambda: env.mgr._config_generations.get("agent", 0) > gen_before,
            timeout=3.0,
        )
        build_gate.set()

        assert await reload_task is False
        assert await channel_save_task == "reloaded"
        assert env.mgr.agents["agent"] is fresh_ws
    finally:
        qq_release.set()
        await env.cm.stop_all()


@pytest.mark.asyncio
async def test_lifecycle_guards_cancel_pending_channel_applies(
    tmp_path,
    monkeypatch,
):
    """reserve_agent_restore/uninstall cancel pending single-channel waits."""
    qq_started = asyncio.Event()
    qq_release = asyncio.Event()

    async def on_consume(_ch, _payload):
        qq_started.set()
        await qq_release.wait()

    env = _setup_dispatch_env(
        tmp_path,
        monkeypatch,
        _agent_profile(qq_app_id="v1"),
        on_consume=on_consume,
    )
    env.disk_state["profile"] = _agent_profile(qq_app_id="v2")

    await env.cm.start_all()
    await eventually(lambda: env.qq.started)
    try:
        await env.cm._queue_manager.enqueue(
            "qq",
            "qq:s1",
            20,
            {"session_id": "qq:s1", "text": "busy"},
        )
        await qq_started.wait()

        for reserve, release in (
            (env.mgr.reserve_agent_restore, env.mgr.release_agent_restore),
            (
                env.mgr.reserve_agent_uninstall,
                env.mgr.release_agent_uninstall,
            ),
        ):
            assert (
                await env.mgr.apply_agent_config_change(
                    "agent",
                    target_channels={"qq"},
                )
                == "channel_applied"
            )
            assert env.cm.has_pending_config_applies()
            reserve(["agent"])
            await eventually(lambda: not env.cm.has_pending_config_applies())
            release(["agent"])
    finally:
        qq_release.set()
        await env.cm.stop_all()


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
async def test_watcher_full_reload_recovers_after_failure_without_deadlock(
    tmp_path,
    monkeypatch,
):
    """Blocker 1: real watcher survives candidate failure and commits cleanly."""
    config_path = tmp_path / "agent.json"
    config_path.write_text('{"hb": false}', encoding="utf-8")
    profile_v1 = _agent_profile(heartbeat_enabled=False)
    profile_v2 = _agent_profile(heartbeat_enabled=True)
    profile_v3 = _agent_profile(heartbeat_enabled=False)

    env = _setup_dispatch_env(
        tmp_path,
        monkeypatch,
        profile_v1,
        with_channel=False,
    )
    watcher = watcher_module.AgentConfigWatcher(
        "agent",
        tmp_path,
        env.ws,
        poll_interval=0.05,
    )
    # Register old watcher so _complete_reload_handoff calls watcher.stop().
    env.ws._service_manager.services = {"agent_config_watcher": watcher}

    ws_fail = _mock_workspace(profile_v2, None, workspace_dir=str(tmp_path))
    ws_fail.start = AsyncMock(side_effect=RuntimeError("CANDIDATE_BOOM"))
    ws_new = _mock_workspace(profile_v2, None, workspace_dir=str(tmp_path))
    ws_new._manager = env.mgr
    ws_third = _mock_workspace(profile_v3, None, workspace_dir=str(tmp_path))
    ws_third._manager = env.mgr
    candidates = [ws_fail, ws_new, ws_third]
    env.mgr._create_workspace = lambda **_kwargs: candidates.pop(0)
    monkeypatch.setattr(
        watcher_module,
        "load_agent_config",
        lambda _aid: env.disk_state["profile"],
    )

    await watcher.start()
    try:
        # Phase 1: Candidate startup fails -> old watcher stays active.
        env.disk_state["profile"] = profile_v2
        config_path.write_text('{"hb": true, "try": 1}', encoding="utf-8")
        await eventually(lambda: len(candidates) == 2, timeout=5.0)
        await eventually(
            lambda: not env.mgr._is_reload_in_progress("agent"),
            timeout=5.0,
        )
        assert env.mgr.agents["agent"] is env.ws
        assert watcher._disabled is False

        # Phase 2: Next edit is observed by surviving watcher -> commits
        # cleanly without deadlocking and releases _operation_locks["agent"].
        config_path.write_text(
            '{"hb": true, "try": 2, "more": "ok"}',
            encoding="utf-8",
        )
        await eventually(
            lambda: env.mgr.agents.get("agent") is ws_new,
            timeout=5.0,
        )
        await eventually(
            lambda: watcher._disabled
            and not env.mgr._operation_locks["agent"].locked(),
            timeout=5.0,
        )

        # Phase 3: Subsequent API reload succeeds without hanging on the lock.
        env.disk_state["profile"] = profile_v3
        config_path.write_text(
            '{"hb": false, "pad": "1234567890"}',
            encoding="utf-8",
        )
        outcome = await asyncio.wait_for(
            env.mgr.apply_agent_config_change("agent", reason="api"),
            timeout=5.0,
        )
        assert outcome == "reloaded"
        assert env.mgr.agents.get("agent") is ws_third
        assert not env.mgr._operation_locks["agent"].locked()
    finally:
        await watcher.stop()


@pytest.mark.asyncio
async def test_out_of_order_reads_and_same_digest_single_full_reload(
    tmp_path,
    monkeypatch,
):
    """Blocker 2: older save cannot overwrite newer; same digest builds once."""
    profile_off = _agent_profile(qq_acl_group=False)
    profile_off.record_source_digest(b"digest-off")
    profile_on = _agent_profile(qq_acl_group=True)
    profile_on.record_source_digest(b"digest-on")
    profile_off_disk = _agent_profile(qq_acl_group=False)
    profile_off_disk.record_source_digest(b"digest-off")

    env = _setup_dispatch_env(tmp_path, monkeypatch, profile_off)
    env.disk_state["profile"] = profile_on

    # Part A: Pause task 1 right after reading "on", save "off" & run task 2,
    # then release task 1 -> serialized dispatch guarantees final ACL is "off".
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
        "qwenpaw.app.multi_agent_manager.load_config",
        gated_load_config,
    )

    await env.cm.start_all()
    try:
        task_open = asyncio.create_task(
            env.mgr.apply_agent_config_change(
                "agent",
                reason="api",
                target_channels={"qq"},
            ),
        )
        await asyncio.wait_for(
            asyncio.to_thread(root_gate_entered.wait, 5.0),
            timeout=6.0,
        )

        env.disk_state["profile"] = profile_off_disk
        task_close = asyncio.create_task(
            env.mgr.apply_agent_config_change("agent", reason="watcher"),
        )
        await asyncio.sleep(0.05)
        root_gate_release.set()

        await asyncio.gather(task_open, task_close)
        assert env.qq.access_control_group is False

        # Part B: Same non-channel digest seen by API + watcher during in-flight
        # full reload builds ONLY ONE candidate workspace.
        hb_profile = _agent_profile(heartbeat_enabled=True)
        hb_profile.record_source_digest(b"digest-hb-same")
        env.disk_state["profile"] = hb_profile

        build_gate = asyncio.Event()
        created_workspaces: list[MagicMock] = []

        def create_candidate(**_kwargs):
            cand = _mock_workspace(
                hb_profile,
                None,
                workspace_dir=str(tmp_path),
            )
            cand._manager = env.mgr

            async def gated_start():
                await build_gate.wait()

            cand.start = gated_start
            created_workspaces.append(cand)
            return cand

        env.mgr._create_workspace = create_candidate

        api_reload = asyncio.create_task(
            env.mgr.apply_agent_config_change("agent", reason="api"),
        )
        await eventually(lambda: len(created_workspaces) == 1, timeout=5.0)
        gen_before = env.mgr._config_generations.get("agent", 0)

        watcher_outcome = await env.mgr.apply_agent_config_change(
            "agent",
            reason="watcher",
            wait_for_reload=False,
        )
        assert watcher_outcome == "noop"
        assert env.mgr._config_generations.get("agent", 0) == gen_before

        build_gate.set()
        assert await api_reload == "reloaded"
        assert len(created_workspaces) == 1
        assert env.mgr.agents["agent"] is created_workspaces[0]
    finally:
        root_gate_release.set()
        await env.cm.stop_all()


@pytest.mark.asyncio
async def test_failed_target_rollback_dedup_clear_and_double_failure_recovery(
    tmp_path,
    monkeypatch,
):
    """Rollback on failure, same-target dedup, revert clear, & double recovery."""
    profile_v1 = _agent_profile(qq_app_id="v1")
    profile_v2 = _agent_profile(qq_app_id="v2")
    fail_ids = {"v2"}

    env = _setup_dispatch_env(
        tmp_path,
        monkeypatch,
        profile_v1,
        fail_app_ids=fail_ids,
    )
    env.disk_state["profile"] = profile_v2

    await env.cm.start_all()
    await eventually(lambda: env.qq.started)
    try:
        # Case 1: v2 fails -> rolls back to v1 and records error.
        assert (
            await env.mgr.apply_agent_config_change(
                "agent",
                target_channels={"qq"},
            )
            == "channel_applied"
        )
        await eventually(
            lambda: env.cm.get_config_apply_status("qq")["state"] == "failed",
            timeout=5.0,
        )
        status = env.cm.get_config_apply_status("qq")
        assert status["rolled_back"] is True
        assert "TEMP_OUTAGE" in (status["error"] or "")
        rolled_back = await env.cm.get_channel("qq")
        assert rolled_back is not None and rolled_back.started is True
        assert rolled_back.config["app_id"] == "v1"

        # Duplicate v2 poll stays noop.
        assert (
            await env.mgr.apply_agent_config_change("agent", reason="watcher")
            == "noop"
        )

        # User reverts to v1 -> clears failed marker & status -> retry works.
        env.disk_state["profile"] = profile_v1
        assert (
            await env.mgr.apply_agent_config_change("agent", reason="watcher")
            == "noop"
        )
        assert env.cm.get_config_apply_status("qq")["state"] == "idle"
        fail_ids.clear()
        env.disk_state["profile"] = profile_v2
        assert (
            await env.mgr.apply_agent_config_change("agent", reason="watcher")
            == "channel_applied"
        )
        await eventually(
            lambda: env.cm.get_config_apply_status("qq")["state"] == "applied",
            timeout=5.0,
        )
        assert (await env.cm.get_channel("qq")).config["app_id"] == "v2"

        # Case 2: Both v3 and rollback v2 fail -> channel stops -> outage
        # clears -> user reverts disk to v2 -> watcher recovers the channel.
        fail_ids.update({"v2", "v3"})
        env.disk_state["profile"] = _agent_profile(qq_app_id="v3")
        assert (
            await env.mgr.apply_agent_config_change("agent", reason="watcher")
            == "channel_applied"
        )
        await eventually(
            lambda: env.cm.get_config_apply_status("qq")["state"] == "failed",
            timeout=5.0,
        )
        assert env.cm.get_config_apply_status("qq")["rolled_back"] is False
        assert await env.cm.get_channel("qq") is None

        fail_ids.clear()
        env.disk_state["profile"] = profile_v2
        assert (
            await env.mgr.apply_agent_config_change("agent", reason="watcher")
            == "channel_applied"
        )
        await eventually(
            lambda: env.cm.get_config_apply_status("qq")["state"] == "applied",
            timeout=5.0,
        )
        recovered = await env.cm.get_channel("qq")
        assert recovered is not None and recovered.config["app_id"] == "v2"
    finally:
        await env.cm.stop_all()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reject, busy",
    [(True, True), (True, False), (False, True)],
)
async def test_reload_during_channel_login_keeps_the_settled_account(
    tmp_path,
    monkeypatch,
    reject,
    busy,
):
    """Reload must let a switch commit or roll back before taking delivery."""
    monkeypatch.setattr(
        "qwenpaw.app.channels.manager._CHANNEL_DRAIN_TIMEOUT",
        0.15,
    )
    env = _setup_dispatch_env(tmp_path, monkeypatch, _agent_profile())
    login, release, prepared = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    finish_reply = asyncio.Event()
    starts = []
    start = _ControllableChannel.start

    async def gated_start(channel):
        if channel.channel == "qq":
            account = channel.config["app_id"]
            starts.append(account)
            if account == "v2":
                login.set()
                await release.wait()
                if reject:
                    raise RuntimeError("LOGIN_REJECTED")
        await start(channel)

    async def reply(_payload):
        await finish_reply.wait()
        yield "data: done\n\n"

    monkeypatch.setattr(_ControllableChannel, "start", gated_start)
    console = _ControllableChannel("console", {}, _dummy_process)
    console.send_content_parts = AsyncMock()
    env.cm.channels.append(console)
    await env.cm.start_all()
    await eventually(lambda: env.qq.started and console.started)
    reload_task = None
    try:
        if busy:
            assert env.ws.sessions.start_if_idle(
                "reply",
                RunRequest(None, reply, owner=env.ws, channel_id="console"),
            )
        env.disk_state["profile"] = _agent_profile(qq_app_id="v2")
        await env.mgr.apply_agent_config_change("agent")
        await asyncio.wait_for(login.wait(), timeout=3.0)

        profile = _agent_profile(qq_app_id="v2", heartbeat_enabled=True)
        env.disk_state["profile"] = profile
        candidate = _mock_workspace(profile, None, workspace_dir=str(tmp_path))
        env.mgr._create_workspace = lambda **_kw: candidate
        env.mgr._setup_workspace_plugins = AsyncMock(
            side_effect=lambda *_: prepared.set(),
        )
        reload_task = asyncio.create_task(
            env.mgr.apply_agent_config_change("agent"),
        )
        await asyncio.wait_for(prepared.wait(), timeout=3.0)
        async with asyncio.timeout(1.0):
            async with env.mgr.channel_delivery("agent") as channels:
                await channels.send_text(
                    channel="console",
                    user_id="u",
                    session_id="s",
                    text="ok",
                )
        console.send_content_parts.assert_awaited_once()
        release.set()
        assert await asyncio.wait_for(reload_task, timeout=3.0) == "failed"
        await eventually(lambda: not env.cm.has_pending_config_applies())
        assert env.mgr.agents["agent"] is env.ws
        candidate.stop.assert_awaited_once()
        assert starts == (["v1", "v2", "v1"] if reject else ["v1", "v2"])
        current = await env.cm.get_channel("qq")
        assert current is not None and current.started and not current.stopped
        assert current.config["app_id"] == ("v1" if reject else "v2")
        status = env.cm.get_config_apply_status("qq")
        assert status["state"] == ("failed" if reject else "applied")
        assert status["rolled_back"] is reject
        assert env.disk_state["profile"].channels.qq.app_id == "v2"
    finally:
        release.set()
        finish_reply.set()
        if reload_task is not None:
            await asyncio.gather(reload_task, return_exceptions=True)
        await env.cm.stop_all()


@pytest.mark.asyncio
async def test_failed_full_reload_restores_pending_channel_apply_with_deadline(
    tmp_path,
    monkeypatch,
):
    """P1-1: Failed full reload restores latest channel apply & original deadline."""
    monkeypatch.setattr(
        "qwenpaw.app.channels.manager._CHANNEL_DRAIN_TIMEOUT",
        0.15,
    )
    qq_started = asyncio.Event()
    qq_release = asyncio.Event()

    async def on_consume(ch: _ControllableChannel, _payload: Any) -> None:
        if ch.generation == 1:
            qq_started.set()
            await qq_release.wait()

    env = _setup_dispatch_env(
        tmp_path,
        monkeypatch,
        _agent_profile(qq_app_id="v1", heartbeat_enabled=False),
        on_consume=on_consume,
    )
    await env.cm.start_all()
    await eventually(lambda: env.qq.started)
    try:
        await env.cm._queue_manager.enqueue(
            "qq",
            "qq:s1",
            20,
            {"session_id": "qq:s1", "text": "long-reply"},
        )
        await qq_started.wait()

        # Save v2 -> enters waiting_drain with original 30s deadline.
        env.disk_state["profile"] = _agent_profile(
            qq_app_id="v2",
            heartbeat_enabled=False,
        )
        assert (
            await env.cm.apply_channel_config(
                "qq",
                env.disk_state["profile"],
                drain_wait_timeout=30.0,
            )
            == "scheduled"
        )
        orig_deadline = env.cm._config_apply_targets["qq"].deadline

        # Edit heartbeat AND update channel to v3 -> full reload fails
        # CHANNEL_DRAIN_TIMEOUT on the busy QQ turn; old workspace survives.
        profile_v3_hb = _agent_profile(qq_app_id="v3", heartbeat_enabled=True)
        env.disk_state["profile"] = profile_v3_hb
        ws_cand = _mock_workspace(
            profile_v3_hb,
            None,
            workspace_dir=str(tmp_path),
        )
        env.mgr._create_workspace = lambda **_kwargs: ws_cand

        outcome = await env.mgr.apply_agent_config_change(
            "agent",
            reason="api",
        )
        assert outcome == "failed"
        assert env.mgr.agents["agent"] is env.ws

        # Pending single-channel apply must be restored for latest v3 with
        # the original deadline preserved (not reset to a fresh 60s).
        assert env.cm.has_pending_config_applies()
        restored_target = env.cm._config_apply_targets["qq"]
        assert restored_target.target_cfg["app_id"] == "v3"
        assert restored_target.deadline <= orig_deadline + 0.05

        # Once the long reply finishes, QQ automatically switches to v3.
        qq_release.set()
        await eventually(
            lambda: env.cm.get_config_apply_status("qq")["state"] == "applied",
            timeout=5.0,
        )
        qq_final = await env.cm.get_channel("qq")
        assert qq_final is not None and qq_final.config["app_id"] == "v3"
        assert not env.cm.has_pending_config_applies()
    finally:
        qq_release.set()
        await env.cm.stop_all()


@pytest.mark.asyncio
async def test_heartbeat_fail_then_channel_hot_apply_and_replace_work(
    tmp_path,
    monkeypatch,
):
    """Reverse order: heartbeat reload fails first, then channel edits apply."""
    monkeypatch.setattr(
        "qwenpaw.app.channels.manager._CHANNEL_DRAIN_TIMEOUT",
        0.15,
    )
    qq_started = asyncio.Event()
    qq_release = asyncio.Event()

    async def on_consume(ch: _ControllableChannel, _payload: Any) -> None:
        if ch.generation == 1:
            qq_started.set()
            await qq_release.wait()

    env = _setup_dispatch_env(
        tmp_path,
        monkeypatch,
        _agent_profile(
            qq_app_id="v1",
            qq_acl_group=True,
            heartbeat_enabled=False,
        ),
        on_consume=on_consume,
    )
    await env.cm.start_all()
    await eventually(lambda: env.qq.started)
    try:
        await env.cm._queue_manager.enqueue(
            "qq",
            "qq:dm1",
            20,
            {"session_id": "qq:dm1", "text": "long-dm"},
        )
        await qq_started.wait()
        assert env.qq.access_control_group is True

        # Step 1: User edits heartbeat first -> full reload fails 5s drain.
        hb_profile = _agent_profile(
            qq_app_id="v1",
            qq_acl_group=True,
            heartbeat_enabled=True,
        )
        env.disk_state["profile"] = hb_profile
        env.mgr._create_workspace = lambda **_kwargs: _mock_workspace(
            env.disk_state["profile"],
            None,
            workspace_dir=str(tmp_path),
        )
        assert (
            await env.mgr.apply_agent_config_change("agent", reason="api")
            == "failed"
        )
        assert env.mgr.agents["agent"] is env.ws

        # Step 2: User turns off group ACL while DM is still running -> full
        # reload fails again, yet Layer A hot-apply lands immediately in place.
        env.disk_state["profile"] = _agent_profile(
            qq_app_id="v1",
            qq_acl_group=False,
            heartbeat_enabled=True,
        )
        assert (
            await env.mgr.apply_agent_config_change(
                "agent",
                reason="api",
                target_channels={"qq"},
            )
            == "failed"
        )
        assert env.qq.access_control_group is False
        status = env.cm.get_config_apply_status("qq")
        assert status["state"] == "applied"
        assert status["mode"] == "hot_apply"

        # Step 3: User changes connection app_id -> schedules Layer B wait
        # after reload fails, and applies cleanly once the DM reply finishes.
        env.disk_state["profile"] = _agent_profile(
            qq_app_id="v2",
            qq_acl_group=False,
            heartbeat_enabled=True,
        )
        assert (
            await env.mgr.apply_agent_config_change(
                "agent",
                reason="api",
                target_channels={"qq"},
            )
            == "failed"
        )
        assert env.cm.has_pending_config_applies()

        qq_release.set()
        await eventually(
            lambda: env.cm.get_config_apply_status("qq")["state"] == "applied",
            timeout=5.0,
        )
        qq_final = await env.cm.get_channel("qq")
        assert qq_final is not None
        assert qq_final.config["app_id"] == "v2"
        assert qq_final.access_control_group is False
    finally:
        qq_release.set()
        await env.cm.stop_all()
