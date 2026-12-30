# -*- coding: utf-8 -*-
"""Unit tests for Phase 3 single-channel Layer A/B config application."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import os
import threading
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

from qwenpaw.app.channels.base import BaseChannel
from qwenpaw.app.channels.config_apply import (
    canonicalize_channel_config,
    classify_channel_change,
)
from qwenpaw.app.channels.isolated_proxy import IsolatedChannelProxy
from qwenpaw.app.channels.manager import ChannelManager, _ChannelStartContext
from qwenpaw.app.multi_agent_manager import MultiAgentManager
from qwenpaw.app.sessions import SessionRegistry
from qwenpaw.app.sessions.runtime import RunRequest
from qwenpaw.config.config import load_agent_config, save_agent_config
from qwenpaw.exceptions import ConfigurationException
from qwenpaw.plugins.lifecycle import QuiescenceError
from tests.channel_support.host import Host, KEY, rows
from tests.channel_support.process import alive, eventually


async def _dummy_process(_req):
    if False:
        yield None


class _FakeChannel(BaseChannel):
    """In-memory controllable channel for testing single-channel apply."""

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
            access_control_dm=bool(config.get("access_control_dm", False)),
            access_control_group=bool(
                config.get("access_control_group", False),
            ),
            dm_policy=config.get("dm_policy", "open"),
            group_policy=config.get("group_policy", "open"),
            allow_from=config.get("allow_from", []),
            deny_message=config.get("deny_message", ""),
        )
        self.channel = channel_key
        self.enabled = bool(config.get("enabled", True))
        self.bot_prefix = str(config.get("bot_prefix", ""))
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


def _make_fake_manager(
    monkeypatch,
    initial_configs: dict[str, dict[str, Any]],
    *,
    language: str = "zh",
    on_consume=None,
) -> tuple[ChannelManager, dict[str, _FakeChannel], SimpleNamespace]:
    """Build an in-memory ChannelManager with patched channel factory."""
    gen_counter = {key: 1 for key in initial_configs}
    channels = {
        key: _FakeChannel(
            key,
            cfg,
            _dummy_process,
            generation=1,
            on_consume=on_consume,
        )
        for key, cfg in initial_configs.items()
    }
    manager = ChannelManager(list(channels.values()))
    ws = SimpleNamespace(
        agent_id="default",
        workspace_dir=None,
        sessions=SessionRegistry(),
        _config=SimpleNamespace(language=language),
    )
    manager._process = _dummy_process
    manager._agent_language = language
    manager.set_workspace(ws)
    manager._applied_channel_configs = {
        key: canonicalize_channel_config(cfg)
        for key, cfg in initial_configs.items()
    }

    def fake_instantiate(key, workspace_config, **_kwargs):
        raw = workspace_config.channels[key]
        gen_counter[key] = gen_counter.get(key, 1) + 1
        return _FakeChannel(
            key,
            raw,
            _dummy_process,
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
    return manager, channels, ws


def _host_channel_update(
    ws: Any,
    channel_key: str = KEY,
    **updates: Any,
) -> SimpleNamespace:
    """Clone one host channel config from *ws* with *updates* applied."""
    updated_cfg = getattr(ws._config.channels, channel_key).model_dump()
    updated_cfg.update(updates)
    return SimpleNamespace(
        id=ws.agent_id,
        language="zh",
        show_tool_details=True,
        channels={channel_key: updated_cfg},
    )


def test_classify_channel_change_official_vs_third_party():
    """Layer A applies only to verified host fields on official channels."""
    base = canonicalize_channel_config({"enabled": True, "app_id": "a1"})

    # Official QQ: access_control_group + display truncation -> hot_apply.
    hot = {
        **base,
        "access_control_group": True,
        "show_tool_calls": False,
        "tool_call_max_length": 80,
    }
    assert (
        classify_channel_change(
            "qq",
            applied_cfg=base,
            target_cfg=hot,
            is_running=True,
        )
        == "hot_apply"
    )

    # Worker-read fields must always route to Layer B replace.
    for field_name, new_value in (
        ("bot_prefix", "[bot] "),
        ("require_mention", True),
        ("show_thinking", False),
        ("dm_disabled", True),
        ("group_disabled", True),
        ("no_text_debounce", False),
        ("app_id", "a2"),
        ("enabled", False),
    ):
        changed = {**base, field_name: new_value}
        assert (
            classify_channel_change(
                "qq",
                applied_cfg=base,
                target_cfg=changed,
                is_running=True,
            )
            == "replace"
        ), f"Expected {field_name} to classify as replace"

    # Third-party plugins always route to Layer B replace, even for ACL fields.
    assert (
        classify_channel_change(
            "custom_third_party",
            applied_cfg=base,
            target_cfg=hot,
            is_running=True,
        )
        == "replace"
    )

    # No-op when unchanged and running state matches.
    assert (
        classify_channel_change(
            "qq",
            applied_cfg=base,
            target_cfg=base,
            is_running=True,
        )
        == "noop"
    )


@pytest_asyncio.fixture
async def host(tmp_path, monkeypatch):
    """Create an isolated real channel host fixture."""
    case = await Host.create(tmp_path, monkeypatch)
    if os.name == "nt":
        case.registry.channel_runtime = replace(
            case.registry.channel_runtime,
            startup_timeout=20,
        )
    yield case
    await case.close()


@pytest.mark.asyncio
async def test_official_channel_hot_apply_keeps_same_pid(host):
    """Acceptance 1: changing access_control_group updates host without PID swap."""
    ws = await host.workspace("hot-apply")
    await host.loader.load_plugin_from_path(host.artifact())
    channel, before = await host.identity(ws)
    assert alive(before["pid"])
    assert channel.access_control_group is False

    new_ws_cfg = _host_channel_update(
        ws,
        access_control_group=True,
        show_tool_calls=False,
        tool_call_max_length=120,
    )
    outcome = await ws.channel_manager.apply_channel_config(KEY, new_ws_cfg)
    assert outcome == "hot_apply"

    channel_after, after = await host.identity(ws)
    assert channel_after is channel
    assert after["pid"] == before["pid"]
    assert channel_after.access_control_group is True
    assert channel_after._display_config.show_tool_calls is False
    assert channel_after._display_config.tool_call_max_length == 120
    status = ws.channel_manager.get_config_apply_status(KEY)
    assert status["state"] == "applied"
    assert status["mode"] == "hot_apply"


@pytest.mark.asyncio
async def test_busy_channel_forced_replace_preserves_sibling_and_requeues(
    monkeypatch,
):
    """Acceptance 2: busy QQ interrupts at deadline; sibling stays untouched."""
    qq_started = asyncio.Event()
    qq_post_restart: list[str] = []
    sibling_seen: list[str] = []

    async def on_consume(ch: _FakeChannel, payload: Any) -> None:
        if ch.channel == "qq":
            if ch.generation == 1:
                qq_started.set()
                await asyncio.sleep(60.0)
            else:
                qq_post_restart.append(payload["text"])
        else:
            sibling_seen.append(payload["text"])

    manager, channels, _ = _make_fake_manager(
        monkeypatch,
        {
            "qq": {"enabled": True, "app_id": "v1"},
            "feishu": {"enabled": True, "app_id": "f1"},
        },
        language="en",
        on_consume=on_consume,
    )
    qq_v1 = channels["qq"]
    feishu_v1 = channels["feishu"]

    await manager.start_all()
    await eventually(lambda: qq_v1.started and feishu_v1.started)
    try:
        await manager._queue_manager.enqueue(
            "qq",
            "qq:group1",
            20,
            {"session_id": "qq:group1", "text": "long-turn"},
        )
        await qq_started.wait()
        await manager._queue_manager.enqueue(
            "qq",
            "qq:group1",
            20,
            {"session_id": "qq:group1", "text": "queued-turn"},
        )

        new_cfg = SimpleNamespace(
            id="default",
            language="en",
            channels={"qq": {"enabled": True, "app_id": "v2"}},
        )
        outcome = await manager.apply_channel_config(
            "qq",
            new_cfg,
            drain_wait_timeout=0.3,
        )
        assert outcome == "scheduled"
        assert manager.get_config_apply_status("qq")["state"] in {
            "waiting_drain",
            "switching",
        }

        # Sibling feishu continues processing messages throughout QQ's wait.
        await manager._queue_manager.enqueue(
            "feishu",
            "feishu:u1",
            20,
            {"session_id": "feishu:u1", "text": "during-wait"},
        )
        await eventually(lambda: sibling_seen == ["during-wait"])

        await eventually(
            lambda: manager.get_config_apply_status("qq")["state"]
            == "applied",
            timeout=5.0,
        )
        qq_v2 = await manager.get_channel("qq")
        feishu_after = await manager.get_channel("feishu")
        assert qq_v2 is not None and qq_v2 is not qq_v1
        assert qq_v2.config["app_id"] == "v2"
        assert qq_v2._language == "en"
        assert qq_v1.stopped is True
        assert feishu_after is feishu_v1 and not feishu_v1.stopped

        status = manager.get_config_apply_status("qq")
        assert status["mode"] == "forced_replace"
        assert status["interrupted_count"] >= 2

        # Same (qq, qq:group1) session must accept new messages cleanly
        # without QUEUE_UNAVAILABLE.
        admit_res = await manager._queue_manager.admit(
            "qq",
            "qq:group1",
            20,
            {"session_id": "qq:group1", "text": "after-replace"},
        )
        assert admit_res.accepted is True
        await eventually(lambda: qq_post_restart == ["after-replace"])
    finally:
        await manager.stop_all()


@pytest.mark.asyncio
async def test_coalesce_double_save_and_revert_during_wait(monkeypatch):
    """Double save applies latest config; revert during wait cancels swap."""
    qq_started = asyncio.Event()
    qq_release = asyncio.Event()

    async def on_consume(ch: _FakeChannel, _payload: Any) -> None:
        if ch.generation == 1:
            qq_started.set()
            await qq_release.wait()

    manager, channels, _ = _make_fake_manager(
        monkeypatch,
        {"qq": {"enabled": True, "app_id": "v1"}},
        on_consume=on_consume,
    )
    qq_v1 = channels["qq"]

    await manager.start_all()
    await eventually(lambda: qq_v1.started)
    try:
        await manager._queue_manager.enqueue(
            "qq",
            "qq:s1",
            20,
            {"session_id": "qq:s1", "text": "busy"},
        )
        await qq_started.wait()

        cfg_v1 = SimpleNamespace(
            id="default",
            channels={"qq": {"enabled": True, "app_id": "v1"}},
        )
        cfg_v2 = SimpleNamespace(
            id="default",
            channels={"qq": {"enabled": True, "app_id": "v2"}},
        )
        cfg_v3 = SimpleNamespace(
            id="default",
            channels={"qq": {"enabled": True, "app_id": "v3"}},
        )

        # Save -> waiting_drain, then revert back to v1 -> cancelled.
        assert (
            await manager.apply_channel_config(
                "qq",
                cfg_v2,
                drain_wait_timeout=10.0,
            )
            == "scheduled"
        )
        assert (
            await manager.apply_channel_config(
                "qq",
                cfg_v1,
                drain_wait_timeout=10.0,
            )
            == "cancelled"
        )
        assert manager.get_config_apply_status("qq")["state"] == "idle"
        assert await manager.get_channel("qq") is qq_v1

        # Double save while busy: v2 then v3 coalesces without resetting
        # deadline, then graceful replace commits v3 when turn finishes.
        assert (
            await manager.apply_channel_config(
                "qq",
                cfg_v2,
                drain_wait_timeout=10.0,
            )
            == "scheduled"
        )
        first_deadline = manager._config_apply_targets["qq"].deadline
        assert (
            await manager.apply_channel_config(
                "qq",
                cfg_v3,
                drain_wait_timeout=10.0,
            )
            == "coalesced"
        )
        assert manager._config_apply_targets["qq"].deadline == first_deadline

        qq_release.set()
        await eventually(
            lambda: manager.get_config_apply_status("qq")["state"]
            == "applied",
            timeout=5.0,
        )
        qq_final = await manager.get_channel("qq")
        assert qq_final is not None and qq_final.config["app_id"] == "v3"
        status = manager.get_config_apply_status("qq")
        assert status["mode"] == "graceful_replace"
        assert status["interrupted_count"] == 0
    finally:
        qq_release.set()
        await manager.stop_all()


@pytest.mark.asyncio
async def test_stop_one_cancels_pending_waiting_drain_on_plugin_disable(
    monkeypatch,
):
    """Disabling/stopping a channel during waiting_drain cancels pending apply."""
    manager, channels, ws = _make_fake_manager(
        monkeypatch,
        {"qq": {"enabled": True, "app_id": "v1"}},
    )
    qq_v1 = channels["qq"]
    await manager.start_all()
    await eventually(lambda: qq_v1.started)

    started = asyncio.Event()
    release = asyncio.Event()

    async def busy_stream(_payload):
        started.set()
        await release.wait()
        yield "data: done\n\n"

    try:
        assert ws.sessions.start_if_idle(
            "busy-disable",
            RunRequest(None, busy_stream, owner=ws, channel_id="qq"),
        )
        await started.wait()

        new_cfg = SimpleNamespace(
            id="default",
            channels={"qq": {"enabled": True, "app_id": "v2"}},
        )
        assert (
            await manager.apply_channel_config(
                "qq",
                new_cfg,
                drain_wait_timeout=10.0,
            )
            == "scheduled"
        )
        assert manager.has_pending_config_applies()

        # Stop the channel via stop_one(expected=...) WHILE waiting_drain is
        # active, then let the in-flight turn finish draining cleanly.
        handle = manager._channel_handle(qq_v1)
        stop_task = asyncio.create_task(
            manager.stop_one("qq", expected=handle),
        )
        await eventually(
            lambda: not manager.has_pending_config_applies(),
            timeout=3.0,
        )
        release.set()
        receipt = await stop_task
        assert receipt.stopped is True
        assert qq_v1.stopped is True
        assert not manager.has_pending_config_applies()
        assert await manager.get_channel("qq") is None
    finally:
        release.set()
        await manager.stop_all()


@pytest.mark.asyncio
async def test_residual_host_state_io_blocks_dual_start_and_preserves_status(
    host,
    monkeypatch,
):
    """Unresolved HOST_STATE_IO_PENDING prevents dual start and keeps status."""
    host.registry.channel_runtime = replace(
        host.registry.channel_runtime,
        shutdown_timeout=0.4,
    )
    monkeypatch.setattr(
        "qwenpaw.app.channels.manager.CHANNEL_FORCE_CANCEL_GRACE_TIMEOUT",
        0.2,
    )
    ws = await host.workspace("residual-guard")
    await host.loader.load_plugin_from_path(host.artifact())
    channel, before = await host.identity(ws)
    lease = channel._runtime_lease

    # Attach 2 busy runs so expiry enters the forced_replace branch.
    started = asyncio.Event()

    async def busy_stream(_payload):
        started.set()
        await asyncio.sleep(60.0)
        yield "data: never\n\n"

    for run_id in ("busy-1", "busy-2"):
        assert ws.sessions.start_if_idle(
            run_id,
            RunRequest(None, busy_stream, owner=ws, channel_id=KEY),
        )
    await started.wait()

    new_ws_cfg = _host_channel_update(ws, bot_prefix="[forced-fail] ")
    async with channel._state_lock:
        assert (
            await ws.channel_manager.apply_channel_config(
                KEY,
                new_ws_cfg,
                drain_wait_timeout=0.1,
            )
            == "scheduled"
        )
        await eventually(
            lambda: ws.channel_manager.get_config_apply_status(KEY)["state"]
            == "failed",
            timeout=15.0,
        )
        status = ws.channel_manager.get_config_apply_status(KEY)
        assert status["mode"] == "forced_replace"
        assert status["interrupted_count"] >= 2
        assert status["rolled_back"] is False
        assert host.registry.runtime_owners.leases(KEY) == (lease,)
        assert await ws.channel_manager.get_channel(KEY) is channel
        assert not alive(before["pid"])

    # Once residual state I/O clears, explicit restart retires the reaped
    # channel cleanly and starts a fresh worker.
    restarted = await ws.channel_manager.restart_channel(KEY)
    assert restarted["status"] == "restarted"
    successor, after = await host.identity(ws)
    assert alive(after["pid"]) and successor is not channel


@pytest.mark.asyncio
async def test_forced_replace_unblocks_shielded_response_scope(
    host,
    monkeypatch,
):
    """60s expiry stops hung worker transport so shielded _response_scope exits."""
    monkeypatch.setattr(
        "qwenpaw.app.channels.manager.CHANNEL_FORCE_CANCEL_GRACE_TIMEOUT",
        0.2,
    )
    ws = await host.workspace("shielded-rpc")
    await host.loader.load_plugin_from_path(host.artifact())
    channel, before = await host.identity(ws)
    assert alive(before["pid"])

    in_finish = asyncio.Event()
    original_stop = channel.channel_process.stop
    transport_stopped = asyncio.Event()

    async def hung_finish(_current, _outcome):
        in_finish.set()
        await transport_stopped.wait()
        raise RuntimeError("RpcClosedError")

    async def wrapped_stop(*args, **kwargs):
        transport_stopped.set()
        return await original_stop(*args, **kwargs)

    monkeypatch.setattr(channel, "_finish_cycle", hung_finish)
    monkeypatch.setattr(channel.channel_process, "stop", wrapped_stop)

    started_run = asyncio.Event()

    async def blocked_stream(_payload):
        async with channel._response_scope(
            {"response_handle": "h1", "_sdk_cycle": True},
            isolate_delivery_errors=True,
        ):
            started_run.set()
            await asyncio.sleep(60.0)
            yield "data: never\n\n"

    assert ws.sessions.start_if_idle(
        "hung-run",
        RunRequest(None, blocked_stream, owner=ws, channel_id=KEY),
    )
    await started_run.wait()

    new_ws_cfg = _host_channel_update(ws, bot_prefix="[recovered] ")
    outcome = await ws.channel_manager.apply_channel_config(
        KEY,
        new_ws_cfg,
        drain_wait_timeout=0.1,
    )
    assert outcome == "scheduled"
    await eventually(
        lambda: ws.channel_manager.get_config_apply_status(KEY)["state"]
        == "applied",
        timeout=25.0,
    )
    assert in_finish.is_set()
    assert transport_stopped.is_set()
    successor, after = await host.identity(ws)
    assert successor is not channel
    assert alive(after["pid"]) and after["pid"] != before["pid"]
    assert successor.bot_prefix == "[recovered] "
    assert ws.channel_manager.get_config_apply_status(KEY)["mode"] == (
        "forced_replace"
    )


@pytest.mark.asyncio
async def test_console_hot_apply_preserves_starting_sibling_channel(
    host,
    monkeypatch,
):
    """Blocker 3: Console hot-apply must not invalidate Feishu startup ref."""
    ws = await host.workspace("sibling-hot-apply")
    feishu_ref_before = getattr(ws._config.channels, KEY)

    entered = threading.Event()
    release = threading.Event()
    original_prepare = _ChannelStartContext.prepare

    def gated_prepare(self):
        if self.key == KEY:
            entered.set()
            assert release.wait(timeout=5.0)
        return original_prepare(self)

    monkeypatch.setattr(_ChannelStartContext, "prepare", gated_prepare)

    load_task = asyncio.create_task(
        host.loader.load_plugin_from_path(host.artifact()),
    )
    try:
        await asyncio.wait_for(asyncio.to_thread(entered.wait, 5.0), 6.0)
        assert not load_task.done()

        console_update = _host_channel_update(
            ws,
            "console",
            show_tool_calls=False,
            tool_call_max_length=90,
        )
        outcome = await ws.channel_manager.apply_channel_config(
            "console",
            console_update,
        )
        assert outcome == "hot_apply"
        assert getattr(ws._config.channels, KEY) is feishu_ref_before

        release.set()
        await load_task

        feishu_channel, info = await host.identity(ws)
        assert feishu_channel is not None and alive(info["pid"])
        console_channel = await ws.channel_manager.get_channel("console")
        assert console_channel is not None
        assert console_channel._display_config.show_tool_calls is False
        assert console_channel._display_config.tool_call_max_length == 90
    finally:
        release.set()
        await asyncio.gather(load_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_full_reload_restore_uses_last_applied_channel_account(host):
    """Blocker 4: Failed full reload restores account B, not boot A or disk C."""
    ws = await host.workspace("restore-applied-account")
    getattr(ws._config.channels, KEY).bot_prefix = "acct-A:"
    getattr(
        ws.channel_manager._workspace_config.channels,
        KEY,
    ).bot_prefix = "acct-A:"
    await host.loader.load_plugin_from_path(host.artifact())
    _, before = await host.identity(ws)
    assert before["config"]["bot_prefix"] == "acct-A:"

    # Switch Feishu via single-channel apply from acct-A to acct-B.
    ws_cfg_b = _host_channel_update(ws, bot_prefix="acct-B:")
    assert (
        await ws.channel_manager.apply_channel_config(
            KEY,
            ws_cfg_b,
            drain_wait_timeout=1.0,
        )
        == "scheduled"
    )
    await eventually(
        lambda: ws.channel_manager.get_config_apply_status(KEY)["state"]
        == "applied",
        timeout=25.0,
    )
    _, after_b = await host.identity(ws)
    assert after_b["config"]["bot_prefix"] == "acct-B:"

    # Mutate boot _workspace_config back to A and ws._config to unapplied C.
    getattr(
        ws.channel_manager._workspace_config.channels,
        KEY,
    ).bot_prefix = "acct-A:"
    getattr(ws._config.channels, KEY).bot_prefix = "acct-C:"

    await ws.channel_manager.stop_all(channel_handoff=True)
    mgr = MultiAgentManager()
    await mgr._restore_channels(ws, [KEY])

    _, restored = await host.identity(ws)
    assert alive(restored["pid"])
    assert restored["config"]["bot_prefix"] == "acct-B:"


@pytest.mark.asyncio
async def test_restart_channel_during_switching_waits_and_keeps_running(
    host,
    monkeypatch,
):
    """Manual restart during switching waits for swap instead of 404/stuck."""
    ws = await host.workspace("restart-mid-switch")
    await host.loader.load_plugin_from_path(host.artifact())
    _, before = await host.identity(ws)
    assert alive(before["pid"])

    disk_cfg = load_agent_config(ws.agent_id)
    getattr(disk_cfg.channels, KEY).bot_prefix = "[switched] "
    save_agent_config(ws.agent_id, disk_cfg)

    start_entered = asyncio.Event()
    start_release = asyncio.Event()
    original_start_one = ws.channel_manager.start_one
    start_calls: list[str] = []
    fail_prefixes: set[str] = set()
    gate_prefix = {"value": "[switched] "}

    async def gated_start_one(key, config, **kwargs):
        if key == KEY:
            channels_obj = config.channels
            raw_ch = (
                channels_obj.get(KEY)
                if isinstance(channels_obj, dict)
                else getattr(channels_obj, KEY, None)
            )
            prefix = (
                raw_ch.get("bot_prefix", "")
                if isinstance(raw_ch, dict)
                else getattr(raw_ch, "bot_prefix", "")
            )
            start_calls.append(prefix)
            if gate_prefix["value"] == prefix:
                gate_prefix["value"] = ""
                start_entered.set()
                await start_release.wait()
            if prefix in fail_prefixes:
                raise RuntimeError("LOGIN_REJECTED")
        return await original_start_one(key, config, **kwargs)

    monkeypatch.setattr(
        ws.channel_manager,
        "start_one",
        gated_start_one,
    )

    assert (
        await ws.channel_manager.apply_channel_config(
            KEY,
            disk_cfg,
            drain_wait_timeout=1.0,
        )
        == "scheduled"
    )
    await asyncio.wait_for(start_entered.wait(), timeout=15.0)
    # Old instance has exited; background switch is paused mid-start.
    assert await ws.channel_manager.get_channel(KEY) is None
    assert ws.channel_manager.get_config_apply_status(KEY)["state"] == (
        "switching"
    )

    restart_task = asyncio.create_task(ws.channel_manager.restart_channel(KEY))
    restart_fail_task: asyncio.Task[dict[str, Any]] | None = None
    try:
        await asyncio.sleep(0.05)
        assert not restart_task.done()

        start_release.set()
        result = await asyncio.wait_for(restart_task, timeout=25.0)
        assert result["status"] == "restarted"
        assert start_calls == ["[switched] "]
        _, after = await host.identity(ws)
        assert alive(after["pid"]) and after["pid"] != before["pid"]
        assert after["config"]["bot_prefix"] == "[switched] "
        assert ws.channel_manager.get_config_apply_status(KEY)["state"] == (
            "applied"
        )

        # Now switch to a rejected target while a concurrent restart arrives:
        # restart must report failure without stopping rolled-back channel.
        bad_cfg = load_agent_config(ws.agent_id)
        getattr(bad_cfg.channels, KEY).bot_prefix = "[bad] "
        save_agent_config(ws.agent_id, bad_cfg)
        start_calls.clear()
        fail_prefixes.add("[bad] ")
        start_entered.clear()
        start_release.clear()
        gate_prefix["value"] = "[bad] "

        assert (
            await ws.channel_manager.apply_channel_config(
                KEY,
                bad_cfg,
                drain_wait_timeout=1.0,
            )
            == "scheduled"
        )
        await asyncio.wait_for(start_entered.wait(), timeout=15.0)
        restart_fail_task = asyncio.create_task(
            ws.channel_manager.restart_channel(KEY),
        )
        await asyncio.sleep(0.05)
        start_release.set()
        with pytest.raises(RuntimeError, match="LOGIN_REJECTED"):
            await asyncio.wait_for(restart_fail_task, timeout=30.0)

        # "[bad] " attempted once, rolled back to "[switched] " and kept live.
        assert start_calls == ["[bad] ", "[switched] "]
        _, preserved = await host.identity(ws)
        assert alive(preserved["pid"])
        assert preserved["config"]["bot_prefix"] == "[switched] "
        assert (
            ws.channel_manager.get_config_apply_status(KEY)["rolled_back"]
            is True
        )

        # An explicit retry may try B again, but must keep A on rejection.
        start_calls.clear()
        with pytest.raises(RuntimeError, match="LOGIN_REJECTED"):
            await ws.channel_manager.restart_channel(KEY)
        assert start_calls == ["[bad] ", "[switched] "]
        _, retried_worker = await host.identity(ws)
        assert retried_worker["config"]["bot_prefix"] == "[switched] "
        status = ws.channel_manager.get_config_apply_status(KEY)
        assert status["state"] == "failed" and status["rolled_back"]

        # Subsequent standalone restart retries cleanly once target recovers.
        fail_prefixes.clear()
        retried = await ws.channel_manager.restart_channel(KEY)
        assert retried["status"] == "restarted"
        _, recovered = await host.identity(ws)
        assert alive(recovered["pid"])
        assert recovered["config"]["bot_prefix"] == "[bad] "
    finally:
        start_release.set()
        pending = [restart_task]
        if restart_fail_task is not None:
            pending.append(restart_fail_task)
        await asyncio.gather(*pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_manual_restart_keeps_worker_on_invalid_config(host):
    """Keep the current worker online until restart can read its config."""
    ws = await host.workspace("restart-invalid-config")
    await host.loader.load_plugin_from_path(host.artifact())
    channel, before = await host.identity(ws)
    path = ws.workspace_dir / "agent.json"
    original = path.read_bytes()
    try:
        path.write_bytes(b"{")
        with pytest.raises(ConfigurationException, match="invalid JSON"):
            await ws.channel_manager.restart_channel(KEY)

        assert await ws.channel_manager.get_channel(KEY) is channel
        _, current = await host.identity(ws)
        assert current["pid"] == before["pid"]
    finally:
        path.write_bytes(original)

    await ws.channel_manager.restart_channel(KEY)
    _, after = await host.identity(ws)
    assert after["pid"] != before["pid"]


@pytest.mark.asyncio
async def test_manual_restart_uses_config_saved_during_stop(host, monkeypatch):
    """Use the saved account without reconnecting to the old one first."""
    ws = await host.workspace("alpha")
    await host.loader.load_plugin_from_path(host.artifact())
    manager = ws.channel_manager
    channel, _ = await host.identity(ws)
    stop = channel.stop
    updated = load_agent_config(ws.agent_id)
    getattr(updated.channels, KEY).app_id = "beta"

    async def save_during_stop():
        save_agent_config(ws.agent_id, updated)
        await manager.apply_channel_config(KEY, updated)
        return await stop()

    monkeypatch.setattr(channel, "stop", save_during_stop)
    await manager.restart_channel(KEY)
    await eventually(lambda: not manager.has_pending_config_applies())
    logins = rows(host.ledger, "connected")
    assert [row["config"]["app_id"] for row in logins] == ["alpha", "beta"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["drain", "login", "rollback_failure"])
async def test_rejected_save_during_restart_attempts_once(
    host,
    monkeypatch,
    phase,
):
    """One rejected save should cause one login and one rollback attempt."""
    ws = await host.workspace("alpha")
    await host.loader.load_plugin_from_path(host.artifact())
    manager = ws.channel_manager
    channel, _ = await host.identity(ws)
    stop, start = channel.stop, manager._start_owned
    attempts = []
    updated = load_agent_config(ws.agent_id)
    getattr(updated.channels, KEY).app_id = "beta"

    async def save_beta():
        save_agent_config(ws.agent_id, updated)
        await manager.apply_channel_config(
            KEY,
            updated,
            show_tool_details=True,
        )
        await eventually(lambda: KEY in manager.switching_channels())

    async def stop_alpha():
        if phase != "login":
            await save_beta()
        return await stop()

    async def start_account(candidate):
        account = candidate._launch_spec.config["app_id"]
        attempts.append(account)
        if account == "beta":
            raise RuntimeError("LOGIN_REJECTED")
        if phase == "rollback_failure":
            raise RuntimeError("RESTORE_FAILED")
        if phase == "login" and len(attempts) == 1:
            await save_beta()
        await start(candidate)

    monkeypatch.setattr(channel, "stop", stop_alpha)
    monkeypatch.setattr(manager, "_start_owned", start_account)
    with pytest.raises(RuntimeError, match="LOGIN_REJECTED"):
        await manager.restart_channel(KEY)
    await eventually(
        lambda: not manager.has_pending_config_applies(),
        timeout=30,
    )
    expected = ["alpha"] if phase == "login" else []
    assert attempts == [*expected, "beta", "alpha"]
    status = manager.get_config_apply_status(KEY)
    assert status["state"] == "failed"
    assert status["error"] == "LOGIN_REJECTED"
    assert status["rolled_back"] is (phase != "rollback_failure")
    assert (
        getattr(load_agent_config(ws.agent_id).channels, KEY).app_id == "beta"
    )
    if phase == "rollback_failure":
        assert not manager.has_channel(KEY)
    else:
        _, current = await host.identity(ws)
        assert current["config"]["app_id"] == "alpha"


@pytest.mark.asyncio
async def test_hot_apply_during_manual_restart_lands_on_new_instance(
    host,
    monkeypatch,
):
    """Hot-applying ACL during manual restart updates the final new PID."""
    ws = await host.workspace("hot-apply-during-restart")
    await host.loader.load_plugin_from_path(host.artifact())
    old_channel, before = await host.identity(ws)
    assert alive(before["pid"])
    assert old_channel.access_control_group is False

    stale_cfg = load_agent_config(ws.agent_id)
    updated_cfg = load_agent_config(ws.agent_id)
    getattr(updated_cfg.channels, KEY).access_control_group = True
    save_agent_config(ws.agent_id, updated_cfg)

    # Simulate restart starting with the pre-save snapshot while draining old.
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        lambda _aid: stale_cfg,
    )

    started = asyncio.Event()
    release = asyncio.Event()

    async def busy_stream(_payload):
        started.set()
        await release.wait()
        yield "data: done\n\n"

    assert ws.sessions.start_if_idle(
        "restart-drain",
        RunRequest(None, busy_stream, owner=ws, channel_id=KEY),
    )
    await started.wait()

    restart_task = asyncio.create_task(ws.channel_manager.restart_channel(KEY))
    hot_task: asyncio.Task[str] | None = None
    try:
        await eventually(
            lambda: KEY in ws.channel_manager._channel_lifecycle_locks
            and ws.channel_manager._channel_lifecycle_locks[KEY].locked(),
            timeout=5.0,
        )

        # Save ACL=True while manual restart is holding the lifecycle lock.
        hot_task = asyncio.create_task(
            ws.channel_manager.apply_channel_config(KEY, updated_cfg),
        )
        await asyncio.sleep(0.05)
        assert not hot_task.done()
        assert old_channel.access_control_group is False

        release.set()
        restart_res, hot_res = await asyncio.wait_for(
            asyncio.gather(restart_task, hot_task),
            timeout=25.0,
        )
        assert restart_res["status"] == "restarted"
        assert hot_res == "hot_apply"

        new_channel, after = await host.identity(ws)
        assert new_channel is not old_channel
        assert alive(after["pid"]) and after["pid"] != before["pid"]
        assert new_channel.access_control_group is True
        assert (
            ws.channel_manager._applied_channel_configs[KEY][
                "access_control_group"
            ]
            is True
        )
        assert getattr(ws._config.channels, KEY).access_control_group is True
        assert (
            await ws.channel_manager.apply_channel_config(KEY, updated_cfg)
            == "noop"
        )
    finally:
        release.set()
        pending_tasks = [restart_task]
        if hot_task is not None:
            pending_tasks.append(hot_task)
        await asyncio.gather(*pending_tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_save_back_to_a_while_manual_restart_connecting_b(
    host,
    monkeypatch,
):
    """Saving A while manual restart is logging in B converges worker to A."""
    ws = await host.workspace("restart-login-revert")
    cfg_a = load_agent_config(ws.agent_id)
    getattr(cfg_a.channels, KEY).bot_prefix = "acct-A:"
    save_agent_config(ws.agent_id, cfg_a)
    getattr(ws._config.channels, KEY).bot_prefix = "acct-A:"
    getattr(
        ws.channel_manager._workspace_config.channels,
        KEY,
    ).bot_prefix = "acct-A:"
    await host.loader.load_plugin_from_path(host.artifact())
    _, before = await host.identity(ws)
    assert before["config"]["bot_prefix"] == "acct-A:"

    # Put A in an active turn, save B -> waiting_drain.
    turn_started = asyncio.Event()
    turn_release = asyncio.Event()

    async def busy_stream(_payload):
        turn_started.set()
        await turn_release.wait()
        yield "data: done\n\n"

    assert ws.sessions.start_if_idle(
        "active-reply",
        RunRequest(None, busy_stream, owner=ws, channel_id=KEY),
    )
    await turn_started.wait()

    cfg_b = load_agent_config(ws.agent_id)
    getattr(cfg_b.channels, KEY).bot_prefix = "acct-B:"
    save_agent_config(ws.agent_id, cfg_b)
    assert (
        await ws.channel_manager.apply_channel_config(
            KEY,
            cfg_b,
            drain_wait_timeout=10.0,
        )
        == "scheduled"
    )

    # Gate _start_owned while B is already registered and logging in.
    login_entered = asyncio.Event()
    login_release = asyncio.Event()
    original_start_owned = ws.channel_manager._start_owned
    gated = {"done": False}

    async def gated_start_owned(channel):
        if channel.channel == KEY and not gated["done"]:
            gated["done"] = True
            login_entered.set()
            await login_release.wait()
        return await original_start_owned(channel)

    monkeypatch.setattr(ws.channel_manager, "_start_owned", gated_start_owned)

    restart_task = asyncio.create_task(ws.channel_manager.restart_channel(KEY))
    try:
        # Let restart_channel enter shared waiting on the active waiting_drain.
        await asyncio.sleep(0.05)
        assert not restart_task.done()
        turn_release.set()
        await asyncio.wait_for(login_entered.wait(), timeout=15.0)

        # Save A back on disk while B is logging in.
        cfg_a_latest = load_agent_config(ws.agent_id)
        getattr(cfg_a_latest.channels, KEY).bot_prefix = "acct-A:"
        save_agent_config(ws.agent_id, cfg_a_latest)
        assert (
            await ws.channel_manager.apply_channel_config(KEY, cfg_a_latest)
            == "coalesced"
        )

        login_release.set()
        result = await asyncio.wait_for(restart_task, timeout=40.0)
        assert result["status"] == "restarted"
        _, final = await host.identity(ws)
        assert alive(final["pid"])
        assert final["config"]["bot_prefix"] == "acct-A:"
        assert ws.channel_manager.get_config_apply_status(KEY)["state"] == (
            "applied"
        )
    finally:
        turn_release.set()
        login_release.set()
        await asyncio.gather(restart_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_manual_restart_drain_timeout_preserves_waiting_config_switch(
    host,
    monkeypatch,
):
    """Manual restart drain timeout must not discard an active waiting_drain."""
    monkeypatch.setattr(
        "qwenpaw.app.channels.manager._CHANNEL_DRAIN_TIMEOUT",
        0.25,
    )
    ws = await host.workspace("restart-drain-timeout-preserves")
    cfg_a = load_agent_config(ws.agent_id)
    getattr(cfg_a.channels, KEY).bot_prefix = "acct-A:"
    save_agent_config(ws.agent_id, cfg_a)
    getattr(ws._config.channels, KEY).bot_prefix = "acct-A:"
    getattr(
        ws.channel_manager._workspace_config.channels,
        KEY,
    ).bot_prefix = "acct-A:"
    await host.loader.load_plugin_from_path(host.artifact())
    _, before = await host.identity(ws)
    assert before["config"]["bot_prefix"] == "acct-A:"

    turn_started = asyncio.Event()
    turn_release = asyncio.Event()

    async def busy_stream(_payload):
        turn_started.set()
        await turn_release.wait()
        yield "data: done\n\n"

    assert ws.sessions.start_if_idle(
        "long-reply",
        RunRequest(None, busy_stream, owner=ws, channel_id=KEY),
    )
    await turn_started.wait()
    try:
        cfg_b = load_agent_config(ws.agent_id)
        getattr(cfg_b.channels, KEY).bot_prefix = "acct-B:"
        save_agent_config(ws.agent_id, cfg_b)
        assert (
            await ws.channel_manager.apply_channel_config(
                KEY,
                cfg_b,
                drain_wait_timeout=10.0,
            )
            == "scheduled"
        )
        assert ws.channel_manager.get_config_apply_status(KEY)["state"] == (
            "waiting_drain"
        )

        # Manual restart hits its own short drain timeout, raising 500 error.
        with pytest.raises(QuiescenceError, match="CHANNEL_DRAIN_TIMEOUT"):
            await ws.channel_manager.restart_channel(KEY)

        # Original waiting_drain task must remain alive to finish switching B.
        assert ws.channel_manager.has_pending_config_applies()
        assert ws.channel_manager.get_config_apply_status(KEY)["state"] == (
            "waiting_drain"
        )

        turn_release.set()
        await eventually(
            lambda: ws.channel_manager.get_config_apply_status(KEY)["state"]
            == "applied",
            timeout=25.0,
        )
        _, after = await host.identity(ws)
        assert alive(after["pid"]) and after["pid"] != before["pid"]
        assert after["config"]["bot_prefix"] == "acct-B:"
        assert not ws.channel_manager.has_pending_config_applies()
    finally:
        turn_release.set()


@pytest.mark.asyncio
async def test_waiting_drain_restart_failed_login_attempts_once_and_rolls_back(
    host,
    monkeypatch,
):
    """P1-2: restart during waiting_drain shares swap & rolls back on fail."""
    ws = await host.workspace("restart-waiting-drain-fail-rollback")
    cfg_a = load_agent_config(ws.agent_id)
    getattr(cfg_a.channels, KEY).bot_prefix = "acct-A:"
    save_agent_config(ws.agent_id, cfg_a)
    getattr(ws._config.channels, KEY).bot_prefix = "acct-A:"
    getattr(
        ws.channel_manager._workspace_config.channels,
        KEY,
    ).bot_prefix = "acct-A:"
    await host.loader.load_plugin_from_path(host.artifact())
    _, before = await host.identity(ws)
    assert before["config"]["bot_prefix"] == "acct-A:"

    start_calls: list[str] = []
    original_start_one = ws.channel_manager.start_one

    async def rejecting_start_one(key, config, **kwargs):
        if key == KEY:
            channels_obj = config.channels
            raw_ch = (
                channels_obj.get(KEY)
                if isinstance(channels_obj, dict)
                else getattr(channels_obj, KEY, None)
            )
            prefix = (
                raw_ch.get("bot_prefix", "")
                if isinstance(raw_ch, dict)
                else getattr(raw_ch, "bot_prefix", "")
            )
            start_calls.append(prefix)
            if prefix == "acct-B:":
                raise RuntimeError("LOGIN_REJECTED")
        return await original_start_one(key, config, **kwargs)

    monkeypatch.setattr(
        ws.channel_manager,
        "start_one",
        rejecting_start_one,
    )

    turn_started = asyncio.Event()
    turn_release = asyncio.Event()

    async def busy_stream(_payload):
        turn_started.set()
        await turn_release.wait()
        yield "data: done\n\n"

    assert ws.sessions.start_if_idle(
        "active-reply",
        RunRequest(None, busy_stream, owner=ws, channel_id=KEY),
    )
    await turn_started.wait()

    cfg_b = load_agent_config(ws.agent_id)
    getattr(cfg_b.channels, KEY).bot_prefix = "acct-B:"
    save_agent_config(ws.agent_id, cfg_b)
    assert (
        await ws.channel_manager.apply_channel_config(
            KEY,
            cfg_b,
            drain_wait_timeout=10.0,
        )
        == "scheduled"
    )

    restart_task = asyncio.create_task(ws.channel_manager.restart_channel(KEY))
    try:
        await asyncio.sleep(0.05)
        assert not restart_task.done()
        turn_release.set()

        with pytest.raises(RuntimeError, match="LOGIN_REJECTED"):
            await asyncio.wait_for(restart_task, timeout=30.0)

        # B attempted only once; A rolled back cleanly and disk still holds B.
        assert start_calls == ["acct-B:", "acct-A:"]
        _, restored = await host.identity(ws)
        assert alive(restored["pid"])
        assert restored["config"]["bot_prefix"] == "acct-A:"
        status = ws.channel_manager.get_config_apply_status(KEY)
        assert status["state"] == "failed"
        assert status["rolled_back"] is True
        disk_after = load_agent_config(ws.agent_id)
        assert getattr(disk_after.channels, KEY).bot_prefix == "acct-B:"
    finally:
        turn_release.set()
        await asyncio.gather(restart_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_post_commit_remote_auth_rejection_keeps_saved_config(host):
    """Post-commit remote auth rejection keeps new config without rollback."""
    ws = await host.workspace(f"post-commit-remote-reject")
    cfg_a = load_agent_config(ws.agent_id)
    getattr(cfg_a.channels, KEY).bot_prefix = f"acct-A:"
    save_agent_config(ws.agent_id, cfg_a)
    getattr(ws._config.channels, KEY).bot_prefix = f"acct-A:"
    getattr(
        ws.channel_manager._workspace_config.channels,
        KEY,
    ).bot_prefix = f"acct-A:"

    source = host.artifact(f"1.0.0")
    code = source / f"sample.py"
    code.write_text(
        code.read_text().replace(
            f'        if globals().get(f"FAIL_CONNECT"):\n',
            f"        if config.get('bot_prefix') == 'acct-B:':\n"
            f"            record('remote_auth_rejected')\n"
            f"            await self._context.set_platform_state('failed')\n"
            f"            return\n"
            f'        if globals().get(f"FAIL_CONNECT"):\n',
        ),
        encoding=f"utf-8",
    )
    await host.loader.load_plugin_from_path(source)
    _, before = await host.identity(ws)
    assert before[f"config"][f"bot_prefix"] == f"acct-A:"

    cfg_b = load_agent_config(ws.agent_id)
    getattr(cfg_b.channels, KEY).bot_prefix = f"acct-B:"
    save_agent_config(ws.agent_id, cfg_b)
    result = await ws.channel_manager.apply_channel_config(
        KEY,
        cfg_b,
        drain_wait_timeout=5.0,
    )
    assert result in {f"applied", f"scheduled"}
    await eventually(
        lambda: ws.channel_manager.get_config_apply_status(KEY)[f"state"]
        == f"applied",
        timeout=15.0,
    )
    channel, after = await host.identity(ws)
    assert after[f"config"][f"bot_prefix"] == f"acct-B:"
    assert after[f"pid"] != before[f"pid"]
    await eventually(
        lambda: channel.channel_process.health_snapshot()[f"platform_state"]
        == f"failed",
        timeout=10.0,
    )
    status = ws.channel_manager.get_config_apply_status(KEY)
    assert status[f"state"] == f"applied"
    assert not status.get(f"rolled_back")
    assert rows(host.ledger, f"remote_auth_rejected")


@pytest.mark.asyncio
async def test_cancel_before_replacement_runs(monkeypatch):
    manager, _, _ = _make_fake_manager(monkeypatch, {})
    replacement = _FakeChannel(f"demo", {}, _dummy_process)
    spawn = manager._spawn_channel_start_task

    def cancel_on_publish(target):
        task = spawn(target)
        asyncio.current_task().cancel()
        return task

    monkeypatch.setattr(
        manager,
        f"_spawn_channel_start_task",
        cancel_on_publish,
    )
    config = SimpleNamespace(channels={f"demo": {f"enabled": True}})
    with pytest.raises(asyncio.CancelledError):
        await manager.replace_channel(replacement, config)
    assert replacement.stopped and not replacement.started
    assert not manager.has_channel(f"demo")


@pytest.mark.asyncio
async def test_hot_apply_during_same_channel_start(host, monkeypatch):
    ws = await host.workspace(f"hot-apply")
    manager = ws.channel_manager
    await host.loader.install_plugin_files(host.artifact())
    entered = asyncio.Event()
    release = asyncio.Event()
    prepare = IsolatedChannelProxy.start_prepare

    async def pause(proxy, **options):
        entered.set()
        await release.wait()
        await prepare(proxy, **options)

    monkeypatch.setattr(IsolatedChannelProxy, f"start_prepare", pause)
    await host.loader.load_all_plugins()
    await host.loader.activate_all_loaded()
    try:
        await asyncio.wait_for(entered.wait(), 10)
        channel = await manager.get_channel(KEY)
        update = _host_channel_update(ws, show_tool_calls=False)
        assert await manager.apply_channel_config(KEY, update) == f"hot_apply"
    finally:
        release.set()
    await manager._channel_targets[KEY].task
    assert await manager.get_channel(KEY) is channel
    assert channel._display_config.show_tool_calls is False
    assert manager._applied_channel_configs[KEY][f"show_tool_calls"] is False
    assert await manager.apply_channel_config(KEY, update) == f"noop"
