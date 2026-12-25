# -*- coding: utf-8 -*-
"""Tests for host-layer channel delivery fault isolation."""

import asyncio
from dataclasses import dataclass
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.app.channels.base import BaseChannel
from qwenpaw.app.channels.isolated_proxy import (
    ChannelDeliveryError,
    IsolatedChannelProxy,
    _ChannelLifecycleError,
)
from qwenpaw.app.channels.process_supervisor import (
    ChannelCallUnknown,
    LaunchSpec,
)
from qwenpaw.app.sessions.registry import SessionRegistry
from qwenpaw.app.sessions.runtime import RunRequest, current_run
from qwenpaw.channel_protocol.errors import RPC_LIFECYCLE_ERROR, RpcError
from qwenpaw.channel_protocol.models import (
    DeliveryState,
    OutboundResult,
    RUN_EVENTS_CAPABILITY,
    TEXT_MERGE_CAPABILITY,
)
from qwenpaw.channel_protocol.shared import SharedChannelDescriptor
from qwenpaw.plugins._channels import register as register_sdk_channel
from qwenpaw.plugins.channel_workers import (
    ChannelDeliveryError as SDKChannelDeliveryError,
)
from qwenpaw.plugins.channels import ChannelSpec
from qwenpaw.plugins.errors import StaleContextError
from qwenpaw.runtime.runtime import Runtime
from qwenpaw.schemas import (
    AgentRequest,
    AgentResponse,
    FileContent,
    Message,
    MessageType,
    Role,
    RunStatus,
    TextContent,
)
from tests.channel_support.host import Host, rows, saved_texts
from tests.channel_support.process import eventually


@pytest.mark.parametrize("error", [ConnectionError, asyncio.CancelledError])
async def test_failed_command_releases_its_slot_and_preserves_next_input(
    error,
):
    from qwenpaw.app.channels.manager import _complete_queue_batch
    from qwenpaw.app.channels.unified_queue_manager import _AdmissionQueue

    queue = _AdmissionQueue(2)
    batch = ["/stop", "/queue next"]
    queue.hold_batch(len(batch))
    received = []

    async def receive(command):
        if command == "/stop":
            raise error("reply unavailable")
        received.append(command)

    channel = SimpleNamespace(
        channel="test",
        _extract_query_from_payload=str,
        _is_native_payload=lambda _: False,
        _input_route=lambda _: "session",
        consume_one=receive,
    )
    assert await _complete_queue_batch(channel, batch, queue) == 1
    assert received == ["/queue next"]
    assert queue.backlog == 0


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


def _file_message(url: str, msg_id: str = f"m_file") -> Message:
    msg = Message(
        id=msg_id,
        type=MessageType.MESSAGE,
        role=Role.ASSISTANT,
        content=[FileContent(file_url=url)],
        status=RunStatus.Completed,
    )
    msg.object = f"message"
    return msg


def _in_progress_message(msg_id: str = f"m1") -> Message:
    msg = Message(
        id=msg_id,
        type=MessageType.MESSAGE,
        role=Role.ASSISTANT,
        content=[],
        status=RunStatus.InProgress,
    )
    msg.object = f"message"
    return msg


def _completed_response(session_id: str = f"s1") -> AgentResponse:
    resp = AgentResponse(
        id=f"resp_1",
        status=RunStatus.Completed,
        session_id=session_id,
        output=[],
    )
    resp.object = f"response"
    return resp


def _make_request(
    session_id: str = f"s1",
    user_id: str = f"u1",
    meta: dict | None = None,
) -> AgentRequest:
    req = AgentRequest(
        input=[],
        session_id=session_id,
        user_id=user_id,
        channel=f"qq",
    )
    req.channel_meta = dict(meta or {})
    return req


def _make_payload(handle: str = f"qq:reply:r1") -> dict:
    return {
        f"sender_id": f"u1",
        f"session_id": f"s1",
        f"content_parts": [TextContent(text=f"hi")],
        f"meta": {f"response_handle": handle},
    }


def _outbound(
    delivery_id: str,
    state: DeliveryState = DeliveryState.ACKNOWLEDGED,
    reason: str | None = None,
) -> dict:
    return OutboundResult(delivery_id, state, reason).to_mapping()


def _build_proxy(
    tmp_path,
    process,
    *,
    capabilities: tuple[str, ...] = (f"channel.generic.v1",),
) -> IsolatedChannelProxy:
    tmp_path.mkdir(parents=True, exist_ok=True)
    descriptor = SharedChannelDescriptor(
        schema_version=3,
        channel_key=f"qq",
        label={f"en": f"QQ"},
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
        channel_key=f"qq",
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
    *,
    platform_state=None,
    diagnostics: list[str] | None = None,
    usage_mock: AsyncMock | None = None,
) -> AsyncMock:
    usage = usage_mock or AsyncMock(return_value=[])
    monkeypatch.setattr(proxy.channel_process, f"call", fake_call)
    monkeypatch.setattr(
        proxy.channel_process,
        f"health_snapshot",
        lambda: {
            f"state": f"ready",
            f"platform_state": (
                platform_state() if callable(platform_state) else f"connected"
            ),
            f"generation": 1,
        },
    )
    monkeypatch.setattr(proxy, f"_commit_turn_usage", usage)
    if diagnostics is not None:
        monkeypatch.setattr(proxy, f"_record_diagnostic", diagnostics.append)
    return usage


def _build_sdk_adapter(
    process,
    backend_cls,
    *,
    streaming: bool = False,
    on_reply_sent=None,
    guard_fn=None,
):
    """Create an in-process SDK channel adapter wired to minimal stubs."""

    class _Scope:
        def __init__(self):
            self.tasks: list[asyncio.Task] = []

        def task(self, coro, _name):
            task = asyncio.create_task(coro)
            self.tasks.append(task)
            return task

    class _Inv:
        resources = SimpleNamespace()
        session_id = f"s1"
        deadline = None
        _is_cancelled = staticmethod(lambda: False)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _Plugin:
        id = f"sdk-test"

        def __init__(self):
            self.registered = None
            self._api = SimpleNamespace(register_channel=self._reg)
            self._instance = SimpleNamespace(
                activity=SimpleNamespace(
                    blocked=False,
                    retain_cleanup=lambda _t: None,
                ),
            )
            self.resources = SimpleNamespace(
                _handles=[],
                scope=lambda _name: _Scope(),
            )

        def _reg(self, cls, **kwargs):
            self.registered = cls
            return cls

        def _register_contribution(self, fn, cls, **kwargs):
            return fn(cls, **kwargs)

        def _with_admission(self, handle, cls):
            return handle

        def _managed_stream(self, factory, _name, **_kwargs):
            return factory()

        def _guard(self):
            if guard_fn is not None:
                guard_fn()

        def _invocation(self, **kwargs):
            return _Inv()

        async def _call(self, fn, *args, **kwargs):
            return await fn(*args, **kwargs)

        def _config_values(self):
            return {}

        def _media_root(self, _ws):
            return None

        def _storage_root(self, _ws):
            return None

    @dataclass
    class _Ctx:
        resources: object
        session_id: str
        deadline: object
        _is_cancelled: object

    plugin = _Plugin()
    spec = ChannelSpec(
        f"sdk-inproc",
        f"SDK Inproc",
        backend_cls,
        streaming=streaming,
    )
    register_sdk_channel(plugin, spec)
    adapter = plugin.registered(process, {}, on_reply_sent, None, True)
    adapter._backend = backend_cls()
    adapter._sdk_scope = _Scope()
    adapter._workspace = SimpleNamespace(agent_id=f"ws1")
    adapter._receiving = True
    adapter._sdk_loop = asyncio.get_running_loop()
    adapter._send_timeout = 5
    adapter._sdk_context = _Ctx(None, f"s1", None, lambda: False)
    adapter._commit_turn_usage = AsyncMock(return_value=[])
    return adapter


class _StubChannel(BaseChannel):
    """Minimal BaseChannel subclass for testing delivery fault boundaries."""

    channel = f"stub"

    def __init__(self, process, *, streaming_enabled: bool = False):
        super().__init__(process)
        self.enabled = True
        self.streaming_enabled = streaming_enabled
        self.sent: list[str] = []
        self.consume_errors: list[str] = []
        self.recorded_failures: list[tuple[str, str]] = []
        self.usage_committed = False

    def _record_delivery_failure(self, request, send_meta, stage, exc):
        self.recorded_failures.append((stage, type(exc).__name__))

    async def _commit_turn_usage(
        self,
        request,
        session_id,
        *,
        emit_sse=True,
    ):
        self.usage_committed = True
        return [f'data: {{"type": "turn_usage"}}\n\n']

    async def _on_consume_error(self, request, to_handle, err_text):
        self.consume_errors.append(err_text)

    async def send(self, to_handle, text, meta=None):
        self.sent.append(text)

    async def send_content_parts(self, to_handle, parts, meta=None):
        text = f"\n".join(
            getattr(p, f"text", f"") for p in parts if getattr(p, f"text", f"")
        )
        await self.send(to_handle, text, meta)


def test_queue_body_uses_normal_ingress_even_when_split():
    from qwenpaw.app.channels.command_registry import CommandRegistry

    channel = _StubChannel(AsyncMock())
    registry = CommandRegistry()

    def priority(*parts):
        return channel.input_priority({"content_parts": parts}, registry)

    command = TextContent(text="/queue")
    assert priority(command, TextContent(text="  ")) == 10
    assert priority(TextContent(text="/stop all")) == 0
    assert priority(TextContent(text="/queue report")) == 20
    assert priority(command, TextContent(text="report")) == 20
    assert priority(command, FileContent(file_url="file:///report.csv")) == 20


@pytest.mark.asyncio
async def test_stream_delivery_error_keeps_runtime_exhausted_and_commits_usage(
    caplog,
):
    """A mid-turn delivery error must not close runtime or fail the run."""
    lifecycle = {
        f"exhausted": False,
        f"generator_exit": False,
        f"persisted": False,
    }

    async def process(_request):
        try:
            yield _completed_message(f"tool-attachment", f"m1")
            yield _completed_message(f"final-answer", f"m2")
            lifecycle[f"persisted"] = True
            terminal = _completed_response()
            current_run.get().observe_response(terminal)
            yield terminal
            lifecycle[f"exhausted"] = True
        except GeneratorExit:
            lifecycle[f"generator_exit"] = True
            raise

    channel = _StubChannel(process)
    attempts: list[str] = []

    async def fake_send(to_handle, text, meta=None):
        attempts.append(text)
        if text == f"tool-attachment":
            raise ChannelDeliveryError(
                OutboundResult(
                    f"d1",
                    DeliveryState.FAILED,
                    f"MEDIA_FILE_NOT_FOUND",
                ),
            )
        channel.sent.append(text)

    channel.send = fake_send
    finished: list[str] = []

    async def mark_finished(run_key, _ts):
        finished.append(run_key)

    with caplog.at_level("WARNING"):
        run = SessionRegistry().start_if_idle(
            "chat-1",
            RunRequest(
                _make_request(),
                channel.stream_one,
                owner=object(),
                finished=mark_finished,
            ),
        )
        await asyncio.wait_for(run.wait(), 3)
        events = list(run.events.replay.replay())
        assert run.outcome == "completed"
        assert sum('"type":"delivery_error"' in item for item in events) == 1

    assert lifecycle == {
        f"exhausted": True,
        f"generator_exit": False,
        f"persisted": True,
    }
    assert attempts == [f"tool-attachment", f"final-answer"]
    assert channel.sent == [f"final-answer"]
    assert channel.consume_errors == []
    assert channel.usage_committed is True
    assert finished == [f"chat-1"]
    assert not any(f"internal server error" in item for item in events)
    assert any(f"turn_usage" in item for item in events)
    assert channel.recorded_failures == [
        (f"message_completed", f"ChannelDeliveryError"),
    ]
    assert any(f"MEDIA_FILE_NOT_FOUND" in msg for msg in caplog.messages)


@pytest.mark.asyncio
@pytest.mark.parametrize(f"reconnect_before_final", [True, False])
async def test_channel_not_connected_does_not_cancel_runtime(
    tmp_path,
    monkeypatch,
    reconnect_before_final,
):
    """CHANNEL_NOT_CONNECTED during prepare or send leaves runtime intact."""
    lifecycle = {f"exhausted": False, f"generator_exit": False}
    state = {f"platform_state": f"disconnected"}
    intermediate_failed = asyncio.Event()

    async def process(_request):
        try:
            yield _completed_message(f"intermediate", f"m1")
            if reconnect_before_final:
                await asyncio.wait_for(intermediate_failed.wait(), 2)
                state[f"platform_state"] = f"connected"
            yield _completed_message(f"final-reply", f"m2")
            yield _completed_response()
            lifecycle[f"exhausted"] = True
        except GeneratorExit:
            lifecycle[f"generator_exit"] = True
            raise

    proxy = _build_proxy(tmp_path, process)
    record_failure = proxy._record_delivery_failure

    def record(request, meta, stage, error):
        record_failure(request, meta, stage, error)
        if stage == "message_completed":
            intermediate_failed.set()

    monkeypatch.setattr(proxy, "_record_delivery_failure", record)
    rpc_calls: list[tuple[str, dict]] = []

    async def fake_call(method, params, **kwargs):
        rpc_calls.append((method, dict(params)))
        if method == f"channel.response.open":
            return {f"response_handle": f"qq:reply:opened"}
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

    _wire_proxy(
        proxy,
        monkeypatch,
        fake_call,
        platform_state=lambda: state[f"platform_state"],
    )
    items = [item async for item in proxy.stream_one(_make_request())]

    assert items
    assert lifecycle == {f"exhausted": True, f"generator_exit": False}
    send_calls = [p for m, p in rpc_calls if m == f"channel.send"]
    finish_calls = [p for m, p in rpc_calls if m == f"channel.response.finish"]
    if reconnect_before_final:
        assert len(send_calls) == 1
        assert send_calls[0][f"content_parts"][0][f"text"] == f"final-reply"
        assert [c[f"outcome"] for c in finish_calls] == [f"failed"]
    else:
        assert send_calls == []
        assert finish_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    f"mode",
    [f"unknown_result", f"call_unknown", f"rpc_unknown", f"prepare_unknown"],
)
async def test_isolated_proxy_unknown_errors_fence_later_sends(
    tmp_path,
    monkeypatch,
    mode,
):
    """Unknown outcomes keep runtime alive while fencing all later sends."""
    lifecycle = {f"exhausted": False, f"generator_exit": False}

    async def process(_request):
        try:
            yield _completed_message(f"first", f"m1")
            yield _completed_message(f"second", f"m2")
            yield _completed_response()
            lifecycle[f"exhausted"] = True
        except GeneratorExit:
            lifecycle[f"generator_exit"] = True
            raise

    proxy = _build_proxy(
        tmp_path,
        process,
        capabilities=(f"channel.generic.v1", f"response.prepare"),
    )
    diagnostics: list[str] = []
    rpc_calls: list[tuple[str, dict]] = []

    async def fake_call(method, params, **kwargs):
        rpc_calls.append((method, dict(params)))
        if method == f"channel.response.describe":
            return {
                f"streaming": False,
                f"prepare": mode == f"prepare_unknown",
                f"completion_reaction": False,
            }
        if method == f"channel.response.prepare":
            return _outbound(
                params[f"delivery_id"],
                DeliveryState.UNKNOWN,
                f"PLATFORM_RESULT_UNKNOWN",
            )
        if method == f"channel.send":
            if mode == f"unknown_result":
                return _outbound(
                    params[f"delivery_id"],
                    DeliveryState.UNKNOWN,
                    f"PLATFORM_RESULT_UNKNOWN",
                )
            if mode == f"call_unknown":
                raise ChannelCallUnknown(f"ch", f"channel.send", 1)
            if mode == f"rpc_unknown":
                raise RpcError(
                    RPC_LIFECYCLE_ERROR,
                    f"unknown",
                    data={f"reason_code": f"PLATFORM_RESULT_UNKNOWN"},
                )
            return _outbound(params[f"delivery_id"])
        if method == f"channel.response.finish":
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

    _wire_proxy(proxy, monkeypatch, fake_call, diagnostics=diagnostics)
    _ = [item async for item in proxy.stream_one(_make_payload())]

    assert lifecycle == {f"exhausted": True, f"generator_exit": False}
    send_calls = [p for m, p in rpc_calls if m == f"channel.send"]
    finish_calls = [p for m, p in rpc_calls if m == f"channel.response.finish"]
    assert len(send_calls) == (0 if mode == f"prepare_unknown" else 1)
    assert [c[f"outcome"] for c in finish_calls] == [f"failed"]
    assert f"EVENT_DELIVERY_UNKNOWN" in diagnostics


@pytest.mark.asyncio
@pytest.mark.parametrize(f"trigger", [f"timer_flush", f"inline_flush"])
async def test_text_merge_unblocks_final_reply_after_determinate_failure(
    tmp_path,
    monkeypatch,
    trigger,
):
    """A cleared determinate merge failure must not block later reply text."""
    lifecycle = {f"exhausted": False, f"generator_exit": False}
    first_failed = asyncio.Event()

    async def process(_request):
        try:
            yield _completed_message(f"batch-one", f"m1")
            if trigger == f"timer_flush":
                await asyncio.wait_for(first_failed.wait(), timeout=2.0)
            else:
                yield _file_message(f"/tmp/a.png", f"m_media")
            yield _completed_message(f"final-body", f"m2")
            yield _completed_response()
            lifecycle[f"exhausted"] = True
        except GeneratorExit:
            lifecycle[f"generator_exit"] = True
            raise

    proxy = _build_proxy(
        tmp_path,
        process,
        capabilities=(f"channel.generic.v1", TEXT_MERGE_CAPABILITY),
    )
    sent_texts: list[str] = []
    finish_outcomes: list[str] = []

    async def fake_call(method, params, **kwargs):
        if method == f"channel.response.describe":
            return {
                f"streaming": False,
                f"prepare": False,
                f"completion_reaction": False,
                f"text_merge_delay_ms": 20 if trigger == f"timer_flush" else 0,
            }
        if method == f"channel.send":
            text = f" ".join(
                p.get(f"text", f"") for p in params.get(f"content_parts", [])
            ).strip()
            sent_texts.append(text)
            if text == f"batch-one":
                first_failed.set()
                return _outbound(
                    params[f"delivery_id"],
                    DeliveryState.FAILED,
                    f"PLATFORM_REJECTED",
                )
            return _outbound(params[f"delivery_id"])
        if method == f"channel.response.finish":
            finish_outcomes.append(params[f"outcome"])
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

    _wire_proxy(proxy, monkeypatch, fake_call)
    _ = [item async for item in proxy.stream_one(_make_payload())]

    assert lifecycle == {f"exhausted": True, f"generator_exit": False}
    assert f"batch-one" in sent_texts
    assert f"final-body" in sent_texts
    assert finish_outcomes == [f"failed"]


@pytest.mark.asyncio
async def test_text_merge_keeps_lifecycle_and_unknown_errors_fenced(
    tmp_path,
    monkeypatch,
):
    """Disabled/unknown text-merge errors must never be cleared."""
    lifecycle = {f"exhausted": False, f"generator_exit": False}
    first_done = asyncio.Event()

    async def process(_request):
        try:
            yield _completed_message(f"batch-one", f"m1")
            await asyncio.wait_for(first_done.wait(), timeout=2.0)
            yield _completed_message(f"batch-two", f"m2")
            yield _completed_response()
            lifecycle[f"exhausted"] = True
        except GeneratorExit:
            lifecycle[f"generator_exit"] = True
            raise

    proxy = _build_proxy(
        tmp_path,
        process,
        capabilities=(f"channel.generic.v1", TEXT_MERGE_CAPABILITY),
    )
    send_calls = 0

    async def fake_call(method, params, **kwargs):
        nonlocal send_calls
        if method == f"channel.response.describe":
            return {
                f"streaming": False,
                f"prepare": False,
                f"completion_reaction": False,
                f"text_merge_delay_ms": 20,
            }
        if method == f"channel.send":
            send_calls += 1
            first_done.set()
            return _outbound(
                params[f"delivery_id"],
                DeliveryState.UNKNOWN,
                f"PLATFORM_RESULT_UNKNOWN",
            )
        if method == f"channel.response.finish":
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

    _wire_proxy(proxy, monkeypatch, fake_call)
    _ = [item async for item in proxy.stream_one(_make_payload())]

    assert lifecycle == {f"exhausted": True, f"generator_exit": False}
    assert send_calls == 1

    # Verify _ChannelLifecycleError is never treated as clearable.
    token = proxy._response_context.set(
        {f"meta": {}, f"isolate_delivery_errors": True},
    )
    try:
        lifecycle_state = SimpleNamespace(
            error=_ChannelLifecycleError(
                OutboundResult(
                    f"disabled",
                    DeliveryState.FAILED,
                    f"CHANNEL_DISABLED",
                ),
            ),
            closed=False,
            fields=None,
            size=0,
            flush=None,
            identity=proxy._identity().to_mapping(),
        )
        assert not proxy._is_clearable_text_merge_error(lifecycle_state)
    finally:
        proxy._response_context.reset(token)


@pytest.mark.asyncio
async def test_streaming_failures_do_not_cancel_runtime_or_double_send():
    """Streaming start/delta/end failures stay isolated without fallback."""
    lifecycle = {f"exhausted": False, f"generator_exit": False}

    async def process(_request):
        try:
            yield _in_progress_message(f"msg-s")
            for chunk in (f"hel", f"lo"):
                delta = TextContent(text=chunk, delta=True, index=0)
                delta.object = f"content"
                delta.msg_id = f"msg-s"
                yield delta
                await asyncio.sleep(0.02)
            yield _completed_message(f"hello", f"msg-s")
            yield _completed_response()
            lifecycle[f"exhausted"] = True
        except GeneratorExit:
            lifecycle[f"generator_exit"] = True
            raise

    channel = _StubChannel(process, streaming_enabled=True)
    delta_calls = 0

    async def fail_start(*args, **kwargs):
        raise RuntimeError(f"CHANNEL_NOT_CONNECTED")

    async def fail_delta(*args, **kwargs):
        nonlocal delta_calls
        delta_calls += 1
        raise ChannelDeliveryError(
            OutboundResult(f"d", DeliveryState.FAILED, f"PLATFORM_REJECTED"),
        )

    async def fail_end(*args, **kwargs):
        raise ChannelDeliveryError(
            OutboundResult(f"e", DeliveryState.FAILED, f"PLATFORM_REJECTED"),
        )

    channel.on_streaming_start = fail_start
    channel.on_streaming_delta = fail_delta
    channel.on_streaming_end = fail_end

    _ = [item async for item in channel.stream_one(_make_request())]

    assert lifecycle == {f"exhausted": True, f"generator_exit": False}
    assert delta_calls == 2
    assert channel.sent == []
    assert channel.usage_committed is True


@pytest.mark.asyncio
async def test_finish_and_completion_errors_isolated_while_proactive_raises(
    tmp_path,
    monkeypatch,
):
    """Turn-end reaction/finish errors stay isolated; proactive send raises."""
    lifecycle = {f"exhausted": False, f"generator_exit": False}

    async def process(_request):
        try:
            yield _completed_message(f"answer", f"m1")
            yield _completed_response()
            lifecycle[f"exhausted"] = True
        except GeneratorExit:
            lifecycle[f"generator_exit"] = True
            raise

    proxy = _build_proxy(
        tmp_path,
        process,
        capabilities=(
            f"channel.generic.v1",
            f"reaction",
            RUN_EVENTS_CAPABILITY,
            TEXT_MERGE_CAPABILITY,
        ),
    )
    diagnostics: list[str] = []
    run_events: list[tuple[str, str]] = []

    async def fake_call(method, params, **kwargs):
        if method == f"channel.response.open":
            return {f"response_handle": f"qq:reply:proactive"}
        if method == f"channel.response.describe":
            return {
                f"streaming": False,
                f"prepare": False,
                f"completion_reaction": True,
                f"text_merge_delay_ms": 0,
            }
        if method == f"channel.run.event":
            run_events.append((params[f"phase"], params[f"status"]))
            return {f"status": f"complete"}
        if method == f"channel.send":
            if params[f"to_handle"] == f"qq:reply:proactive":
                return _outbound(
                    params[f"delivery_id"],
                    DeliveryState.FAILED,
                    f"PLATFORM_REJECTED",
                )
            return _outbound(params[f"delivery_id"])
        if method == f"channel.reaction":
            return _outbound(
                params[f"delivery_id"],
                DeliveryState.FAILED,
                f"REACTION_REJECTED",
            )
        if method == f"channel.response.finish":
            if params[f"response_handle"] == f"qq:reply:proactive":
                return {f"status": f"ok"}
            raise RuntimeError(f"finish boom")
        raise AssertionError(f"Unexpected RPC: {method}")

    usage = _wire_proxy(proxy, monkeypatch, fake_call, diagnostics=diagnostics)
    _ = [item async for item in proxy.stream_one(_make_payload())]

    assert lifecycle == {f"exhausted": True, f"generator_exit": False}
    usage.assert_awaited_once()
    assert run_events == [(f"start", f"running"), (f"end", f"failed")]
    assert f"RESPONSE_FINISH_FAILED" in diagnostics

    with pytest.raises(ChannelDeliveryError) as exc_info:
        await proxy.send(f"u1", f"direct ping", {})
    assert exc_info.value.reason_code == f"PLATFORM_REJECTED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    f"mode,expect_second_call",
    [
        (f"determinate", True),
        (f"unknown_delivery_error", False),
        (f"generic_error", False),
        (f"stale_guard", False),
    ],
)
async def test_in_process_sdk_adapter_fences_unknown_errors(
    mode,
    expect_second_call,
):
    """In-process SDK adapter continues runtime and fences unknown results."""
    lifecycle = {f"exhausted": False, f"generator_exit": False}
    sent_calls: list[str] = []
    run_events: list[tuple[str, str]] = []

    async def process(_request):
        try:
            yield _completed_message(f"first", f"m1")
            yield _completed_message(f"second", f"m2")
            yield _completed_response()
            lifecycle[f"exhausted"] = True
        except GeneratorExit:
            lifecycle[f"generator_exit"] = True
            raise

    class _Backend:
        async def start(self, _ctx):
            return None

        async def stop(self, _ctx):
            return None

        async def send(self, _ctx, message):
            sent_calls.append(f"".join(b.text for b in message.content))
            if len(sent_calls) == 1:
                if mode == f"determinate":
                    raise SDKChannelDeliveryError(
                        f"MEDIA_FILE_NOT_FOUND",
                        side_effect_possible=False,
                    )
                if mode == f"unknown_delivery_error":
                    raise SDKChannelDeliveryError(
                        f"ACK_LOST",
                        side_effect_possible=True,
                    )
                if mode == f"generic_error":
                    raise RuntimeError(f"socket reset")

        async def on_run(self, _ctx, event):
            run_events.append((event.phase, event.status))

    def guard():
        if mode == f"stale_guard":
            raise StaleContextError(f"stopped")

    adapter = _build_sdk_adapter(process, _Backend, guard_fn=guard)
    _ = [item async for item in adapter.stream_one(_make_request())]

    assert lifecycle == {f"exhausted": True, f"generator_exit": False}
    if mode == f"stale_guard":
        assert sent_calls == []
    else:
        expected = [f"first", f"second"] if expect_second_call else [f"first"]
        assert sent_calls == expected
    assert run_events == [(f"start", f"running"), (f"end", f"failed")]


@pytest.mark.asyncio
async def test_real_runtime_error_and_cancellation_preserve_semantics():
    """Real runtime failures and /stop cancellation must still propagate."""
    entered, crashed, release = (asyncio.Event() for _ in range(3))

    async def failing_process(_request):
        yield _completed_message(f"partial", f"m1")
        await entered.wait()
        yield _file_message("/tmp/result.pdf", "tool-file")
        crashed.set()
        raise ValueError(f"runtime boom")

    channel = _StubChannel(failing_process)
    delivered = []

    async def send_parts(_to, parts, _meta=None):
        if not delivered:
            entered.set()
            await release.wait()
        for part in parts:
            delivered.append(
                part.file_url if isinstance(part, FileContent) else part.text,
            )

    channel.send_content_parts = send_parts

    async def broken_consume_error(*args, **kwargs):
        raise RuntimeError(f"CHANNEL_NOT_CONNECTED")

    channel._on_consume_error = broken_consume_error

    async def consume_failed():
        with pytest.raises(ValueError, match="runtime boom"):
            async for _ in channel.stream_one(_make_request()):
                pass

    async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
        tasks.create_task(consume_failed())
        try:
            await crashed.wait()
        finally:
            release.set()
    assert delivered == ["partial", "/tmp/result.pdf"]

    cancel_state = {f"interrupted": False}
    started = asyncio.Event()

    async def hanging_process(_request):
        try:
            started.set()
            await asyncio.Future()
            yield _completed_response()
        except (asyncio.CancelledError, GeneratorExit):
            cancel_state[f"interrupted"] = True
            raise

    cancel_channel = _StubChannel(hanging_process)

    async def consume():
        async for _ in cancel_channel.stream_one(
            _make_request(),
        ):
            pass

    task = asyncio.create_task(consume())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancel_state[f"interrupted"] is True


@pytest.mark.asyncio
async def test_text_merge_concurrent_waiter_retains_final_text(
    monkeypatch,
    tmp_path,
):
    """A new text waiting on a failing determinate flush must still send."""
    first_entered = asyncio.Event()
    second_waiting = asyncio.Event()
    release_first = asyncio.Event()
    sent_texts: list[str] = []
    finish_outcomes: list[str] = []

    async def process(_request):
        yield _completed_message(f"batch-1", f"m1")
        await asyncio.wait_for(first_entered.wait(), timeout=2.0)
        yield _completed_message(f"final-body", f"m2")
        yield _completed_response()

    proxy = _build_proxy(
        tmp_path,
        process,
        capabilities=(f"channel.generic.v1", TEXT_MERGE_CAPABILITY),
    )
    orig_buffer = proxy._buffer_response_text

    async def spy_buffer(to_handle, meta, fields, **kwargs):
        if fields[f"content_parts"][0][f"text"] == f"final-body":
            second_waiting.set()
        return await orig_buffer(to_handle, meta, fields, **kwargs)

    monkeypatch.setattr(proxy, f"_buffer_response_text", spy_buffer)

    async def fake_call(method, params, **kwargs):
        if method == f"channel.response.describe":
            return {
                f"streaming": False,
                f"prepare": False,
                f"completion_reaction": False,
                f"text_merge_delay_ms": 10,
            }
        if method == f"channel.send":
            sent_texts.append(params[f"content_parts"][0][f"text"])
            if len(sent_texts) == 1:
                first_entered.set()
                await release_first.wait()
                return _outbound(
                    params[f"delivery_id"],
                    DeliveryState.FAILED,
                    f"MEDIA_FILE_NOT_FOUND",
                )
            return _outbound(params[f"delivery_id"])
        if method == f"channel.response.finish":
            finish_outcomes.append(params[f"outcome"])
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

    usage = _wire_proxy(proxy, monkeypatch, fake_call)

    async def release_once_waiting():
        try:
            await asyncio.wait_for(second_waiting.wait(), timeout=2.0)
            merge_state = proxy._text_merge[f"qq:reply:r1"]
            assert (
                merge_state.flush is not None and not merge_state.flush.done()
            )
        finally:
            release_first.set()

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(release_once_waiting())
        _ = [item async for item in proxy.stream_one(_make_payload())]

    assert sent_texts == [f"batch-1", f"final-body"]
    assert finish_outcomes == [f"failed"]
    usage.assert_awaited_once()


@pytest.mark.asyncio
async def test_text_merge_flush_before_media_and_error_recovers(
    monkeypatch,
    tmp_path,
):
    """Determinate text-merge flush failure must not drop media or errors."""
    sent_ops: list[list[dict]] = []
    finish_outcomes: list[str] = []

    async def process(_request):
        yield _completed_message(f"buffered-intro", f"m1")
        yield _file_message(f"/tmp/ok.pdf", f"m2")
        yield _completed_message(f"buffered-before-err", f"m3")
        err_resp = AgentResponse(
            id=f"r1",
            session_id=f"s1",
            status=RunStatus.Failed,
            error=SimpleNamespace(message=f"upstream failed"),
        )
        err_resp.object = f"response"
        yield err_resp

    proxy = _build_proxy(
        tmp_path,
        process,
        capabilities=(f"channel.generic.v1", TEXT_MERGE_CAPABILITY),
    )

    async def fake_call(method, params, **kwargs):
        if method == f"channel.response.describe":
            return {
                f"streaming": False,
                f"prepare": False,
                f"completion_reaction": False,
                f"text_merge_delay_ms": 500,
                f"text_merge_flush_before_media": True,
            }
        if method == f"channel.send":
            parts = params[f"content_parts"]
            sent_ops.append(parts)
            if parts[0][f"type"] == f"text" and parts[0][f"text"].startswith(
                f"buffered-",
            ):
                return _outbound(
                    params[f"delivery_id"],
                    DeliveryState.FAILED,
                    f"SEND_FAILED",
                )
            return _outbound(params[f"delivery_id"])
        if method == f"channel.response.finish":
            finish_outcomes.append(params[f"outcome"])
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

    _wire_proxy(proxy, monkeypatch, fake_call)
    _ = [item async for item in proxy.stream_one(_make_payload())]

    assert [parts[0][f"type"] for parts in sent_ops] == [
        f"text",
        f"file",
        f"text",
        f"text",
    ]
    assert sent_ops[1][0][f"file_url"] == f"/tmp/ok.pdf"
    assert f"upstream failed" in sent_ops[3][0][f"text"]
    assert finish_outcomes == [f"failed"]


@pytest.mark.asyncio
async def test_sdk_proactive_send_unaffected_by_auto_reply_fence():
    """Proactive SDK sends ignore auto-reply fencing and never mutate meta."""
    sent_calls: list[str] = []
    auto_failed = asyncio.Event()

    class _Backend:
        async def start(self, _ctx):
            return None

        async def stop(self, _ctx):
            return None

        async def send(self, _ctx, message):
            text = f"".join(b.text for b in message.content)
            sent_calls.append(text)
            if text in {f"proactive-1", f"auto-1"}:
                raise RuntimeError(f"transient socket error")

    holder: dict = {}

    async def process(_request):
        yield _completed_message(f"auto-1", f"m1")
        await asyncio.wait_for(auto_failed.wait(), 2)
        await holder[f"adapter"].send(f"u1", f"proactive-mid", {})
        yield _completed_message(f"auto-2", f"m2")
        yield _completed_response()

    adapter = _build_sdk_adapter(process, _Backend)
    holder[f"adapter"] = adapter
    record_failure = adapter._record_delivery_failure

    def record(request, meta, stage, error):
        record_failure(request, meta, stage, error)
        auto_failed.set()

    adapter._record_delivery_failure = record

    shared_meta = {f"session_id": f"s1"}
    with pytest.raises(RuntimeError, match=f"transient socket error"):
        await adapter.send(f"u1", f"proactive-1", shared_meta)
    assert f"_reply_unknown" not in shared_meta

    await adapter.send(f"u1", f"proactive-2", shared_meta)
    _ = [item async for item in adapter.stream_one(_make_request())]
    assert sent_calls == [
        f"proactive-1",
        f"proactive-2",
        f"auto-1",
        f"proactive-mid",
    ]


@pytest.mark.asyncio
async def test_sdk_stream_unknown_clears_contexts_and_produce_finally_safe():
    """SDK stream fencing frees _stream_contexts and isolates cleanup."""
    stream_calls: list[tuple[str, str]] = []
    run_events: list[tuple[str, str]] = []

    class _UnknownStartBackend:
        async def start(self, _ctx):
            return None

        async def stop(self, _ctx):
            return None

        async def send(self, _ctx, _message):
            return None

        async def on_stream(self, _ctx, event):
            stream_calls.append((event.phase, event.text))
            if event.phase == f"start":
                raise SDKChannelDeliveryError(
                    f"ACK_LOST",
                    side_effect_possible=True,
                )

        async def on_run(self, _ctx, event):
            run_events.append((event.phase, event.status))

    async def stream_process(_request):
        yield _in_progress_message(f"m1")
        yield SimpleNamespace(
            object=f"content",
            msg_id=f"m1",
            index=0,
            text=f"hello",
        )
        yield _completed_message(f"hello", f"m1")
        yield _completed_response()

    adapter = _build_sdk_adapter(
        stream_process,
        _UnknownStartBackend,
        streaming=True,
    )
    _ = [item async for item in adapter.stream_one(_make_request())]
    assert stream_calls == [(f"start", f"")]
    assert adapter._stream_contexts == {}
    assert run_events == [(f"start", f"running"), (f"end", f"failed")]

    class _BrokenEndBackend:
        async def start(self, _ctx):
            return None

        async def stop(self, _ctx):
            return None

        async def send(self, _ctx, _message):
            return None

        async def on_stream(self, _ctx, event):
            if event.phase == f"end":
                raise RuntimeError(f"stream end boom")

    async def crashing_stream_process(_request):
        yield _in_progress_message(f"m1")
        raise ValueError(f"real runtime failure")

    crash_adapter = _build_sdk_adapter(
        crashing_stream_process,
        _BrokenEndBackend,
        streaming=True,
    )
    with pytest.raises(ValueError, match=f"real runtime failure"):
        _ = [
            item
            async for item in crash_adapter.stream_one(
                _make_request(),
            )
        ]
    assert crash_adapter._stream_contexts == {}


@pytest.mark.asyncio
async def test_last_dispatch_gating_for_qq_placeholder_and_partial_success(
    monkeypatch,
    tmp_path,
):
    """last_dispatch skips total/placeholder-only failures, allows partial."""
    # Case 1: QQ-style stream.start placeholder succeeds, delta+end fail.
    qq_reply_sent = AsyncMock()

    async def stream_process(_request):
        yield _in_progress_message(f"m1")
        yield SimpleNamespace(
            object=f"content",
            msg_id=f"m1",
            index=0,
            text=f"hello world",
        )
        yield _completed_message(f"hello world", f"m1")
        yield _completed_response()

    qq_proxy = _build_proxy(
        tmp_path / f"qq",
        stream_process,
        capabilities=(f"channel.generic.v1", f"streaming"),
    )
    qq_proxy.streaming_enabled = True
    qq_proxy._on_reply_sent = qq_reply_sent

    async def qq_call(method, params, **kwargs):
        if method == f"channel.response.describe":
            return {
                f"streaming": True,
                f"prepare": False,
                f"completion_reaction": False,
            }
        if method == f"channel.send":
            if params[f"operation"] == f"stream.start":
                return _outbound(params[f"delivery_id"])
            raise RuntimeError(f"CHANNEL_NOT_CONNECTED")
        if method == f"channel.response.finish":
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

    _wire_proxy(qq_proxy, monkeypatch, qq_call)
    _ = [item async for item in qq_proxy.stream_one(_make_payload())]
    qq_reply_sent.assert_not_awaited()

    # Case 2: text_merge_delay_ms=0 final flush fails -> no on_reply_sent.
    merge_fail_sent = AsyncMock()

    async def single_text(_request):
        yield _completed_message(f"deferred-final", f"m1")
        yield _completed_response()

    merge_fail_proxy = _build_proxy(
        tmp_path / f"merge_fail",
        single_text,
        capabilities=(f"channel.generic.v1", TEXT_MERGE_CAPABILITY),
    )
    merge_fail_proxy._on_reply_sent = merge_fail_sent

    async def merge_fail_call(method, params, **kwargs):
        if method == f"channel.response.describe":
            return {
                f"streaming": False,
                f"prepare": False,
                f"completion_reaction": False,
                f"text_merge_delay_ms": 0,
            }
        if method == f"channel.send":
            return _outbound(
                params[f"delivery_id"],
                DeliveryState.FAILED,
                f"SEND_FAILED",
            )
        if method == f"channel.response.finish":
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

    _wire_proxy(merge_fail_proxy, monkeypatch, merge_fail_call)
    _ = [
        item
        async for item in merge_fail_proxy.stream_one(
            _make_payload(),
        )
    ]
    merge_fail_sent.assert_not_awaited()

    # Case 3: partial failure (media fails, final text succeeds) -> updates.
    partial_sent = AsyncMock()

    async def partial_process(_request):
        yield _file_message(f"/tmp/missing.png", f"m1")
        yield _completed_message(f"final text delivered", f"m2")
        yield _completed_response()

    partial_proxy = _build_proxy(
        tmp_path / f"partial",
        partial_process,
        capabilities=(f"channel.generic.v1", TEXT_MERGE_CAPABILITY),
    )
    partial_proxy._on_reply_sent = partial_sent

    async def partial_call(method, params, **kwargs):
        if method == f"channel.response.describe":
            return {
                f"streaming": False,
                f"prepare": False,
                f"completion_reaction": False,
                f"text_merge_delay_ms": 0,
            }
        if method == f"channel.send":
            if params[f"content_parts"][0][f"type"] == f"file":
                return _outbound(
                    params[f"delivery_id"],
                    DeliveryState.FAILED,
                    f"MEDIA_FILE_NOT_FOUND",
                )
            return _outbound(params[f"delivery_id"])
        if method == f"channel.response.finish":
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

    _wire_proxy(partial_proxy, monkeypatch, partial_call)
    _ = [
        item
        async for item in partial_proxy.stream_one(
            _make_payload(),
        )
    ]
    partial_sent.assert_awaited_once()


@pytest.mark.parametrize(
    f"raw_reason,expected",
    [
        (
            f"MEDIA_FILE_NOT_FOUND",
            f"ChannelDeliveryError(MEDIA_FILE_NOT_FOUND)",
        ),
        (f"VALID_CODE\n", f"ChannelDeliveryError"),
        (f"VALID_CODE\ninjected line", f"ChannelDeliveryError"),
        (f"user secret reply text", f"ChannelDeliveryError"),
        (f"A" * 65, f"ChannelDeliveryError"),
    ],
)
def test_delivery_error_detail_validates_reason_code(
    raw_reason,
    expected,
    caplog,
):
    """Unsafe or newline-bearing reason_code must not enter warning logs."""
    exc = SDKChannelDeliveryError(raw_reason, side_effect_possible=False)
    assert BaseChannel._delivery_error_detail(exc) == expected

    channel = _StubChannel(lambda _req: None)
    with caplog.at_level(logging.WARNING):
        channel._handle_delivery_error(
            _make_request(),
            {},
            f"message_completed",
            exc,
        )
    assert f"\n" not in caplog.records[-1].message
    assert f"user secret" not in caplog.records[-1].message
    assert f"injected line" not in caplog.records[-1].message


@pytest.mark.asyncio
async def test_deterministic_prepare_rejection_marks_failed_and_delivers(
    monkeypatch,
    tmp_path,
):
    """Deterministic response.prepare rejection keeps text and fails finish."""
    sent_texts: list[str] = []
    finish_outcomes: list[str] = []
    run_events: list[tuple[str, str]] = []
    diagnostics: list[str] = []

    async def process(_request):
        yield _completed_message(f"final answer", f"m1")
        yield _completed_response()

    proxy = _build_proxy(
        tmp_path,
        process,
        capabilities=(
            f"channel.generic.v1",
            f"response.prepare",
            RUN_EVENTS_CAPABILITY,
        ),
    )

    async def fake_call(method, params, **kwargs):
        if method == f"channel.response.describe":
            return {
                f"streaming": False,
                f"prepare": True,
                f"completion_reaction": False,
            }
        if method == f"channel.run.event":
            run_events.append((params[f"phase"], params[f"status"]))
            return {f"status": f"complete"}
        if method == f"channel.response.prepare":
            return _outbound(
                params[f"delivery_id"],
                DeliveryState.FAILED,
                f"BAD_REASON\nsecret",
            )
        if method == f"channel.send":
            sent_texts.append(params[f"content_parts"][0][f"text"])
            return _outbound(params[f"delivery_id"])
        if method == f"channel.response.finish":
            finish_outcomes.append(params[f"outcome"])
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

    _wire_proxy(proxy, monkeypatch, fake_call, diagnostics=diagnostics)
    _ = [item async for item in proxy.stream_one(_make_payload())]

    assert sent_texts == [f"final answer"]
    assert finish_outcomes == [f"failed"]
    assert run_events == [(f"start", f"running"), (f"end", f"failed")]
    assert f"RESPONSE_PREPARE_FAILED" in diagnostics
    assert all(f"\n" not in item for item in diagnostics)


@pytest.mark.asyncio
async def test_real_runtime_persists_session_and_commits_usage_after_failure(
    tmp_path,
    monkeypatch,
):
    """Real Runtime persists reply and commits usage after delivery failure."""
    host = await Host.create(tmp_path, monkeypatch)
    try:
        ws = await host.workspace(f"delivery-real", streaming_enabled=True)
        await host.real_agent(ws, reply=f"persisted real answer")

        cancel_saves: list[object] = []
        orig_cancel_save = Runtime._try_save_on_cancel

        async def spy_cancel_save(self_rt, ctx):
            cancel_saves.append(ctx)
            return await orig_cancel_save(self_rt, ctx)

        monkeypatch.setattr(Runtime, f"_try_save_on_cancel", spy_cancel_save)

        usage_committed: list[object] = []

        async def spy_finalize_usage(request):
            usage_committed.append(request)
            return (
                {
                    f"prompt_tokens": 5,
                    f"completion_tokens": 7,
                    f"total_tokens": 12,
                },
                None,
            )

        ws.finalize_turn_usage = spy_finalize_usage
        record = await host.loader.load_plugin_from_path(host.artifact())
        assert record.status == f"active"
        channel, _ = await host.identity(ws)

        orig_call = channel.channel_process.call
        injected = {f"done": False}

        async def inject_failure(method, params, **kwargs):
            if (
                method == f"channel.send"
                and params.get(f"operation") == f"stream.delta"
                and not injected[f"done"]
            ):
                injected[f"done"] = True
                return _outbound(
                    params[f"delivery_id"],
                    DeliveryState.FAILED,
                    f"MEDIA_FILE_NOT_FOUND",
                )
            return await orig_call(method, params, **kwargs)

        monkeypatch.setattr(channel.channel_process, f"call", inject_failure)
        ack = await host.emit(ws, text=f"native input", room=f"conversation")
        assert ack[f"accepted_event_ids"] == [f"one"]
        await eventually(lambda: bool(rows(host.ledger, f"finished")))

        assert injected[f"done"] is True
        assert cancel_saves == []
        assert len(usage_committed) == 1
        assert await saved_texts(ws, f"conversation") == [
            f"native input",
            f"persisted real answer",
        ]
        assert any(
            row.get(f"operation") == f"stream.end"
            and row.get(f"text") == f"persisted real answer"
            for row in rows(host.ledger, f"sent")
        )
        assert rows(host.ledger, f"finished")[-1][f"outcome"] == f"failed"
    finally:
        await host.close()
