# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Unit tests for PR 2 replayable outbound targets and metadata contracts."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.app.channels.base import BaseChannel
from qwenpaw.app.channels.isolated_proxy import (
    ChannelDeliveryError,
    IsolatedChannelProxy,
)
from qwenpaw.app.channels.process_supervisor import (
    ChannelCallUnknown,
    LaunchSpec,
)
from qwenpaw.channel_protocol.models import (
    DeliveryState,
    OutboundResult,
    RUN_EVENTS_CAPABILITY,
)
from qwenpaw.channel_protocol.response_policy import (
    ResponsePolicy,
    SendFormatPolicy,
)
from qwenpaw.channel_protocol.shared import SharedChannelDescriptor
from qwenpaw.channel_protocol.targets import (
    decode_reply_target,
    encode_reply_target,
)
from qwenpaw.schemas import (
    AgentRequest,
    AgentResponse,
    Message,
    MessageType,
    Role,
    RunStatus,
    TextContent,
)


def _completed_message(text: str, msg_id: str = f"m1") -> Message:
    msg = Message(
        id=msg_id,
        type=MessageType.MESSAGE,
        role=Role.ASSISTANT,
        content=[TextContent(text=text)],
        status=RunStatus.Completed,
    )
    msg.object = f"message"
    return msg


def _completed_response(session_id: str = f"tg:chat:42") -> AgentResponse:
    resp = AgentResponse(
        id=f"resp_1",
        status=RunStatus.Completed,
        session_id=session_id,
        output=[],
    )
    resp.object = f"response"
    return resp


def _outbound(
    delivery_id: str,
    state: DeliveryState = DeliveryState.ACKNOWLEDGED,
    reason: str | None = None,
) -> dict:
    return OutboundResult(delivery_id, state, reason).to_mapping()


def _build_proxy(
    tmp_path,
    process=None,
    *,
    channel_key: str = f"telegram",
    capabilities: tuple[str, ...] = (f"channel.generic.v1",),
) -> IsolatedChannelProxy:
    tmp_path.mkdir(parents=True, exist_ok=True)
    descriptor = SharedChannelDescriptor(
        schema_version=3,
        channel_key=channel_key,
        label={f"en": f"Telegram"},
        process_mode=f"runner_process",
        dependency_mode=f"shared",
        entrypoint={
            f"scope": f"runner",
            f"module": f"demo",
            f"qualname": f"Driver",
        },
        requires=(),
        config_schema={},
        config_fields=(),
        capabilities=capabilities,
    )
    spec = LaunchSpec(
        python_executable=f"python",
        support_root=tmp_path,
        code_root=tmp_path,
        descriptor_path=tmp_path / f"channel.json",
        source_revision=f"rev1",
        descriptor=descriptor,
        requirements=(),
        channel_key=channel_key,
        instance_id=f"inst-1",
        generation=1,
        qwenpaw_version=f"1.0.0",
        config={},
    )
    proxy = IsolatedChannelProxy(
        process,
        launch_spec=spec,
        descriptor=descriptor,
        workspace_dir=tmp_path,
    )
    proxy.enabled = True
    return proxy


def _wire_proxy(
    proxy: IsolatedChannelProxy,
    monkeypatch,
    fake_call,
) -> AsyncMock:
    usage = AsyncMock(return_value=[])
    monkeypatch.setattr(proxy.channel_process, f"call", fake_call)
    monkeypatch.setattr(
        proxy.channel_process,
        f"health_snapshot",
        lambda: {
            f"state": f"ready",
            f"platform_state": f"connected",
            f"generation": 1,
        },
    )
    monkeypatch.setattr(proxy, f"_commit_turn_usage", usage)
    return usage


class _MinimalBaseChannel(BaseChannel):
    """Minimal BaseChannel subclass for testing default prepare_replay."""

    channel = f"minimal"

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def send(self, to_handle, text, meta=None) -> None:
        return None


def test_get_to_handle_from_request_returns_stable_target(tmp_path) -> None:
    """Normal, anonymous, and integer identities encode to stable targets."""
    proxy = _build_proxy(tmp_path)

    normal_req = AgentRequest(
        input=[],
        session_id=f"tg:chat:42",
        user_id=f"u1",
        channel=f"telegram",
    )
    normal_req.channel_meta = {f"response_handle": f"telegram:reply:r1"}
    normal_handle = proxy.get_to_handle_from_request(normal_req)
    assert normal_handle == encode_reply_target(
        user_id=f"u1",
        session_id=f"tg:chat:42",
    )
    assert decode_reply_target(normal_handle) == {
        f"user_id": f"u1",
        f"session_id": f"tg:chat:42",
    }

    anon_req = AgentRequest(
        input=[],
        session_id=f"voice:c1",
        user_id=f"",
        channel=f"voice",
    )
    anon_req.channel_meta = {
        f"actor_unknown": True,
        f"response_handle": f"voice:reply:r2",
    }
    anon_handle = proxy.get_to_handle_from_request(anon_req)
    assert decode_reply_target(anon_handle) == {
        f"user_id": f"",
        f"session_id": f"voice:c1",
    }

    int_req = SimpleNamespace(
        user_id=12345,
        session_id=67890,
        channel_meta={f"response_handle": f"telegram:reply:r3"},
    )
    int_handle = proxy.get_to_handle_from_request(int_req)
    assert decode_reply_target(int_handle) == {
        f"user_id": f"12345",
        f"session_id": f"67890",
    }

    zero_req = SimpleNamespace(
        user_id=0,
        session_id=None,
        channel_meta={f"response_handle": f"telegram:reply:r4"},
    )
    zero_handle = proxy.get_to_handle_from_request(zero_req)
    assert decode_reply_target(zero_handle) == {
        f"user_id": f"0",
        f"session_id": f"",
    }


def test_get_to_handle_from_request_falls_back_when_identity_empty(
    tmp_path,
) -> None:
    """Empty, None, or bool identities fall back to meta response_handle."""
    proxy = _build_proxy(tmp_path)

    empty_req = SimpleNamespace(
        user_id=f"",
        session_id=f"",
        channel_meta={f"response_handle": f"telegram:reply:fallback"},
    )
    assert (
        proxy.get_to_handle_from_request(empty_req)
        == f"telegram:reply:fallback"
    )

    bool_req = SimpleNamespace(
        user_id=True,
        session_id=False,
        channel_meta={f"response_handle": f"telegram:reply:bool-fallback"},
    )
    assert (
        proxy.get_to_handle_from_request(bool_req)
        == f"telegram:reply:bool-fallback"
    )

    bare_req = SimpleNamespace(user_id=None, session_id=None, channel_meta={})
    assert proxy.get_to_handle_from_request(bare_req) == f""


@pytest.mark.asyncio
@pytest.mark.parametrize(f"entry", [f"consume_request", f"stream_tracker"])
async def test_live_reply_reuses_inbound_response_handle(
    tmp_path,
    monkeypatch,
    entry,
) -> None:
    """Live replies keep reusing the inbound handle without response.open."""

    async def process(_request):
        yield _completed_message(f"live reply", f"m1")
        yield _completed_response(f"tg:chat:42")

    proxy = _build_proxy(tmp_path, process)
    rpc_calls: list[tuple[str, dict]] = []

    async def fake_call(method, params, **_kwargs):
        rpc_calls.append((method, dict(params)))
        if method == f"channel.response.describe":
            return {
                f"streaming": False,
                f"prepare": False,
                f"completion_reaction": False,
            }
        if method == f"channel.send":
            return _outbound(params[f"delivery_id"])
        if method == f"channel.response.finish":
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

    _wire_proxy(proxy, monkeypatch, fake_call)
    inbound_handle = f"telegram:reply:live-1"
    payload = {
        f"sender_id": f"u1",
        f"session_id": f"tg:chat:42",
        f"content_parts": [TextContent(text=f"hi")],
        f"meta": {
            f"response_handle": inbound_handle,
            f"user_id": f"u1",
            f"session_id": f"tg:chat:42",
            f"chat_id": f"42",
        },
    }

    if entry == f"consume_request":
        req = AgentRequest(
            input=[],
            session_id=f"tg:chat:42",
            user_id=f"u1",
            channel=f"telegram",
        )
        req.channel_meta = dict(payload[f"meta"])
        assert proxy.get_to_handle_from_request(req) == encode_reply_target(
            user_id=f"u1",
            session_id=f"tg:chat:42",
        )
        await proxy._consume_request(req, payload)
    else:
        events = [item async for item in proxy._stream_with_tracker(payload)]
        assert events

    methods = [method for method, _ in rpc_calls]
    assert f"channel.response.open" not in methods
    send_calls = [
        params for method, params in rpc_calls if method == f"channel.send"
    ]
    finish_calls = [
        params
        for method, params in rpc_calls
        if method == f"channel.response.finish"
    ]
    assert len(send_calls) == 1
    assert send_calls[0][f"to_handle"] == inbound_handle
    assert len(finish_calls) == 1
    assert finish_calls[0][f"response_handle"] == inbound_handle


@pytest.mark.asyncio
async def test_prepare_replay_strips_runtime_state_and_replays(
    tmp_path,
    monkeypatch,
) -> None:
    """Reply failure output can be cleaned with prepare_replay and replayed."""
    captured: dict[str, object] = {}

    async def process(_request):
        yield _completed_message(f"answer", f"m1")
        yield _completed_response(f"tg:chat:42")

    proxy = _build_proxy(
        tmp_path,
        process,
        capabilities=(f"channel.generic.v1", RUN_EVENTS_CAPABILITY),
    )
    rpc_calls: list[tuple[str, dict]] = []
    open_counter = {f"n": 0}
    fail_first_send = {f"active": True}

    async def fake_call(method, params, **_kwargs):
        rpc_calls.append((method, dict(params)))
        if method == f"channel.response.open":
            open_counter[f"n"] += 1
            return {f"response_handle": f"telegram:open:{open_counter[f'n']}"}
        if method == f"channel.response.describe":
            return {
                f"streaming": False,
                f"prepare": False,
                f"completion_reaction": False,
            }
        if method == f"channel.run.event":
            return {f"status": f"complete"}
        if method == f"channel.send":
            if fail_first_send[f"active"]:
                fail_first_send[f"active"] = False
                return _outbound(
                    params[f"delivery_id"],
                    DeliveryState.FAILED,
                    f"TEMPORARY_NETWORK_ERROR",
                )
            return _outbound(params[f"delivery_id"])
        if method == f"channel.response.finish":
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

    diagnostics: list[str] = []
    _wire_proxy(proxy, monkeypatch, fake_call)
    monkeypatch.setattr(proxy, f"_record_diagnostic", diagnostics.append)

    orig_run_loop = proxy._run_process_loop

    async def spy_run_loop(request, to_handle, send_meta):
        captured[f"to_handle"] = to_handle
        captured[f"send_meta"] = send_meta
        await orig_run_loop(request, to_handle, send_meta)

    monkeypatch.setattr(proxy, f"_run_process_loop", spy_run_loop)

    platform_meta = {
        f"chat_id": f"42",
        f"message_thread_id": 7,
        f"session_webhook": f"https://example.invalid/hook",
        f"feishu_receive_id": f"oc_123",
        f"wechat_context_token": f"ctx_456",
        f"task_id": f"task_789",
        f"bot_prefix": f"[bot]",
        f"user_id": f"u1",
        f"session_id": f"tg:chat:42",
    }
    inbound_handle = f"telegram:reply:r-fail"
    payload = {
        f"sender_id": f"u1",
        f"session_id": f"tg:chat:42",
        f"content_parts": [TextContent(text=f"hi")],
        f"meta": {f"response_handle": inbound_handle, **platform_meta},
    }
    req = AgentRequest(
        input=[],
        session_id=f"tg:chat:42",
        user_id=f"u1",
        channel=f"telegram",
    )
    req.channel_meta = dict(payload[f"meta"])
    await proxy._consume_request(req, payload)
    assert diagnostics == [f"EVENT_DELIVERY_FAILED"]
    assert any(method == f"channel.run.event" for method, _ in rpc_calls)

    raw_to_handle = captured[f"to_handle"]
    raw_meta = captured[f"send_meta"]
    assert isinstance(raw_to_handle, str)
    assert isinstance(raw_meta, dict)
    # Simulate stale pending delivery alongside real runtime keys.
    raw_meta[f"_pending_delivery"] = {
        f"delivery_id": f"d-stale",
        f"fingerprint": f"fp-stale",
    }
    assert raw_meta[f"response_handle"] == inbound_handle
    assert isinstance(raw_meta[f"_response_policy"][1], ResponsePolicy)
    assert raw_meta[f"_reply_failed"] is True
    assert f"_sdk_cycle" in raw_meta

    replay_to_handle, replay_meta = proxy.prepare_replay(
        raw_to_handle,
        raw_meta,
    )
    # Caller metadata must not be mutated.
    assert raw_meta[f"response_handle"] == inbound_handle
    assert f"_response_policy" in raw_meta

    assert decode_reply_target(replay_to_handle) == {
        f"user_id": f"u1",
        f"session_id": f"tg:chat:42",
    }
    assert f"response_handle" not in replay_meta
    assert not any(key.startswith(f"_") for key in replay_meta)
    for key, expected in platform_meta.items():
        assert replay_meta[key] == expected
    assert json.loads(json.dumps(replay_meta)) == replay_meta

    rpc_calls.clear()
    await proxy.send(replay_to_handle, f"replayed text", dict(replay_meta))
    await proxy.send_content_parts(
        replay_to_handle,
        [TextContent(text=f"replayed parts")],
        dict(replay_meta),
    )

    open_calls = [
        params
        for method, params in rpc_calls
        if method == f"channel.response.open"
    ]
    send_calls = [
        params for method, params in rpc_calls if method == f"channel.send"
    ]
    finish_calls = [
        params
        for method, params in rpc_calls
        if method == f"channel.response.finish"
    ]
    assert [call[f"to_handle"] for call in open_calls] == [
        replay_to_handle,
        replay_to_handle,
    ]
    assert [call[f"to_handle"] for call in send_calls] == [
        f"telegram:open:1",
        f"telegram:open:2",
    ]
    assert [call[f"response_handle"] for call in finish_calls] == [
        f"telegram:open:1",
        f"telegram:open:2",
    ]


def test_prepare_replay_rebuilds_legacy_ephemeral_and_malformed_handles(
    tmp_path,
) -> None:
    """Legacy ephemeral or malformed handles rebuild when meta has identity."""
    proxy = _build_proxy(tmp_path)

    legacy_meta = {
        f"response_handle": f"telegram:reply:old-uuid",
        f"user_id": f"u9",
        f"session_id": f"tg:99",
        f"chat_id": f"99",
        f"_reply_failed": True,
    }
    rebuilt_handle, clean_meta = proxy.prepare_replay(
        f"telegram:reply:old-uuid",
        legacy_meta,
    )
    assert decode_reply_target(rebuilt_handle) == {
        f"user_id": f"u9",
        f"session_id": f"tg:99",
    }
    assert clean_meta == {
        f"user_id": f"u9",
        f"session_id": f"tg:99",
        f"chat_id": f"99",
    }

    anon_rebuilt, _ = proxy.prepare_replay(
        f"voice:reply:old-uuid",
        {
            f"response_handle": f"voice:reply:old-uuid",
            f"user_id": f"",
            f"session_id": f"voice:c9",
        },
    )
    assert decode_reply_target(anon_rebuilt) == {
        f"user_id": f"",
        f"session_id": f"voice:c9",
    }

    malformed_rebuilt, _ = proxy.prepare_replay(
        f"qwenpaw-target:v1:not-json",
        {f"user_id": 42, f"session_id": f"tg:42"},
    )
    assert decode_reply_target(malformed_rebuilt) == {
        f"user_id": f"42",
        f"session_id": f"tg:42",
    }


def test_prepare_replay_rejects_unrecoverable_ephemeral_handle(
    tmp_path,
) -> None:
    """Ephemeral or malformed targets without identity raise ValueError."""
    proxy = _build_proxy(tmp_path)

    with pytest.raises(ValueError, match=f"OUTBOUND_TARGET_UNKNOWN"):
        proxy.prepare_replay(
            f"telegram:reply:old-uuid",
            {
                f"response_handle": f"telegram:reply:old-uuid",
                f"chat_id": f"99",
            },
        )

    with pytest.raises(ValueError, match=f"OUTBOUND_TARGET_UNKNOWN"):
        proxy.prepare_replay(
            f"telegram:reply:old-uuid",
            {
                f"response_handle": f"telegram:reply:old-uuid",
                f"user_id": True,
                f"session_id": False,
            },
        )

    with pytest.raises(ValueError, match=f"OUTBOUND_TARGET_UNKNOWN"):
        proxy.prepare_replay(
            f"qwenpaw-target:v1:not-json",
            {f"chat_id": f"99"},
        )

    with pytest.raises(ValueError, match=f"OUTBOUND_TARGET_UNKNOWN"):
        proxy.prepare_replay(
            f"qwenpaw-target:v2:{{}}",
            None,
        )


def test_prepare_replay_preserves_native_direct_to_handle(tmp_path) -> None:
    """Native direct-send handles stay intact even with meta identities."""
    proxy = _build_proxy(tmp_path)

    handle, clean_meta = proxy.prepare_replay(
        f"12345",
        {
            f"chat_id": f"12345",
            f"_reply_failed": True,
            f"_response_policy": (f"telegram:open:1", ResponsePolicy()),
        },
    )
    assert handle == f"12345"
    assert clean_meta == {f"chat_id": f"12345"}

    handle2, clean_meta2 = proxy.prepare_replay(
        f"12345",
        {
            f"response_handle": f"telegram:open:1",
            f"chat_id": f"12345",
        },
    )
    assert handle2 == f"12345"
    assert clean_meta2 == {f"chat_id": f"12345"}

    handle3, clean_meta3 = proxy.prepare_replay(f"12345", None)
    assert handle3 == f"12345"
    assert clean_meta3 == {}

    tg_handle, tg_meta = proxy.prepare_replay(
        f"telegram:-100123:77",
        {
            f"user_id": f"42",
            f"session_id": f"my-cron",
            f"response_handle": f"telegram:reply:open-1",
            f"_response_policy": (f"telegram:reply:open-1", ResponsePolicy()),
        },
    )
    assert tg_handle == f"telegram:-100123:77"
    assert tg_meta == {f"user_id": f"42", f"session_id": f"my-cron"}

    discord_proxy = _build_proxy(tmp_path, channel_key=f"discord")
    dc_handle, dc_meta = discord_proxy.prepare_replay(
        f"discord:ch:999",
        {
            f"user_id": f"111",
            f"response_handle": f"discord:reply:open-2",
            f"_reply_failed": True,
        },
    )
    assert dc_handle == f"discord:ch:999"
    assert dc_meta == {f"user_id": f"111"}

    feishu_proxy = _build_proxy(tmp_path, channel_key=f"feishu")
    fs_handle, fs_meta = feishu_proxy.prepare_replay(
        f"oc_group_123",
        {f"user_id": f"ou_456"},
    )
    assert fs_handle == f"oc_group_123"
    assert fs_meta == {f"user_id": f"ou_456"}


@pytest.mark.parametrize(
    f"ephemeral_handle",
    [f"telegram:reply:old-uuid", f"sdk:reply:old-uuid"],
)
def test_prepare_replay_ephemeral_prefix_without_meta_response_handle(
    tmp_path,
    ephemeral_handle,
) -> None:
    """Ephemeral prefix handles without response_handle rebuild or fail."""
    proxy = _build_proxy(tmp_path)

    rebuilt, clean_meta = proxy.prepare_replay(
        ephemeral_handle,
        {f"user_id": f"u9", f"session_id": f"tg:99", f"chat_id": f"99"},
    )
    assert decode_reply_target(rebuilt) == {
        f"user_id": f"u9",
        f"session_id": f"tg:99",
    }
    assert clean_meta == {
        f"user_id": f"u9",
        f"session_id": f"tg:99",
        f"chat_id": f"99",
    }

    with pytest.raises(ValueError, match=f"OUTBOUND_TARGET_UNKNOWN"):
        proxy.prepare_replay(ephemeral_handle, {f"chat_id": f"99"})

    with pytest.raises(ValueError, match=f"OUTBOUND_TARGET_UNKNOWN"):
        proxy.prepare_replay(
            ephemeral_handle,
            {f"user_id": f"   ", f"session_id": f"\t"},
        )


@pytest.mark.parametrize(f"blank_handle", [f"", f"   ", None])
def test_prepare_replay_empty_or_blank_to_handle(
    tmp_path,
    blank_handle,
) -> None:
    """Empty, whitespace, or None to_handle rebuilds or rejects cleanly."""
    proxy = _build_proxy(tmp_path)

    rebuilt, clean_meta = proxy.prepare_replay(
        blank_handle,
        {f"user_id": f"u1", f"session_id": f"tg:1", f"_reply_failed": True},
    )
    assert decode_reply_target(rebuilt) == {
        f"user_id": f"u1",
        f"session_id": f"tg:1",
    }
    assert clean_meta == {f"user_id": f"u1", f"session_id": f"tg:1"}

    with pytest.raises(ValueError, match=f"OUTBOUND_TARGET_UNKNOWN"):
        proxy.prepare_replay(blank_handle, {f"chat_id": f"1"})

    with pytest.raises(ValueError, match=f"OUTBOUND_TARGET_UNKNOWN"):
        proxy.prepare_replay(
            blank_handle,
            {f"user_id": f"  ", f"session_id": f"   "},
        )

    with pytest.raises(ValueError, match=f"OUTBOUND_TARGET_UNKNOWN"):
        proxy.prepare_replay(blank_handle, None)


@pytest.mark.parametrize(
    (f"meta", f"expected"),
    [({}, f"hello"), ({f"bot_prefix": f"Bot:"}, f"Bot:hello")],
)
def test_prepare_replay_preserves_explicit_prefix_only(
    tmp_path,
    meta,
    expected,
) -> None:
    """A configured prefix must not become an explicit prefix on replay."""
    proxy = _build_proxy(tmp_path)
    proxy.bot_prefix = f"Bot:"
    original = proxy._with_bot_prefix(meta)
    snapshot = dict(original)
    target = encode_reply_target(user_id=f"42", session_id=f"telegram:42")

    _, clean_meta = proxy.prepare_replay(target, original)
    fields = proxy._format_send_fields(
        {f"content_parts": [{f"type": f"text", f"text": f"hello"}]},
        clean_meta,
        SendFormatPolicy(configured_prefix=False),
        f"direct",
    )
    assert fields[f"content_parts"][0][f"text"] == expected
    assert original == snapshot


def test_prepare_replay_enforces_reply_unknown_fence(tmp_path) -> None:
    """Both BaseChannel and IsolatedChannelProxy reject _reply_unknown meta."""
    base_channel = _MinimalBaseChannel(None)
    proxy = _build_proxy(tmp_path)

    clean_to, clean_meta = base_channel.prepare_replay(
        f"direct-1",
        {
            f"chat_id": f"42",
            f"_reply_failed": True,
            f"_response_policy": (f"r1", ResponsePolicy()),
        },
    )
    assert clean_to == f"direct-1"
    assert clean_meta == {f"chat_id": f"42"}
    assert base_channel.prepare_replay(f"direct-1", None) == (f"direct-1", {})

    unknown_meta = {
        f"response_handle": f"telegram:reply:r1",
        f"_reply_unknown": True,
        f"_pending_delivery": {
            f"delivery_id": f"d1",
            f"fingerprint": f"fp1",
        },
        f"chat_id": f"42",
    }
    snapshot = dict(unknown_meta)

    with pytest.raises(ValueError, match=f"REPLY_RESULT_UNKNOWN"):
        base_channel.prepare_replay(f"direct-1", unknown_meta)
    with pytest.raises(ValueError, match=f"REPLY_RESULT_UNKNOWN"):
        proxy.prepare_replay(
            encode_reply_target(user_id=f"u1", session_id=f"tg:42"),
            unknown_meta,
        )
    assert unknown_meta == snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize(f"method_name", [f"send", f"send_content_parts"])
async def test_proactive_failure_cleans_handle_and_policy_cache(
    tmp_path,
    monkeypatch,
    method_name,
) -> None:
    """Determinate proactive failures clean response_handle and policy."""
    proxy = _build_proxy(tmp_path)
    rpc_calls: list[tuple[str, dict]] = []
    open_counter = {f"n": 0}
    send_attempts = {f"n": 0}

    async def fake_call(method, params, **_kwargs):
        rpc_calls.append((method, dict(params)))
        if method == f"channel.response.open":
            open_counter[f"n"] += 1
            return {f"response_handle": f"telegram:open:{open_counter[f'n']}"}
        if method == f"channel.response.describe":
            return {
                f"streaming": False,
                f"prepare": False,
                f"completion_reaction": False,
            }
        if method == f"channel.send":
            send_attempts[f"n"] += 1
            if send_attempts[f"n"] == 1:
                return _outbound(
                    params[f"delivery_id"],
                    DeliveryState.FAILED,
                    f"TEMPORARY_ERROR",
                )
            return _outbound(params[f"delivery_id"])
        if method == f"channel.response.finish":
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

    _wire_proxy(proxy, monkeypatch, fake_call)
    to_handle = encode_reply_target(user_id=f"u1", session_id=f"tg:chat:42")
    meta = {f"chat_id": f"42"}

    async def invoke():
        if method_name == f"send":
            await proxy.send(to_handle, f"proactive", meta)
        else:
            await proxy.send_content_parts(
                to_handle,
                [TextContent(text=f"proactive")],
                meta,
            )

    with pytest.raises(ChannelDeliveryError) as exc_info:
        await invoke()
    assert exc_info.value.reason_code == f"TEMPORARY_ERROR"
    assert exc_info.value.side_effect_possible is False

    assert f"response_handle" not in meta
    assert f"_response_policy" not in meta
    assert f"_pending_delivery" not in meta
    assert json.loads(json.dumps(meta)) == {f"chat_id": f"42"}

    # Direct replay with the cleaned meta opens a new route and succeeds.
    await invoke()
    open_calls = [
        params
        for method, params in rpc_calls
        if method == f"channel.response.open"
    ]
    send_calls = [
        params for method, params in rpc_calls if method == f"channel.send"
    ]
    assert len(open_calls) == 2
    assert [call[f"to_handle"] for call in send_calls] == [
        f"telegram:open:1",
        f"telegram:open:2",
    ]
    assert f"response_handle" not in meta
    assert f"_response_policy" not in meta


@pytest.mark.asyncio
@pytest.mark.parametrize(f"method_name", [f"send", f"send_content_parts"])
@pytest.mark.parametrize(f"failure_mode", [f"unknown_state", f"call_unknown"])
async def test_proactive_reply_unknown_preserves_handle_and_pending_delivery(
    tmp_path,
    monkeypatch,
    method_name,
    failure_mode,
) -> None:
    """Unknown proactive outcomes retain response_handle and pending state."""
    proxy = _build_proxy(tmp_path)

    async def fake_call(method, params, **_kwargs):
        if method == f"channel.response.open":
            return {f"response_handle": f"telegram:open:1"}
        if method == f"channel.response.describe":
            return {
                f"streaming": False,
                f"prepare": False,
                f"completion_reaction": False,
            }
        if method == f"channel.send":
            if failure_mode == f"call_unknown":
                raise ChannelCallUnknown(f"telegram", f"channel.send", 1)
            return _outbound(
                params[f"delivery_id"],
                DeliveryState.UNKNOWN,
                f"PLATFORM_RESULT_UNKNOWN",
            )
        if method == f"channel.response.finish":
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

    _wire_proxy(proxy, monkeypatch, fake_call)
    to_handle = encode_reply_target(user_id=f"u1", session_id=f"tg:chat:42")
    meta: dict = {f"chat_id": f"42"}

    expected_exc = (
        ChannelCallUnknown
        if failure_mode == f"call_unknown"
        else ChannelDeliveryError
    )
    with pytest.raises(expected_exc):
        if method_name == f"send":
            await proxy.send(to_handle, f"proactive", meta)
        else:
            await proxy.send_content_parts(
                to_handle,
                [TextContent(text=f"proactive")],
                meta,
            )

    assert meta.get(f"_reply_unknown") is True
    assert meta.get(f"response_handle") == f"telegram:open:1"
    assert isinstance(meta.get(f"_pending_delivery"), dict)
    assert meta[f"_pending_delivery"][f"delivery_id"]
    with pytest.raises(ValueError, match=f"REPLY_RESULT_UNKNOWN"):
        proxy.prepare_replay(to_handle, meta)
