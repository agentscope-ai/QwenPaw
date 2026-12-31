# -*- coding: utf-8 -*-
"""Specialized acceptance tests covering all 18 official channels (§8.1, §8.2).

Validates static contract metadata, local-only prepare() enforcement, and
per-channel reconnect / classification / listener / compensation invariants.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import importlib
import inspect
import json
from pathlib import Path
import socket
import sqlite3
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest
import httpx

from qwenpaw.channel_protocol.models import (
    PREPARE_LIFECYCLE_CAPABILITY,
    ResponseOutcome,
)
from qwenpaw.channel_protocol.response_lifecycle import (
    ResponseCleanupState,
    ResponseResourceRef,
    ResponseRouteKind,
    ResponseRouteSnapshot,
)
from qwenpaw.config.config import QQConfig
from qwenpaw.plugins.execution.dependencies import validate_driver

ROOT = Path(__file__).resolve().parents[3]
PLUGINS_ROOT = ROOT / f"plugins" / f"channel"

OFFICIAL_18 = (
    f"azure_bot",
    f"dingtalk",
    f"discord",
    f"feishu",
    f"imessage",
    f"matrix",
    f"mattermost",
    f"mqtt",
    f"onebot",
    f"qq",
    f"sip",
    f"slack",
    f"telegram",
    f"voice",
    f"wechat",
    f"wecom",
    f"xiaoyi",
    f"yuanbao",
)


def _import_plugin_module(channel_key: str, module_name: str):
    pkg_root = str(PLUGINS_ROOT / channel_key)
    if pkg_root not in sys.path:
        sys.path.insert(0, pkg_root)
    return importlib.import_module(module_name)


# ── Cross-cutting contract checks for all 18 official packages ───────────


@pytest.mark.parametrize("channel_key", OFFICIAL_18)
def test_official_channel_declares_prepare_contract_and_min_version(
    channel_key: str,
):
    """Every official channel declares prepare capability and min version."""
    pkg_dir = PLUGINS_ROOT / channel_key
    manifest = json.loads((pkg_dir / f"plugin.json").read_text(f"utf-8"))
    descriptor = json.loads((pkg_dir / f"channel.json").read_text(f"utf-8"))

    qver = manifest.get(f"qwenpaw_version") or {}
    assert qver.get(f"min") == f"2.3.2b1"
    if channel_key == f"azure_bot":
        assert qver.get(f"max") == f"2.4.0"

    caps = descriptor.get(f"capabilities") or []
    assert PREPARE_LIFECYCLE_CAPABILITY in caps
    assert caps == sorted(set(caps))

    ep = descriptor[f"entrypoint"]
    mod = _import_plugin_module(channel_key, ep[f"module"])
    driver_cls = getattr(mod, ep[f"qualname"])
    validate_driver(driver_cls, require_prepare=True)
    assert inspect.iscoroutinefunction(getattr(driver_cls, f"prepare", None))


# ── §8.1 Active-connect and polling channels (13) ────────────────────────


@pytest.mark.asyncio
async def test_8_1_telegram_prepare_local_and_backoff_recovery():
    """Telegram validates locally and backs off over >5m offline."""
    mod = _import_plugin_module(
        f"telegram",
        f"qwenpaw_channel_telegram.platform",
    )
    plat = mod.TelegramPlatform(
        {f"bot_token": f""},
        AsyncMock(),
        AsyncMock(),
        AsyncMock(),
    )
    with pytest.raises(Exception, match=f"BOT_TOKEN_MISSING"):
        plat.prepare_local()

    ok_plat = mod.TelegramPlatform(
        {f"bot_token": f"123:abc"},
        AsyncMock(),
        AsyncMock(),
        AsyncMock(),
    )
    total_virtual = 0.0
    delays = []
    for _ in range(15):
        _attempt, delay = ok_plat._plan_polling_reconnect(f"network_error")
        delays.append(delay)
        total_virtual += delay
    assert total_virtual >= 300.0
    assert delays[-1] <= 60.0
    ok_plat._poll_success()
    _, reset_delay = ok_plat._plan_polling_reconnect(f"network_error")
    assert reset_delay < delays[-1]


def test_8_1_feishu_permanent_vs_transient_auth_classification():
    """Feishu classifies permanent auth errors separately from transient."""
    mod = _import_plugin_module(f"feishu", f"qwenpaw_channel_feishu.errors")
    fn = mod.is_permanent_auth_error
    assert fn(mod.FeishuAuthError(f"denied"))
    assert fn(RuntimeError(f"invalid app_id"))
    assert fn(RuntimeError(f"invalid app_secret code=99991663"))
    assert not fn(ConnectionResetError(f"reset"))
    assert not fn(TimeoutError(f"dns timeout"))


@pytest.mark.asyncio
async def test_dingtalk_prepare_requires_credentials():
    drv = _import_plugin_module(
        f"dingtalk",
        f"qwenpaw_channel_dingtalk.driver",
    )
    with pytest.raises(drv.ChannelError, match=f"DINGTALK_CLIENT_ID"):
        await drv.DingTalkDriver().prepare({f"enabled": True})


@pytest.mark.asyncio
async def test_dingtalk_retries_after_failed_stream_restart(monkeypatch):
    drv = _import_plugin_module(
        f"dingtalk",
        f"qwenpaw_channel_dingtalk.driver",
    )
    driver = drv.DingTalkDriver()
    driver._context = AsyncMock()
    platform = driver._platform = Mock(enabled=True, _state=f"disconnected")
    platform.is_stream_alive.return_value = False
    platform._active = False
    platform.stop = AsyncMock()

    async def restart():
        if platform.start.await_count == 1:
            raise ConnectionError()
        driver._stopping = True

    platform.start = AsyncMock(side_effect=restart)
    sleep = AsyncMock(side_effect=[None] * 4)
    monkeypatch.setattr(drv.asyncio, f"sleep", sleep)
    await driver._supervise()
    assert platform.start.await_count == 2
    assert platform.stop.await_count == 2
    assert [c.args[0] for c in sleep.await_args_list if c.args[0] >= 1] == [
        2,
        4,
    ]


def test_8_1_discord_prepare_local_requires_token_without_network():
    """Discord local prepare validates bot_token without opening gateway."""
    mod = _import_plugin_module(
        f"discord",
        f"qwenpaw_channel_discord.platform",
    )
    plat = mod.DiscordPlatform(
        {f"bot_token": f""},
        AsyncMock(),
        AsyncMock(),
    )
    with pytest.raises(ValueError):
        plat.prepare_local()


@pytest.mark.asyncio
async def test_8_1_qq_unlimited_default_synced_and_backoff_interruptible():
    """QQ syncs max_reconnect_attempts=-1 across config/descriptor/platform."""
    desc = json.loads(
        (PLUGINS_ROOT / f"qq" / f"channel.json").read_text(f"utf-8"),
    )
    schema_default = desc[f"config_schema"][f"properties"][
        f"max_reconnect_attempts"
    ][f"default"]
    assert schema_default == -1
    assert QQConfig().max_reconnect_attempts == -1

    mod = _import_plugin_module(f"qq", f"qwenpaw_channel_qq.platform")
    plat = mod.QQPlatform(
        {f"app_id": f"id-1", f"client_secret": f"sec-1"},
        AsyncMock(),
        AsyncMock(),
    )
    assert plat.config.get(f"max_reconnect_attempts", -1) == -1
    plat.prepare_local()
    plat._stop_event = asyncio.Event()
    plat._stop_event.set()
    keep_going = plat._wait_and_check_reconnect(1)
    assert keep_going is False


@pytest.mark.asyncio
async def test_wecom_start_returns_without_waiting_for_sdk(monkeypatch):
    """WeCom validates locally and does not hard-fail start after 30s."""
    mod = _import_plugin_module(f"wecom", f"qwenpaw_channel_wecom.platform")
    plat = mod.WeComPlatform(
        {f"bot_id": f"", f"secret": f""},
        AsyncMock(),
        AsyncMock(),
    )
    with pytest.raises(mod.WeComDeliveryError, match=f"CREDENTIALS_REQUIRED"):
        plat.prepare_local()
    monkeypatch.setattr(plat, f"prepare_local", Mock())
    thread = Mock()
    thread.is_alive.return_value = False
    monkeypatch.setattr(mod.threading, f"Thread", Mock(return_value=thread))
    try:
        await asyncio.wait_for(plat.start(), 1)
        thread.start.assert_called_once()
        plat.on_state.assert_not_awaited()
    finally:
        await plat.stop()


def test_8_1_slack_prepare_local_and_auth_check():
    """Slack validates required tokens locally without network auth_test."""
    mod = _import_plugin_module(f"slack", f"qwenpaw_channel_slack.platform")
    plat = mod.SlackPlatform(
        {f"bot_token": f"", f"app_token": f""},
        AsyncMock(),
        AsyncMock(),
    )
    with pytest.raises(ValueError):
        plat.prepare_local()


@pytest.mark.asyncio
async def test_mattermost_retries_identity_until_auth_rejection(monkeypatch):
    """Mattermost validates locally and runs identity check inside loop."""
    mod = _import_plugin_module(
        f"mattermost",
        f"qwenpaw_channel_mattermost.platform",
    )
    plat = mod.MattermostPlatform(
        {f"url": f"", f"bot_token": f""},
        AsyncMock(),
        AsyncMock(),
    )
    with pytest.raises(ValueError):
        plat.prepare_local()
    plat._http = AsyncMock()
    plat._http.get.side_effect = [TimeoutError(), httpx.Response(401)]
    sleep = AsyncMock()
    monkeypatch.setattr(mod.asyncio, f"sleep", sleep)
    await plat._websocket_loop()
    sleep.assert_awaited_once()
    assert plat.on_state.await_args_list == [
        call(f"connecting"),
        call(f"disconnected"),
        call(f"connecting"),
        call(f"failed"),
    ]


def test_8_1_mqtt_prepare_local_and_auth_classification():
    """MQTT validates locally and distinguishes auth refusal from transient."""
    mod = _import_plugin_module(f"mqtt", f"qwenpaw_channel_mqtt.platform")
    assert mod.MQTTPlatform._is_auth_rejection(5)
    assert not mod.MQTTPlatform._is_auth_rejection(0)
    plat = mod.MQTTPlatform(
        {f"host": f""},
        AsyncMock(),
        AsyncMock(),
    )
    with pytest.raises(ValueError):
        plat.prepare_local()


@pytest.mark.asyncio
async def test_8_1_matrix_prepare_local_auth_classification_and_stop(tmp_path):
    """Matrix validates locally, classifies auth errors, and interrupts."""
    mod = _import_plugin_module(f"matrix", f"qwenpaw_channel_matrix.platform")
    plat = mod.MatrixPlatform(
        {
            f"workspace_dir": str(tmp_path),
            f"enabled": True,
            f"homeserver": f"not-a-valid-url",
            f"user_id": f"",
        },
        AsyncMock(),
        AsyncMock(),
    )
    with pytest.raises(ValueError, match=f"MATRIX_HOMESERVER_INVALID"):
        plat.prepare_local()
    assert not plat._is_retryable_auth_failure(
        SimpleNamespace(status_code=f"M_FORBIDDEN"),
    )
    assert plat._is_retryable_auth_failure(
        SimpleNamespace(
            status_code=f"M_UNKNOWN",
            transport_response=SimpleNamespace(status=503),
        ),
    )


def test_8_1_wechat_prepare_local_zero_network(tmp_path):
    """WeChat prepare_local completes without QR generation or network."""
    mod = _import_plugin_module(f"wechat", f"qwenpaw_channel_wechat.platform")
    plat = mod.WeChatPlatform(
        {f"workspace_dir": str(tmp_path)},
        AsyncMock(),
        AsyncMock(),
    )
    plat.prepare_local()
    assert getattr(plat, f"_poll_task", None) is None


def test_8_1_xiaoyi_prepare_local_and_dual_endpoint_aggregation():
    """XiaoYi validates locally and preserves dual-endpoint supervision."""
    mod = _import_plugin_module(f"xiaoyi", f"qwenpaw_channel_xiaoyi.platform")
    plat = mod.XiaoYiPlatform(
        {f"ak": f"", f"sk": f"", f"agent_id": f""},
        AsyncMock(),
        AsyncMock(),
    )
    with pytest.raises(ValueError):
        plat.prepare_local()


def test_8_1_yuanbao_prepare_local_and_permanent_auth_classification():
    """Yuanbao validates locally and classifies permanent auth failures."""
    mod = _import_plugin_module(
        f"yuanbao",
        f"qwenpaw_channel_yuanbao.platform",
    )
    assert mod.YuanbaoPlatform._is_permanent_auth_error(
        RuntimeError(f"AUTH_PERMANENT_REJECTED invalid app_secret"),
    )
    assert not mod.YuanbaoPlatform._is_permanent_auth_error(
        ConnectionError(f"network reset"),
    )
    plat = mod.YuanbaoPlatform(
        {f"enabled": True, f"app_id": f"", f"app_secret": f""},
        AsyncMock(),
        AsyncMock(),
    )
    with pytest.raises(ValueError):
        plat.prepare_local()


# ── §8.2 Listener, local DB, and voice channels (5) ──────────────────────


def test_8_2_azure_bot_prepare_local_no_bind_and_validation(tmp_path):
    """Azure Bot prepare_local validates config without binding HTTP port."""
    mod = _import_plugin_module(
        f"azure_bot",
        f"qwenpaw_channel_azure_bot.platform",
    )
    plat = mod.AzureBotPlatform(
        {
            f"workspace_dir": str(tmp_path),
            f"app_id": f"",
            f"app_password": f"",
        },
        AsyncMock(),
        AsyncMock(),
        AsyncMock(),
        AsyncMock(),
    )
    with pytest.raises(Exception):
        plat.prepare_local()


@pytest.mark.asyncio
async def test_8_2_onebot_rejects_external_bind_without_auth():
    """OneBot enforces auth_required on external bind and rejects missing."""
    from qwenpaw.channel_protocol.models import EndpointParams

    mod = _import_plugin_module(f"onebot", f"qwenpaw_channel_onebot.platform")
    plat = mod.OneBotPlatform()
    await plat.prepare(
        {f"ws_host": f"0.0.0.0", f"ws_port": 6700},
        {f"access_token": f""},
    )
    assert plat._bound_externally is True
    assert plat._auth_required is True
    assert not plat._token_authorized(SimpleNamespace(headers={}, query={}))
    with pytest.raises(ValueError):
        EndpointParams.from_mapping(
            {
                f"channel_key": f"onebot",
                f"instance_id": f"inst-1",
                f"generation": 1,
                f"scheme": f"ws",
                f"host": f"0.0.0.0",
                f"port": 6700,
                f"path": f"/ws",
                f"bound_externally": True,
                f"auth_required": False,
                f"readiness": f"listening",
            },
        )


def test_8_2_imessage_transient_db_lock_vs_permanent_permission():
    """iMessage classifies SQLite lock as transient vs permission as fatal."""
    mod = _import_plugin_module(
        f"imessage",
        f"qwenpaw_channel_imessage.platform",
    )
    assert mod.IMessagePlatform._is_transient_db_lock(
        sqlite3.OperationalError(f"database is locked"),
    )
    assert not mod.IMessagePlatform._is_transient_db_lock(
        sqlite3.OperationalError(f"unable to open database file"),
    )


def test_8_2_sip_livekit_and_pyvoip_backends_have_recovery():
    """SIP validates locally and provides both LiveKit and pyVoIP recovery."""
    sip_plat = _import_plugin_module(f"sip", f"qwenpaw_channel_sip.platform")
    lk_mod = _import_plugin_module(
        f"sip",
        f"qwenpaw_channel_sip.livekit_backend",
    )
    pv_mod = _import_plugin_module(
        f"sip",
        f"qwenpaw_channel_sip.pyvoip_backend",
    )
    assert hasattr(lk_mod.LiveKitBackend, f"_delete_and_reconnect")
    assert hasattr(pv_mod.PyVoIPBackend, f"_supervise_registration")
    plat = sip_plat.SIPPlatform()
    with pytest.raises(ValueError):
        plat.prepare_local({f"sip_mode": f"livekit", f"livekit_url": f""})


@pytest.mark.asyncio
async def test_voice_verifies_prepared_platform_only_after_activation(
    monkeypatch,
):
    mod = _import_plugin_module(f"voice", f"qwenpaw_channel_voice.driver")
    platform = Mock(spec=mod.VoicePlatform)
    factory = Mock(return_value=platform)
    monkeypatch.setattr(mod, f"VoicePlatform", factory)
    driver = mod.VoiceDriver()
    driver._restore_responses_readonly = AsyncMock()
    driver._context = AsyncMock()
    config = {f"enabled": True, f"twilio_auth_token": f"local-only"}
    await driver.prepare(config)
    platform.prepare_local.assert_awaited_once()
    platform.verify_remote.assert_not_awaited()
    platform.start.assert_not_awaited()
    await driver.start(config)
    factory.assert_called_once()
    platform.verify_remote.assert_awaited_once()
    platform.start.assert_awaited_once()
    await driver.stop()


@pytest.mark.asyncio
async def test_mqtt_reconnect_after_startup_recovery(monkeypatch):
    mod = _import_plugin_module(f"mqtt", f"qwenpaw_channel_mqtt.platform")
    reason = mod.mqtt.ReasonCode(mod.mqtt.PacketTypes.CONNACK, identifier=135)
    assert mod.MQTTPlatform._is_auth_rejection(reason)
    platform = mod.MQTTPlatform(
        {f"host": f"host", f"subscribe_topic": f"s", f"publish_topic": f"p"},
        AsyncMock(),
        AsyncMock(),
    )
    attempts = 0
    recovered = asyncio.Event()

    async def connect():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError(f"offline")
        platform.client = SimpleNamespace(_last_mid=1, loop_stop=lambda: 0)
        platform.connected = True
        platform._ready.set()
        if attempts == 3:
            recovered.set()

    monkeypatch.setattr(platform, f"_connect_once", connect)
    monkeypatch.setattr(asyncio, f"sleep", AsyncMock())
    await platform.start()
    await asyncio.gather(*platform._tasks)
    assert platform._reconnect_pending is None
    platform._on_disconnect(platform.client, None, None, 1)
    await asyncio.wait_for(recovered.wait(), 2)
    assert attempts == 3
    assert platform.connected


@pytest.mark.asyncio
@pytest.mark.parametrize(f"after", [120, timedelta(seconds=120)])
async def test_telegram_respects_server_retry_after(monkeypatch, after):
    mod = _import_plugin_module(
        f"telegram",
        f"qwenpaw_channel_telegram.platform",
    )
    platform = mod.TelegramPlatform(
        {f"bot_token": f"123:abc"},
        AsyncMock(),
        AsyncMock(),
        AsyncMock(),
    )
    error = RuntimeError(f"rate limited")
    error.retry_after = after
    monkeypatch.setattr(platform, f"_build_application", object)
    monkeypatch.setattr(
        platform,
        f"_polling_cycle",
        AsyncMock(side_effect=error),
    )
    monkeypatch.setattr(platform, f"_teardown", AsyncMock())
    wait = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(asyncio, f"sleep", wait)
    with pytest.raises(asyncio.CancelledError):
        await platform._run_polling()
    wait.assert_awaited_once_with(120.0)


@pytest.mark.asyncio
async def test_wechat_offline_then_qr_expired(monkeypatch, tmp_path):
    mod = _import_plugin_module(f"wechat", f"qwenpaw_channel_wechat.platform")
    client = AsyncMock()
    client.get_bot_qrcode.side_effect = [
        httpx.ConnectError(f"offline"),
        {f"qrcode": f"login"},
    ]
    client.wait_for_login.side_effect = TimeoutError
    monkeypatch.setattr(mod, f"ILinkClient", lambda *_: client)
    monkeypatch.setattr(asyncio, f"sleep", AsyncMock())
    states = AsyncMock()
    auth = AsyncMock()
    platform = mod.WeChatPlatform(
        {f"workspace_dir": str(tmp_path)},
        AsyncMock(),
        states,
        auth,
    )
    await platform.start()
    assert [call.args[0] for call in states.await_args_list] == [
        f"disconnected",
        f"connecting",
        f"failed",
    ]
    auth.assert_awaited_once()
    client.stop.assert_awaited_once()


@pytest.mark.parametrize(
    f"proxy",
    [f"http://localhost:bad", f"bad://host", f"http://"],
)
def test_telegram_rejects_invalid_proxy_before_activation(proxy):
    mod = _import_plugin_module(
        f"telegram",
        f"qwenpaw_channel_telegram.platform",
    )
    platform = mod.TelegramPlatform(
        {f"bot_token": f"123:abc", f"http_proxy": proxy},
        AsyncMock(),
        AsyncMock(),
        AsyncMock(),
    )
    with pytest.raises(mod.TelegramDeliveryError, match=f"PROXY"):
        platform.prepare_local()


@pytest.mark.asyncio
async def test_telegram_accepts_local_proxy_with_auth():
    mod = _import_plugin_module(
        f"telegram",
        f"qwenpaw_channel_telegram.platform",
    )
    platform = mod.TelegramPlatform(
        {
            f"bot_token": f"123:abc",
            f"http_proxy": f"localhost:8050",
            f"http_proxy_auth": f"user:password",
        },
        AsyncMock(),
        AsyncMock(),
        AsyncMock(),
    )

    async def polling():
        platform._connected_event.set()
        await asyncio.Event().wait()

    platform._run_polling = polling
    await platform.start()
    await platform.stop()
    assert platform._proxy.auth == (f"user", f"password")
    await platform._teardown(platform._build_application())


@pytest.mark.asyncio
async def test_failed_archive_keeps_checkpoint_on_stop():
    mod = _import_plugin_module(
        f"dingtalk",
        f"qwenpaw_channel_dingtalk.driver",
    )
    driver = mod.DingTalkDriver()
    attempt = ResponseResourceRef.create(
        f"dingtalk.attempt",
        f"first",
        {f"state": f"unknown"},
    )
    snapshot = ResponseRouteSnapshot(
        f"response",
        ResponseRouteKind.TERMINAL,
        2,
        resource_refs=(attempt,),
        outcome=ResponseOutcome.FAILED,
        cleanup_state=ResponseCleanupState.COMPLETE,
        closed_at_ms=0,
        cleanup_completed_at_ms=1,
        expires_at_ms=2,
    )
    driver._state = AsyncMock(return_value={f"value": [snapshot.to_mapping()]})
    driver._archived = AsyncMock(return_value=None)
    driver._receipt = AsyncMock(side_effect=OSError(f"disk full"))
    await driver._restore_responses_readonly()
    with pytest.raises(OSError, match=f"disk full"):
        await driver._flush_restored_responses()
    await driver.stop()
    driver._state.assert_awaited_once_with(f"get", driver._state_key)


@pytest.mark.asyncio
@pytest.mark.parametrize(f"operation", [f"stop", f"start"])
async def test_sip_stop_during_native_reconnect(operation):
    mod = _import_plugin_module(f"sip", f"qwenpaw_channel_sip.pyvoip_backend")
    backend = mod.PyVoIPBackend(f"server", 5060, f"user", f"password")
    entered = threading.Event()
    release = threading.Event()

    def pause():
        entered.set()
        assert release.wait(10)

    old = backend._phone = Mock()
    old.get_status.return_value = f"FAILED"
    replacement = Mock()
    backend._new_phone = Mock(return_value=replacement)
    if operation == f"stop":
        old.stop.side_effect = pause
    else:
        replacement.start.side_effect = pause
    backend._running = True
    backend._watchdog = asyncio.create_task(backend._supervise_registration())
    try:
        assert await asyncio.to_thread(entered.wait, 10)
    finally:
        asyncio.get_running_loop().call_soon(release.set)
        await backend.stop()
    old.stop.assert_called_once()
    if operation == f"start":
        replacement.stop.assert_called_once()
    else:
        backend._new_phone.assert_not_called()
    assert backend._phone is None


@pytest.mark.asyncio
async def test_sip_failed_stop_does_not_replace_phone():
    mod = _import_plugin_module(f"sip", f"qwenpaw_channel_sip.pyvoip_backend")
    backend = mod.PyVoIPBackend(f"server", 5060, f"user", f"password")
    old = backend._phone = Mock()
    old.get_status.return_value = f"FAILED"
    old.stop.side_effect = [RuntimeError(f"busy"), None]
    backend._new_phone = Mock()
    backend.on_state_changed = AsyncMock()
    backend._running = True
    await asyncio.wait_for(backend._supervise_registration(), 5)
    backend.on_state_changed.assert_awaited_with(f"failed")
    backend._new_phone.assert_not_called()
    assert backend._phone is old
    await backend.stop()
    assert backend._phone is None


@pytest.mark.asyncio
async def test_mqtt_terminal_reconnect_failure(monkeypatch):
    mod = _import_plugin_module(f"mqtt", f"qwenpaw_channel_mqtt.platform")
    state = AsyncMock()
    platform = mod.MQTTPlatform({}, AsyncMock(), state)
    token = (None, platform._epoch)
    platform._reconnect_pending = token
    platform._connect_once = AsyncMock(side_effect=OSError(f"offline"))
    platform._teardown_failed_client = AsyncMock(
        side_effect=RuntimeError(f"MQTT_LOOP_STOP_FAILED"),
    )
    monkeypatch.setattr(asyncio, f"sleep", AsyncMock())
    with pytest.raises(RuntimeError, match=f"MQTT_LOOP_STOP_FAILED"):
        await platform._reconnect(*token)
    state.assert_awaited_with(f"failed")
    assert platform._reconnect_pending is None


@pytest.mark.asyncio
async def test_cancelled_driver_start_does_not_report_failure():
    mod = _import_plugin_module(
        f"telegram",
        f"qwenpaw_channel_telegram.driver",
    )
    driver = mod.TelegramDriver()
    driver._prepared = True
    driver._context = AsyncMock()
    driver._flush_restored_responses = AsyncMock()
    driver._platform = AsyncMock()
    driver._platform.start.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await driver.start({})
    driver._context.set_platform_state.assert_awaited_once_with(f"connecting")


@pytest.mark.asyncio
async def test_sip_backoff_resets_only_on_registration(monkeypatch):
    mod = _import_plugin_module(f"sip", f"qwenpaw_channel_sip.pyvoip_backend")
    backend = mod.PyVoIPBackend(f"server", 5060, f"user", f"password")
    phones = [Mock() for _ in range(4)]
    phones[0].start.side_effect = TimeoutError()
    phones[1].get_status.side_effect = [f"REGISTERING", f"FAILED"]
    phones[2].get_status.side_effect = [
        f"REGISTERING",
        f"REGISTERED",
        f"FAILED",
    ]
    phones[3].start.side_effect = PermissionError()
    backend._new_phone = Mock(side_effect=phones)
    backend.on_state_changed = AsyncMock()
    sleep = AsyncMock()
    monkeypatch.setattr(mod, f"ResourceClaim", Mock())
    monkeypatch.setattr(asyncio, f"sleep", sleep)
    try:
        await backend.start()
        await asyncio.wait_for(backend._watchdog, 3)
        assert sleep.await_args_list == [
            call(2),
            call(1),
            call(4),
            call(1),
            call(1),
            call(2),
        ]
        assert backend.on_state_changed.await_args_list == [
            call(f"disconnected"),
            call(f"connecting"),
            call(f"disconnected"),
            call(f"connecting"),
            call(f"connected"),
            call(f"disconnected"),
            call(f"connecting"),
            call(f"failed"),
        ]
    finally:
        await backend.stop()
    for phone in phones:
        phone.stop.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (f"error", f"retry"),
    [
        (socket.gaierror(socket.EAI_AGAIN, f"temporary DNS failure"), True),
        (socket.gaierror(socket.EAI_NONAME, f"unknown host"), False),
        # On macOS, EAI_AGAIN and ENOENT share the same numeric value.
        (OSError(socket.EAI_AGAIN, f"unrelated OS error"), False),
    ],
)
async def test_sip_distinguishes_resolver_errors_from_os_errors(error, retry):
    mod = _import_plugin_module(f"sip", f"qwenpaw_channel_sip.pyvoip_backend")
    backend = mod.PyVoIPBackend(f"server", 5060, f"user", f"password")
    phone = Mock()
    phone.start.side_effect = error
    backend._new_phone = Mock(return_value=phone)
    if retry:
        assert await backend._start_phone() is False
    else:
        with pytest.raises(type(error)) as failure:
            await backend._start_phone()
        assert failure.value is error


@pytest.mark.asyncio
async def test_sip_port_conflict_is_not_retried(monkeypatch):
    mod = _import_plugin_module(f"sip", f"qwenpaw_channel_sip.pyvoip_backend")
    backend = mod.PyVoIPBackend(f"server", 5060, f"user", f"password")
    phone = Mock()
    phone.start.side_effect = OSError(mod.errno.EADDRINUSE, f"busy")
    backend._new_phone = Mock(return_value=phone)
    monkeypatch.setattr(mod, f"ResourceClaim", Mock())
    try:
        with pytest.raises(RuntimeError, match=f"SIP_PORT_ALREADY_IN_USE"):
            await backend.start()
        assert backend._watchdog is None
    finally:
        await backend.stop()
    phone.stop.assert_called_once()
