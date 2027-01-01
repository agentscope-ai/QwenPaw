# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""End-to-end RPC tests for Issue #9216 outbound error classification."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.app.channels.base import BaseChannel
from qwenpaw.app.channels.isolated_proxy import (
    ChannelDeliveryError,
    IsolatedChannelProxy,
    _ResponseOpenDeliveryError,
)
from qwenpaw.app.channels.process_supervisor import LaunchSpec
from qwenpaw.channel_protocol.errors import (
    ProtocolValidationError,
    RPC_LIFECYCLE_ERROR,
    RpcError,
)
from qwenpaw.channel_protocol.models import (
    IdentityParams,
    ResponseOutcome,
)
from qwenpaw.channel_protocol.response_policy import ResponsePolicy
from qwenpaw.channel_protocol.response_receipts import ResponseReceiptStore
from qwenpaw.channel_protocol.shared import SharedChannelDescriptor
from qwenpaw.channel_protocol.shared_response_driver import (
    SharedResponseDriver,
)
from qwenpaw.channel_protocol.shared_worker import ChannelRuntime
from qwenpaw.channel_protocol.targets import encode_reply_target
from qwenpaw.plugins.execution.errors import FrameClosedError
from qwenpaw.plugins.execution.rpc import (
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    RpcPeer,
)
from qwenpaw.schemas import AgentRequest
from tests.channel_support.driver import module as load_channel_module


class _QueueTransport:
    """In-memory bidirectional JSON-RPC transport connecting two RpcPeers."""

    def __init__(
        self,
        inbox: asyncio.Queue[str | None],
        outbox: asyncio.Queue[str | None],
    ) -> None:
        self._inbox = inbox
        self._outbox = outbox
        self.is_closed = False

    async def send(
        self,
        payload: str,
        *args: object,
        **kwargs: object,
    ) -> None:
        del args, kwargs
        if self.is_closed:
            raise FrameClosedError(f"transport closed")
        await self._outbox.put(payload)

    async def receive(self) -> str:
        item = await self._inbox.get()
        if item is None:
            raise FrameClosedError(f"transport closed")
        return item

    async def aclose(self) -> None:
        if self.is_closed:
            return
        self.is_closed = True
        await self._inbox.put(None)
        await self._outbox.put(None)


class _DummyDeliveryError(RuntimeError):
    """Minimal classified delivery error for driver contract tests."""

    def __init__(
        self,
        reason_code: str,
        *,
        side_effect_possible: bool = False,
        retryable: bool = False,
    ) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code
        self.side_effect_possible = side_effect_possible
        self.retryable = retryable


class _TestSharedDriver(SharedResponseDriver):
    """Minimal SharedResponseDriver wired over real ChannelPeer RPC."""

    def __init__(
        self,
        *,
        continue_on_delivery_error: bool = False,
        send_unknown: bool = False,
    ) -> None:
        super().__init__(
            f"test",
            f"test.shared.responses",
            _DummyDeliveryError,
        )
        self._continue = continue_on_delivery_error
        self._send_unknown = send_unknown
        self._connected = True

    def _require_connected(self):
        if not self._connected:
            raise ValueError(f"NOT_CONNECTED")
        return self

    def response_open_policy(self) -> ResponsePolicy:
        return ResponsePolicy(continue_on_delivery_error=self._continue)

    def response_policy(self, response_handle: str) -> ResponsePolicy:
        return ResponsePolicy(
            streaming=True,
            prepare=True,
            continue_on_delivery_error=self._continue,
        )

    async def _open(self, params, request):
        del request
        self._identity(params)
        self._require_connected()
        target = str(params[f"to_handle"])
        with self.target_resolution():
            if not target or target.startswith(f"bad:"):
                raise _DummyDeliveryError(
                    f"OUTBOUND_TARGET_UNKNOWN",
                    side_effect_possible=False,
                )
        handle = f"test:reply:{target}"
        await self._persist_route(handle, {f"target": target})
        return {f"response_handle": handle}

    async def _perform_send(self, params):
        del params
        if self._send_unknown:
            raise _DummyDeliveryError(
                f"PLATFORM_RESULT_UNKNOWN",
                side_effect_possible=True,
            )
        raise _DummyDeliveryError(f"SEND_UNEXPECTED")

    async def _perform_reaction(self, params):
        del params
        raise _DummyDeliveryError(f"REACTION_UNEXPECTED")


def _build_proxy(
    tmp_path,
    channel_key: str,
    host_peer: RpcPeer,
    monkeypatch,
    *,
    diagnostics: list[str] | None = None,
) -> IsolatedChannelProxy:
    """Create an IsolatedChannelProxy backed by a real host RpcPeer."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    descriptor = SharedChannelDescriptor(
        schema_version=3,
        channel_key=channel_key,
        label={f"en": channel_key},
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
        capabilities=(f"channel.generic.v1",),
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
        instance_id=f"inst-{channel_key}",
        generation=1,
        qwenpaw_version=f"1.0.0",
        config={},
    )
    process = AsyncMock()
    proxy = IsolatedChannelProxy(
        process,
        launch_spec=spec,
        descriptor=descriptor,
        workspace_dir=tmp_path,
    )
    proxy.enabled = True
    proxy._ingress_open = True

    async def _call(method, params, *, timeout=None):
        return await host_peer.call(method, params, timeout=timeout)

    monkeypatch.setattr(proxy.channel_process, f"call", _call)
    monkeypatch.setattr(
        proxy.channel_process,
        f"health_snapshot",
        lambda: {
            f"state": f"ready",
            f"platform_state": f"connected",
            f"generation": 1,
        },
    )
    monkeypatch.setattr(
        proxy,
        f"_wait_connected",
        AsyncMock(return_value=None),
    )
    if diagnostics is not None:
        monkeypatch.setattr(proxy, f"_record_diagnostic", diagnostics.append)
    return proxy


@asynccontextmanager
async def _rpc_harness(
    tmp_path,
    channel_key: str,
    monkeypatch,
    *,
    bind_worker=None,
    driver=None,
    diagnostics: list[str] | None = None,
):
    """Wire a real ChannelRuntime.peer() to a host RpcPeer and proxy."""
    host_to_worker: asyncio.Queue[str | None] = asyncio.Queue()
    worker_to_host: asyncio.Queue[str | None] = asyncio.Queue()
    host_transport = _QueueTransport(worker_to_host, host_to_worker)
    worker_transport = _QueueTransport(host_to_worker, worker_to_host)

    runtime = ChannelRuntime()
    runtime._capabilities = (f"channel.generic.v1",)
    runtime._send_timeout = 30.0
    worker_peer = runtime.peer(worker_transport)
    host_peer = RpcPeer(host_transport, params_validator=lambda _m, p: p)

    state_store: dict[str, object] = {}
    receipts = ResponseReceiptStore(tmp_path / f"receipts.sqlite3")

    host_peer.register_method(
        f"host.state.get",
        lambda params, _req: {f"value": state_store.get(params[f"key"])},
    )

    def _state_put(params, _req):
        state_store[params[f"key"]] = json.loads(json.dumps(params[f"value"]))
        return {f"stored": True}

    host_peer.register_method(f"host.state.put", _state_put)
    host_peer.register_method(
        f"host.receipt.get",
        lambda params, _req: {f"value": receipts.get(params[f"key"])},
    )

    def _receipt_put(params, _req):
        receipts.put(params[f"key"], params[f"value"])
        return {f"stored": True}

    host_peer.register_method(f"host.receipt.put", _receipt_put)

    identity = IdentityParams(channel_key, f"inst-{channel_key}", 1)
    context = runtime.context(worker_peer, identity)
    if driver is not None:
        driver.bind(context)
    if bind_worker is not None:
        bind_worker(worker_peer, context, identity)

    await worker_peer.start()
    await host_peer.start()
    proxy = _build_proxy(
        tmp_path,
        channel_key,
        host_peer,
        monkeypatch,
        diagnostics=diagnostics,
    )
    try:
        yield SimpleNamespace(
            proxy=proxy,
            host_peer=host_peer,
            worker_peer=worker_peer,
            identity=identity,
            driver=driver,
        )
    finally:
        await host_peer.aclose()
        await worker_peer.aclose()
        cleanup = getattr(driver, f"_test_cleanup", None)
        if callable(cleanup):
            cleanup()


def _make_builtin_driver(channel_key: str, tmp_path):
    """Instantiate one real built-in channel driver in connected state."""
    mod = load_channel_module(channel_key)
    driver_cls = next(
        value
        for name, value in vars(mod).items()
        if isinstance(value, type)
        and name.endswith(f"Driver")
        and issubclass(value, SharedResponseDriver)
        and value is not SharedResponseDriver
    )
    driver = driver_cls()
    driver._connected = True
    driver._stopping = False

    if channel_key == f"azure_bot":
        state_mod = load_channel_module(f"azure_bot", f"state")
        store = state_mod.AzureBotStateStore(
            {
                f"workspace_dir": str(tmp_path / f"azure_state"),
                f"app_id": f"app-1",
            },
        )

        class _AzurePlatform:
            connected = True

            def resolve_target(self, target, meta):
                return store.resolve(target, meta)

        driver._platform = _AzurePlatform()
        driver._test_cleanup = store.close
    elif channel_key == f"sip":
        sip_mod = load_channel_module(f"sip", f"platform")
        platform = object.__new__(sip_mod.SIPPlatform)
        platform._accepting = True
        platform._calls = {}
        driver._platform = platform
    elif channel_key == f"yuanbao":
        yb_mod = load_channel_module(f"yuanbao", f"platform")
        platform = object.__new__(yb_mod.YuanbaoPlatform)
        platform._session_map = {}
        platform._load_session_map_from_disk = lambda: None
        driver._platform = platform
    elif channel_key == f"voice":
        voice_mod = load_channel_module(f"voice", f"platform")
        platform = object.__new__(voice_mod.VoicePlatform)
        platform._calls = {}
        platform._bindings = {}
        driver._platform = platform
    else:
        driver._platform = SimpleNamespace(
            connected=True,
            _accepting=True,
            listen_port=8080,
        )

    return driver


_BUILTIN_CASES = [
    (
        f"telegram",
        f"telegram:reply:deadbeef",
        f"OUTBOUND_TARGET_UNKNOWN",
    ),
    (
        f"telegram",
        encode_reply_target(user_id=f"42", session_id=f"telegram:-100:"),
        f"OUTBOUND_TARGET_UNKNOWN",
    ),
    (f"telegram", f"", f"OUTBOUND_TARGET_UNKNOWN"),
    (f"qq", f"", f"OUTBOUND_TARGET_UNKNOWN"),
    (f"qq", f"qq:c2c:unknown", f"OUTBOUND_TARGET_UNKNOWN"),
    (f"wecom", f"unknown", f"OUTBOUND_TARGET_UNKNOWN"),
    (f"azure_bot", f"unknown-conversation", f"OUTBOUND_TARGET_UNKNOWN"),
    (f"voice", f"voice:missing-call", f"CALL_CLOSED"),
    (f"sip", f"sip:missing-call", f"OUTBOUND_TARGET_UNKNOWN"),
    (f"matrix", f"matrix:   ", f"OUTBOUND_TARGET_UNKNOWN"),
    (f"onebot", f"not-a-number", f"OUTBOUND_TARGET_UNKNOWN"),
    (f"yuanbao", f"unknown-session", f"OUTBOUND_TARGET_UNKNOWN"),
    (f"discord", f"not-a-discord-target", f"OUTBOUND_TARGET_UNKNOWN"),
    (f"slack", f"", f"OUTBOUND_TARGET_UNKNOWN"),
    (f"mattermost", f"", f"OUTBOUND_TARGET_UNKNOWN"),
    (f"mqtt", f"", f"OUTBOUND_TARGET_UNKNOWN"),
    (f"imessage", f"imessage:   ", f"OUTBOUND_TARGET_UNKNOWN"),
    (f"wechat", f"wechat:   ", f"OUTBOUND_TARGET_UNKNOWN"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (f"channel_key", f"bad_target", f"expected_reason"),
    _BUILTIN_CASES,
)
async def test_builtin_drivers_classify_invalid_target_via_real_rpc(
    tmp_path,
    monkeypatch,
    channel_key: str,
    bad_target: str,
    expected_reason: str,
) -> None:
    """All 15 built-in drivers expose public ChannelDeliveryError via RPC."""
    driver = _make_builtin_driver(channel_key, tmp_path)
    async with _rpc_harness(
        tmp_path,
        channel_key,
        monkeypatch,
        driver=driver,
    ) as env:
        with pytest.raises(ChannelDeliveryError) as send_exc:
            await env.proxy.send(bad_target, f"hello", {})
        assert type(send_exc.value) is ChannelDeliveryError
        assert send_exc.value.reason_code == expected_reason
        assert send_exc.value.side_effect_possible is False
        assert send_exc.value.retryable is False

        with pytest.raises(ChannelDeliveryError) as parts_exc:
            await env.proxy.send_content_parts(
                bad_target,
                [{f"type": f"text", f"text": f"hello"}],
                {},
            )
        assert type(parts_exc.value) is ChannelDeliveryError
        assert parts_exc.value.reason_code == expected_reason
        assert parts_exc.value.side_effect_possible is False
        assert parts_exc.value.retryable is False

        if channel_key == f"telegram" and bad_target == f"":
            with pytest.raises(ChannelDeliveryError) as media_exc:
                await env.proxy.send_media(
                    bad_target,
                    {
                        f"type": f"image",
                        f"image_url": f"https://example.com/a.png",
                    },
                    {},
                )
            assert type(media_exc.value) is ChannelDeliveryError
            assert media_exc.value.reason_code == expected_reason
            assert media_exc.value.side_effect_possible is False
            assert media_exc.value.retryable is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("channel_key", "route"),
    [
        ("azure_bot", {"is_group": True, "conversation_id": "original"}),
        ("azure_bot", {"is_group": False, "conversation_id": "other"}),
        ("yuanbao", {"chat_type": "group", "sender_id": "original"}),
        ("yuanbao", {"chat_type": "c2c", "sender_id": "other"}),
    ],
)
async def test_private_reply_rejects_changed_target_before_open(
    tmp_path,
    monkeypatch,
    channel_key,
    route,
):
    driver = _make_builtin_driver(channel_key, tmp_path)
    monkeypatch.setattr(driver._platform, "resolve_target", lambda *_: route)
    async with _rpc_harness(
        tmp_path,
        channel_key,
        monkeypatch,
        driver=driver,
    ) as env:
        with pytest.raises(ChannelDeliveryError) as error:
            await env.proxy.send(
                "session",
                "private reply",
                {"is_group": False, "conversation_id": "original"},
            )
        assert error.value.reason_code == "OUTBOUND_TARGET_UNKNOWN"
        assert error.value.side_effect_possible is False
        assert error.value.retryable is False


@pytest.mark.asyncio
@pytest.mark.parametrize(f"effect_budget", [True, False])
async def test_channel_peer_whitelist_maps_bare_value_error(
    tmp_path,
    monkeypatch,
    effect_budget: bool,
) -> None:
    """ChannelPeer maps bare ValueError('OUTBOUND_TARGET_UNKNOWN') in open."""

    def _bind(worker_peer, _context, _identity):
        async def _open(_params, _request):
            raise ValueError(f"OUTBOUND_TARGET_UNKNOWN")

        if effect_budget:
            _open._channel_effect_budget = True
        worker_peer.register_method(f"channel.response.open", _open)

    async with _rpc_harness(
        tmp_path,
        f"custom",
        monkeypatch,
        bind_worker=_bind,
    ) as env:
        with pytest.raises(RpcError) as rpc_exc:
            await env.host_peer.call(
                f"channel.response.open",
                {
                    **env.identity.to_mapping(),
                    f"to_handle": f"bad",
                    f"meta": {},
                },
            )
        assert rpc_exc.value.code == RPC_LIFECYCLE_ERROR
        assert rpc_exc.value.data == {
            f"reason_code": f"OUTBOUND_TARGET_UNKNOWN",
            f"retryable": False,
        }

        with pytest.raises(ChannelDeliveryError) as send_exc:
            await env.proxy.send(f"bad", f"hello", {})
        assert type(send_exc.value) is ChannelDeliveryError
        assert send_exc.value.reason_code == f"OUTBOUND_TARGET_UNKNOWN"
        assert send_exc.value.side_effect_possible is False
        assert send_exc.value.retryable is False

        with pytest.raises(ChannelDeliveryError) as parts_exc:
            await env.proxy.send_content_parts(
                f"bad",
                [{f"type": f"text", f"text": f"hello"}],
                {},
            )
        assert type(parts_exc.value) is ChannelDeliveryError
        assert parts_exc.value.reason_code == f"OUTBOUND_TARGET_UNKNOWN"
        assert parts_exc.value.side_effect_possible is False
        assert parts_exc.value.retryable is False


class _DriverValueError(ValueError):
    """A driver-specific error outside the bare ValueError fallback."""


@pytest.mark.asyncio
@pytest.mark.parametrize(f"effect_budget", [True, False])
@pytest.mark.parametrize(
    (f"exc_factory", f"expected_code", f"expected_reason"),
    [
        (
            lambda: _DriverValueError(f"OUTBOUND_TARGET_UNKNOWN"),
            JSONRPC_INTERNAL_ERROR,
            f"INTERNAL_ERROR",
        ),
        (
            lambda: ValueError(f"NOT_CONNECTED"),
            JSONRPC_INTERNAL_ERROR,
            f"INTERNAL_ERROR",
        ),
        (
            lambda: ValueError(f"SCHEMA_MISMATCH"),
            JSONRPC_INTERNAL_ERROR,
            f"INTERNAL_ERROR",
        ),
        (
            lambda: RuntimeError(f"unexpected boom"),
            JSONRPC_INTERNAL_ERROR,
            f"INTERNAL_ERROR",
        ),
        (
            lambda: ProtocolValidationError(f"OUTBOUND_TARGET_UNKNOWN"),
            JSONRPC_INVALID_PARAMS,
            f"INVALID_PARAMS",
        ),
    ],
)
async def test_channel_peer_does_not_misclassify_other_open_errors(
    tmp_path,
    monkeypatch,
    effect_budget: bool,
    exc_factory,
    expected_code: int,
    expected_reason: str,
) -> None:
    """Non-whitelist errors in channel.response.open stay unclassified."""

    def _bind(worker_peer, _context, _identity):
        async def _open(_params, _request):
            raise exc_factory()

        if effect_budget:
            _open._channel_effect_budget = True
        worker_peer.register_method(f"channel.response.open", _open)

    async with _rpc_harness(
        tmp_path,
        f"custom",
        monkeypatch,
        bind_worker=_bind,
    ) as env:
        with pytest.raises(RpcError) as rpc_exc:
            await env.host_peer.call(
                f"channel.response.open",
                {
                    **env.identity.to_mapping(),
                    f"to_handle": f"target",
                    f"meta": {},
                },
            )
        assert rpc_exc.value.code == expected_code
        assert rpc_exc.value.data[f"reason_code"] == expected_reason


@pytest.mark.asyncio
@pytest.mark.parametrize(f"channel_key", [f"qq", f"wecom"])
async def test_qq_and_wecom_not_connected_not_wrapped_as_open_failed(
    tmp_path,
    monkeypatch,
    channel_key: str,
) -> None:
    """Disconnected QQ/WeCom _require_connected() stays outside open fail."""
    driver = _make_builtin_driver(channel_key, tmp_path)
    driver._connected = False
    async with _rpc_harness(
        tmp_path,
        channel_key,
        monkeypatch,
        driver=driver,
    ) as env:
        with pytest.raises(RpcError) as rpc_exc:
            await env.host_peer.call(
                f"channel.response.open",
                {
                    **env.identity.to_mapping(),
                    f"to_handle": f"valid-target",
                    f"meta": {},
                },
            )
        assert rpc_exc.value.code == JSONRPC_INTERNAL_ERROR
        assert rpc_exc.value.data[f"reason_code"] == f"INTERNAL_ERROR"


@pytest.mark.asyncio
async def test_voice_backpressure_not_wrapped_as_open_failed(
    tmp_path,
    monkeypatch,
) -> None:
    """Voice _admit_turn() backpressure is not classified as target refusal."""
    voice_driver_mod = load_channel_module(f"voice")
    driver = _make_builtin_driver(f"voice", tmp_path)
    connection = SimpleNamespace(
        session_binding=f"bind-1",
        connection_id=f"conn-1",
        platform_session_id=f"CA123",
        from_number=f"+15550001111",
        generation=1,
    )
    driver._platform._calls = {f"CA123": connection}
    driver._platform.connection = lambda binding: connection

    async with _rpc_harness(
        tmp_path,
        f"voice",
        monkeypatch,
        driver=driver,
    ) as env:
        for idx in range(voice_driver_mod._MAX_PENDING_TURNS_PER_CALL):
            await driver._persist_route(
                f"voice:reply:pending-{idx}",
                driver._route(connection, f"t{idx}"),
            )
        with pytest.raises(RpcError) as rpc_exc:
            await env.host_peer.call(
                f"channel.response.open",
                {
                    **env.identity.to_mapping(),
                    f"to_handle": f"voice:CA123",
                    f"meta": {},
                },
            )
        assert rpc_exc.value.code == JSONRPC_INTERNAL_ERROR
        assert rpc_exc.value.data[f"reason_code"] == f"INTERNAL_ERROR"


@pytest.mark.asyncio
async def test_sip_pending_capacity_not_wrapped_as_open_failed(
    tmp_path,
    monkeypatch,
) -> None:
    """SIP _new_route() pending capacity is not wrapped as open failure."""
    sip_driver_mod = load_channel_module(f"sip")
    driver = _make_builtin_driver(f"sip", tmp_path)
    route_attrs = {f"call_id": f"call-1", f"connection_epoch": f"ep-1"}
    driver._platform.target = lambda call_id: dict(route_attrs)

    async with _rpc_harness(
        tmp_path,
        f"sip",
        monkeypatch,
        driver=driver,
    ) as env:
        for idx in range(sip_driver_mod._MAX_PENDING_PER_CALL):
            await driver._persist_route(
                f"sip:reply:pending-{idx}",
                {**route_attrs, f"generation": f"1"},
            )
        with pytest.raises(RpcError) as rpc_exc:
            await env.host_peer.call(
                f"channel.response.open",
                {
                    **env.identity.to_mapping(),
                    f"to_handle": f"sip:call-1",
                    f"meta": {},
                },
            )
        assert rpc_exc.value.code == JSONRPC_INTERNAL_ERROR
        assert rpc_exc.value.data[f"reason_code"] == f"INTERNAL_ERROR"


@pytest.mark.asyncio
async def test_describe_passes_through_unknown_archived_and_terminal_handles(
    tmp_path,
    monkeypatch,
) -> None:
    """channel.response.describe maps ResponseStateError to RpcError."""
    driver = _TestSharedDriver(send_unknown=True)
    async with _rpc_harness(
        tmp_path,
        f"test",
        monkeypatch,
        driver=driver,
    ) as env:
        unknown_handle = f"test:reply:missing"
        with pytest.raises(RpcError) as unknown_rpc:
            await env.host_peer.call(
                f"channel.response.describe",
                {
                    **env.identity.to_mapping(),
                    f"response_handle": unknown_handle,
                },
            )
        assert unknown_rpc.value.code == RPC_LIFECYCLE_ERROR
        assert unknown_rpc.value.data == {
            f"reason_code": f"RESPONSE_HANDLE_UNKNOWN",
            f"retryable": False,
        }

        with pytest.raises(ChannelDeliveryError) as unknown_proxy:
            await env.proxy._response_policy(
                f"u1",
                {f"response_handle": unknown_handle},
            )
        assert type(unknown_proxy.value) is ChannelDeliveryError
        assert unknown_proxy.value.reason_code == f"RESPONSE_HANDLE_UNKNOWN"
        assert unknown_proxy.value.side_effect_possible is False
        assert unknown_proxy.value.retryable is False

        opened = await env.host_peer.call(
            f"channel.response.open",
            {
                **env.identity.to_mapping(),
                f"to_handle": f"user-1",
                f"meta": {},
            },
        )
        archived_handle = opened[f"response_handle"]
        unknown_send = await env.host_peer.call(
            f"channel.send",
            {
                **env.identity.to_mapping(),
                f"to_handle": archived_handle,
                f"delivery_id": f"delivery-unknown",
                f"operation": f"message.create",
                f"content_parts": [{f"type": f"text", f"text": f"hi"}],
            },
        )
        assert unknown_send[f"state"] == f"unknown"
        await env.host_peer.call(
            f"channel.response.finish",
            {
                **env.identity.to_mapping(),
                f"response_handle": archived_handle,
                f"outcome": f"completed",
            },
        )
        assert await driver._archived(archived_handle) is not None
        assert driver._routes.snapshot(archived_handle) is None
        with pytest.raises(RpcError) as archived_rpc:
            await env.host_peer.call(
                f"channel.response.describe",
                {
                    **env.identity.to_mapping(),
                    f"response_handle": archived_handle,
                },
            )
        assert archived_rpc.value.code == RPC_LIFECYCLE_ERROR
        assert archived_rpc.value.data == {
            f"reason_code": f"RESPONSE_CLOSED",
            f"retryable": False,
        }

        with pytest.raises(ChannelDeliveryError) as archived_proxy:
            await env.proxy._response_policy(
                f"u1",
                {f"response_handle": archived_handle},
            )
        assert type(archived_proxy.value) is ChannelDeliveryError
        assert archived_proxy.value.reason_code == f"RESPONSE_CLOSED"
        assert archived_proxy.value.side_effect_possible is False
        assert archived_proxy.value.retryable is False

        opened_terminal = await env.host_peer.call(
            f"channel.response.open",
            {
                **env.identity.to_mapping(),
                f"to_handle": f"user-2",
                f"meta": {},
            },
        )
        terminal_handle = opened_terminal[f"response_handle"]
        driver._routes.begin_finish(
            terminal_handle,
            ResponseOutcome.COMPLETED,
        )
        assert await driver._archived(terminal_handle) is None
        assert driver._routes.snapshot(terminal_handle) is not None
        with pytest.raises(RpcError) as terminal_rpc:
            await env.host_peer.call(
                f"channel.response.describe",
                {
                    **env.identity.to_mapping(),
                    f"response_handle": terminal_handle,
                },
            )
        assert terminal_rpc.value.code == RPC_LIFECYCLE_ERROR
        assert terminal_rpc.value.data == {
            f"reason_code": f"RESPONSE_CLOSED",
            f"retryable": False,
        }

        with pytest.raises(ChannelDeliveryError) as terminal_proxy:
            await env.proxy._response_policy(
                f"u2",
                {f"response_handle": terminal_handle},
            )
        assert type(terminal_proxy.value) is ChannelDeliveryError
        assert terminal_proxy.value.reason_code == f"RESPONSE_CLOSED"
        assert terminal_proxy.value.side_effect_possible is False
        assert terminal_proxy.value.retryable is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (f"isolated", f"continue_on_error"),
    [
        (True, False),
        (True, True),
        (False, True),
        (False, False),
    ],
)
async def test_ordinary_event_delivery_open_failure_combinations(
    tmp_path,
    monkeypatch,
    isolated: bool,
    continue_on_error: bool,
) -> None:
    """_ordinary_event_delivery never leaks _ResponseOpenDeliveryError."""
    diagnostics: list[str] = []
    driver = _TestSharedDriver(continue_on_delivery_error=continue_on_error)
    async with _rpc_harness(
        tmp_path,
        f"test",
        monkeypatch,
        driver=driver,
        diagnostics=diagnostics,
    ) as env:
        send_meta: dict[str, object] = {}
        send_stub = AsyncMock()
        token = env.proxy._response_context.set(
            {
                f"meta": send_meta,
                f"isolate_delivery_errors": isolated,
            },
        )
        try:
            if not isolated and continue_on_error:
                result = await env.proxy._ordinary_event_delivery(
                    f"bad:target",
                    send_meta,
                    send_stub,
                )
                assert result is None
                assert send_meta.get(f"_reply_failed") is True
                assert diagnostics == [f"EVENT_DELIVERY_FAILED"]
            else:
                with pytest.raises(ChannelDeliveryError) as exc_info:
                    await env.proxy._ordinary_event_delivery(
                        f"bad:target",
                        send_meta,
                        send_stub,
                    )
                assert type(exc_info.value) is ChannelDeliveryError
                assert exc_info.value.reason_code == f"OUTBOUND_TARGET_UNKNOWN"
                assert exc_info.value.side_effect_possible is False
                assert exc_info.value.retryable is False
            send_stub.assert_not_awaited()
        finally:
            env.proxy._response_context.reset(token)


@pytest.mark.asyncio
async def test_streaming_start_and_before_consume_delivery_error_detail(
    tmp_path,
    monkeypatch,
) -> None:
    """_ResponseOpenDeliveryError inherits ChannelDeliveryError metadata."""
    driver = _TestSharedDriver()
    async with _rpc_harness(
        tmp_path,
        f"test",
        monkeypatch,
        driver=driver,
    ) as env:
        request = AgentRequest(
            input=[],
            session_id=f"bad:session",
            user_id=f"bad:user",
            channel=f"test",
        )
        request.channel_meta = {}
        monkeypatch.setattr(
            env.proxy,
            f"get_to_handle_from_request",
            lambda _req: f"bad:target",
        )

        with pytest.raises(_ResponseOpenDeliveryError) as stream_exc:
            await env.proxy.on_streaming_start(
                request,
                f"bad:target",
                SimpleNamespace(),
                {},
                f"text",
            )
        assert isinstance(stream_exc.value, ChannelDeliveryError)
        assert stream_exc.value.reason_code == f"OUTBOUND_TARGET_UNKNOWN"
        assert stream_exc.value.side_effect_possible is False
        assert stream_exc.value.retryable is False
        assert (
            BaseChannel._delivery_error_detail(stream_exc.value)
            == f"_ResponseOpenDeliveryError(OUTBOUND_TARGET_UNKNOWN)"
        )

        with pytest.raises(_ResponseOpenDeliveryError) as consume_exc:
            await env.proxy._before_consume_process(request)
        assert isinstance(consume_exc.value, ChannelDeliveryError)
        assert consume_exc.value.reason_code == f"OUTBOUND_TARGET_UNKNOWN"
        assert consume_exc.value.side_effect_possible is False
        assert consume_exc.value.retryable is False
        assert (
            BaseChannel._delivery_error_detail(consume_exc.value)
            == f"_ResponseOpenDeliveryError(OUTBOUND_TARGET_UNKNOWN)"
        )
