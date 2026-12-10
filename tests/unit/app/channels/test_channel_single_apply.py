# -*- coding: utf-8 -*-
"""Unit tests for Phase 3 single-channel Layer A/B config application."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import threading
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

from qwenpaw.app.channels.base import BaseChannel
from qwenpaw.app.channels.config_apply import (
    classify_channel_change,
    canonicalize_channel_config,
)
from qwenpaw.app.channels.manager import ChannelManager, _ChannelStartContext
from qwenpaw.app.multi_agent_manager import MultiAgentManager
from qwenpaw.app.task_tracker import TaskTracker
from tests.channel_support.host import Host, KEY
from tests.channel_support.process import alive, eventually


class _FakeChannel(BaseChannel):
    """In-memory controllable channel for testing single-channel apply."""

    def __init__(
        self,
        channel_key: str,
        config: dict[str, Any],
        process,
        *,
        generation: int = 1,
        fail_on_start: bool = False,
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
        self.fail_on_start = fail_on_start
        self.started = False
        self.stopped = False
        self._on_consume = on_consume

    async def start(self) -> None:
        if self.fail_on_start:
            raise RuntimeError("AUTH_FAILED")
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

    # Build updated config changing only Layer A host-only fields.
    updated_cfg = getattr(ws._config.channels, KEY).model_dump()
    updated_cfg["access_control_group"] = True
    updated_cfg["show_tool_calls"] = False
    updated_cfg["tool_call_max_length"] = 120
    new_ws_cfg = SimpleNamespace(
        id=ws.agent_id,
        language="zh",
        show_tool_details=True,
        channels={KEY: updated_cfg},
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
    gen_counter = {"qq": 1}

    async def on_consume(ch: _FakeChannel, payload: Any) -> None:
        if ch.channel == "qq":
            if ch.generation == 1:
                qq_started.set()
                await asyncio.sleep(60.0)
            else:
                qq_post_restart.append(payload["text"])
        else:
            sibling_seen.append(payload["text"])

    async def dummy_process(_req):
        if False:
            yield None

    qq_v1 = _FakeChannel(
        "qq",
        {"enabled": True, "app_id": "v1"},
        dummy_process,
        generation=1,
        on_consume=on_consume,
    )
    feishu_v1 = _FakeChannel(
        "feishu",
        {"enabled": True, "app_id": "f1"},
        dummy_process,
        generation=1,
        on_consume=on_consume,
    )
    manager = ChannelManager([qq_v1, feishu_v1])
    ws = SimpleNamespace(
        agent_id="default",
        workspace_dir=None,
        task_tracker=TaskTracker(),
        _config=SimpleNamespace(language="en"),
    )
    manager._process = dummy_process
    manager._agent_language = "en"
    manager.set_workspace(ws)
    manager._applied_channel_configs = {
        "qq": canonicalize_channel_config({"enabled": True, "app_id": "v1"}),
        "feishu": canonicalize_channel_config(
            {"enabled": True, "app_id": "f1"},
        ),
    }

    def fake_instantiate(key, workspace_config, **_kwargs):
        raw = workspace_config.channels[key]
        gen_counter[key] = gen_counter.get(key, 1) + 1
        return _FakeChannel(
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

    await manager.start_all()
    await eventually(lambda: qq_v1.started and feishu_v1.started)
    try:
        # Put QQ into a long-running turn + 1 queued follow-up message.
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

        # Trigger QQ connection change with a short test drain budget (0.3s).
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

        # Wait for QQ's forced replacement to complete.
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
    gen_counter = {"qq": 1}

    async def on_consume(ch: _FakeChannel, _payload: Any) -> None:
        if ch.generation == 1:
            qq_started.set()
            await qq_release.wait()

    async def dummy_process(_req):
        if False:
            yield None

    qq_v1 = _FakeChannel(
        "qq",
        {"enabled": True, "app_id": "v1"},
        dummy_process,
        generation=1,
        on_consume=on_consume,
    )
    manager = ChannelManager([qq_v1])
    ws = SimpleNamespace(
        agent_id="default",
        workspace_dir=None,
        task_tracker=TaskTracker(),
        _config=SimpleNamespace(language="zh"),
    )
    manager._process = dummy_process
    manager.set_workspace(ws)
    manager._applied_channel_configs = {
        "qq": canonicalize_channel_config({"enabled": True, "app_id": "v1"}),
    }

    def fake_instantiate(key, workspace_config, **_kwargs):
        raw = workspace_config.channels[key]
        gen_counter[key] = gen_counter.get(key, 1) + 1
        return _FakeChannel(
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

        # First save -> waiting_drain, then revert back to v1 -> cancelled.
        cfg_v2 = SimpleNamespace(
            id="default",
            channels={"qq": {"enabled": True, "app_id": "v2"}},
        )
        cfg_v1 = SimpleNamespace(
            id="default",
            channels={"qq": {"enabled": True, "app_id": "v1"}},
        )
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

        # Double save while busy: v2 then v3 -> coalesces without resetting
        # deadline, then graceful replace runs v3 when turn finishes.
        cfg_v3 = SimpleNamespace(
            id="default",
            channels={"qq": {"enabled": True, "app_id": "v3"}},
        )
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
        assert qq_final is not None
        assert qq_final.config["app_id"] == "v3"
        assert manager.get_config_apply_status("qq")["mode"] == (
            "graceful_replace"
        )
        assert manager.get_config_apply_status("qq")["interrupted_count"] == 0
    finally:
        qq_release.set()
        await manager.stop_all()


@pytest.mark.asyncio
async def test_failed_new_config_rolls_back_to_previous_config(monkeypatch):
    """Bad new credentials roll back to last applied config and dedup retries."""

    async def dummy_process(_req):
        if False:
            yield None

    qq_v1 = _FakeChannel(
        "qq",
        {"enabled": True, "app_id": "good"},
        dummy_process,
        generation=1,
    )
    manager = ChannelManager([qq_v1])
    ws = SimpleNamespace(
        agent_id="default",
        workspace_dir=None,
        task_tracker=TaskTracker(),
        _config=SimpleNamespace(language="zh"),
    )
    manager._process = dummy_process
    manager.set_workspace(ws)
    manager._applied_channel_configs = {
        "qq": canonicalize_channel_config({"enabled": True, "app_id": "good"}),
    }

    def fake_instantiate(key, workspace_config, **_kwargs):
        raw = workspace_config.channels[key]
        return _FakeChannel(
            key,
            raw,
            dummy_process,
            generation=2,
            fail_on_start=(raw.get("app_id") == "bad"),
        )

    monkeypatch.setattr(
        "qwenpaw.app.channels.manager.instantiate_channel",
        fake_instantiate,
    )
    monkeypatch.setattr(
        "qwenpaw.app.channels.registry.selected_process_channels",
        lambda: frozenset(),
    )

    await manager.start_all()
    await eventually(lambda: qq_v1.started)
    try:
        bad_cfg = SimpleNamespace(
            id="default",
            channels={"qq": {"enabled": True, "app_id": "bad"}},
        )
        assert (
            await manager.apply_channel_config(
                "qq",
                bad_cfg,
                drain_wait_timeout=1.0,
            )
            == "scheduled"
        )
        await eventually(
            lambda: manager.get_config_apply_status("qq")["state"] == "failed",
            timeout=5.0,
        )
        status = manager.get_config_apply_status("qq")
        assert status["rolled_back"] is True
        assert "AUTH_FAILED" in (status["error"] or "")

        # Channel must be running again with the previous "good" config.
        recovered = await manager.get_channel("qq")
        assert recovered is not None and recovered.started is True
        assert recovered.config["app_id"] == "good"

        # Submitting the exact same broken config again is deduped as noop.
        assert (
            await manager.apply_channel_config(
                "qq",
                bad_cfg,
                drain_wait_timeout=1.0,
            )
            == "noop"
        )
    finally:
        await manager.stop_all()


@pytest.mark.asyncio
async def test_residual_host_state_io_blocks_dual_connection(host):
    """Unresolved HOST_STATE_IO_PENDING fails cleanly without dual start."""
    host.registry.channel_runtime = replace(
        host.registry.channel_runtime,
        shutdown_timeout=0.4,
    )
    ws = await host.workspace("residual-guard")
    await host.loader.load_plugin_from_path(host.artifact())
    channel, before = await host.identity(ws)
    lease = channel._runtime_lease

    updated_cfg = getattr(ws._config.channels, KEY).model_dump()
    updated_cfg["bot_prefix"] = "[new] "
    new_ws_cfg = SimpleNamespace(
        id=ws.agent_id,
        language="zh",
        show_tool_details=True,
        channels={KEY: updated_cfg},
    )

    async with channel._state_lock:
        outcome = await ws.channel_manager.apply_channel_config(
            KEY,
            new_ws_cfg,
            drain_wait_timeout=0.1,
        )
        assert outcome == "scheduled"
        await eventually(
            lambda: ws.channel_manager.get_config_apply_status(KEY)["state"]
            == "failed",
            timeout=5.0,
        )
        status = ws.channel_manager.get_config_apply_status(KEY)
        assert status["rolled_back"] is False
        assert host.registry.runtime_owners.leases(KEY) == (lease,)
        assert await ws.channel_manager.get_channel(KEY) is channel
        assert not alive(before["pid"])

    # Once the residual state I/O clears, explicit restart retires the reaped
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
        # Block until transport stop interrupts the RPC.
        await transport_stopped.wait()
        raise RuntimeError("RpcClosedError")

    async def wrapped_stop(*args, **kwargs):
        transport_stopped.set()
        return await original_stop(*args, **kwargs)

    monkeypatch.setattr(channel, "_finish_cycle", hung_finish)
    monkeypatch.setattr(channel.channel_process, "stop", wrapped_stop)

    # Start a shielded _response_scope task tracked in TaskTracker.
    started_run = asyncio.Event()

    async def blocked_stream(_payload):
        async with channel._response_scope(
            {"response_handle": "h1", "_sdk_cycle": True},
            isolate_delivery_errors=True,
        ):
            started_run.set()
            await asyncio.sleep(60.0)
            yield "data: never\n\n"

    await ws.task_tracker.attach_or_start(
        "hung-run",
        None,
        blocked_stream,
        owner=ws,
        channel_id=KEY,
    )
    await started_run.wait()

    updated_cfg = getattr(ws._config.channels, KEY).model_dump()
    updated_cfg["bot_prefix"] = "[recovered] "
    new_ws_cfg = SimpleNamespace(
        id=ws.agent_id,
        language="zh",
        show_tool_details=True,
        channels={KEY: updated_cfg},
    )

    outcome = await ws.channel_manager.apply_channel_config(
        KEY,
        new_ws_cfg,
        drain_wait_timeout=0.1,
    )
    assert outcome == "scheduled"
    await eventually(
        lambda: ws.channel_manager.get_config_apply_status(KEY)["state"]
        == "applied",
        timeout=10.0,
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

        # Hot-apply Console while Feishu is paused mid-prepare.
        console_cfg = ws._config.channels.console.model_dump()
        console_cfg["show_tool_calls"] = False
        console_cfg["tool_call_max_length"] = 90
        console_update = SimpleNamespace(
            id=ws.agent_id,
            language="zh",
            show_tool_details=True,
            channels={"console": console_cfg},
        )
        outcome = await ws.channel_manager.apply_channel_config(
            "console",
            console_update,
        )
        assert outcome == "hot_apply"

        # Sibling Feishu config object identity must stay untouched.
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
    cfg_b = getattr(ws._config.channels, KEY).model_dump()
    cfg_b["bot_prefix"] = "acct-B:"
    ws_cfg_b = SimpleNamespace(
        id=ws.agent_id,
        language="zh",
        show_tool_details=True,
        channels={KEY: cfg_b},
    )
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
        timeout=5.0,
    )
    _, after_b = await host.identity(ws)
    assert after_b["config"]["bot_prefix"] == "acct-B:"

    # Mutate boot _workspace_config back to A and ws._config to unapplied C
    # (simulating stale manager boot config + newer unapplied disk config).
    getattr(
        ws.channel_manager._workspace_config.channels,
        KEY,
    ).bot_prefix = "acct-A:"
    getattr(ws._config.channels, KEY).bot_prefix = "acct-C:"

    # Simulate full reload stopping old channels then failing and restoring.
    await ws.channel_manager.stop_all(channel_handoff=True)
    mgr = MultiAgentManager()
    await mgr._restore_channels(ws, [KEY])

    _, restored = await host.identity(ws)
    assert alive(restored["pid"])
    assert restored["config"]["bot_prefix"] == "acct-B:"


@pytest.mark.asyncio
async def test_forced_replace_failure_preserves_forced_mode_and_count(
    host,
    monkeypatch,
):
    """Outer exception handler must preserve forced_replace + interrupted_count."""
    host.registry.channel_runtime = replace(
        host.registry.channel_runtime,
        shutdown_timeout=0.4,
    )
    monkeypatch.setattr(
        "qwenpaw.app.channels.manager.CHANNEL_FORCE_CANCEL_GRACE_TIMEOUT",
        0.2,
    )
    ws = await host.workspace("forced-residual-status")
    await host.loader.load_plugin_from_path(host.artifact())
    channel, _ = await host.identity(ws)

    # Make the channel busy so expiry enters the forced interrupt branch.
    started = asyncio.Event()

    async def busy_stream(_payload):
        started.set()
        await asyncio.sleep(60.0)
        yield "data: never\n\n"

    await ws.task_tracker.attach_or_start(
        "busy-1",
        None,
        busy_stream,
        owner=ws,
        channel_id=KEY,
    )
    await ws.task_tracker.attach_or_start(
        "busy-2",
        None,
        busy_stream,
        owner=ws,
        channel_id=KEY,
    )
    await started.wait()

    updated_cfg = getattr(ws._config.channels, KEY).model_dump()
    updated_cfg["bot_prefix"] = "[forced-fail] "
    new_ws_cfg = SimpleNamespace(
        id=ws.agent_id,
        language="zh",
        show_tool_details=True,
        channels={KEY: updated_cfg},
    )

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
            timeout=6.0,
        )
        status = ws.channel_manager.get_config_apply_status(KEY)
        assert status["mode"] == "forced_replace"
        assert status["interrupted_count"] >= 2
        assert status["rolled_back"] is False

    # Recover cleanly after releasing _state_lock so teardown succeeds.
    await ws.channel_manager.restart_channel(KEY)


@pytest.mark.asyncio
async def test_stop_one_cancels_pending_waiting_drain_on_plugin_disable(host):
    """Disabling/stopping a channel during waiting_drain cancels pending apply."""
    ws = await host.workspace("disable-during-wait")
    await host.loader.load_plugin_from_path(host.artifact())
    channel, _ = await host.identity(ws)

    started = asyncio.Event()
    release = asyncio.Event()

    async def busy_stream(_payload):
        started.set()
        await release.wait()
        yield "data: done\n\n"

    await ws.task_tracker.attach_or_start(
        "busy-disable",
        None,
        busy_stream,
        owner=ws,
        channel_id=KEY,
    )
    await started.wait()

    updated_cfg = getattr(ws._config.channels, KEY).model_dump()
    updated_cfg["bot_prefix"] = "[pending] "
    new_ws_cfg = SimpleNamespace(
        id=ws.agent_id,
        language="zh",
        show_tool_details=True,
        channels={KEY: updated_cfg},
    )
    assert (
        await ws.channel_manager.apply_channel_config(
            KEY,
            new_ws_cfg,
            drain_wait_timeout=10.0,
        )
        == "scheduled"
    )
    assert ws.channel_manager.has_pending_config_applies()

    # Disable/stop the channel via stop_one(expected=...) WHILE waiting_drain
    # is still active, then let the in-flight turn finish draining cleanly.
    handle = ws.channel_manager._channel_handle(channel)
    stop_task = asyncio.create_task(
        ws.channel_manager.stop_one(KEY, expected=handle),
    )
    await eventually(
        lambda: not ws.channel_manager.has_pending_config_applies(),
        timeout=3.0,
    )
    release.set()
    receipt = await stop_task
    assert receipt.stopped is True
    assert not ws.channel_manager.has_pending_config_applies()
    assert await ws.channel_manager.get_channel(KEY) is None
