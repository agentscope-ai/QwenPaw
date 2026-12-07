# -*- coding: utf-8 -*-
"""Tests for host-layer channel delivery fault isolation."""

import asyncio
from dataclasses import dataclass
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
from qwenpaw.app.task_tracker import TaskTracker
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


def _build_proxy(
    tmp_path,
    process,
    *,
    capabilities: tuple[str, ...] = (f"channel.generic.v1",),
) -> IsolatedChannelProxy:
    descriptor_path = tmp_path / f"channel.json"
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
        descriptor_path=descriptor_path,
        source_revision=f"rev1",
        descriptor=descriptor,
        requirements=(),
        channel_key=f"qq",
        instance_id=f"inst-1",
        generation=1,
        qwenpaw_version=f"1.0.0",
        config={},
    )
    return IsolatedChannelProxy(
        process,
        launch_spec=spec,
        descriptor=descriptor,
        workspace_dir=tmp_path,
    )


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


@pytest.mark.asyncio
async def test_stream_delivery_error_keeps_runtime_exhausted_and_commits_usage(
    caplog,
):
    """A mid-turn delivery error must not close runtime or fail TaskTracker."""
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
            yield _completed_response()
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

    tracker = TaskTracker()
    request = _make_request()
    with caplog.at_level(f"WARNING"):
        queue, is_new = await tracker.attach_or_start(
            f"chat-1",
            request,
            channel._stream_with_tracker,
            on_finished=mark_finished,
        )
        assert is_new
        events = [
            item async for item in tracker.stream_from_queue(queue, f"chat-1")
        ]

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

    async def process(_request):
        try:
            yield _completed_message(f"intermediate", f"m1")
            if reconnect_before_final:
                state[f"platform_state"] = f"connected"
            yield _completed_message(f"final-reply", f"m2")
            yield _completed_response()
            lifecycle[f"exhausted"] = True
        except GeneratorExit:
            lifecycle[f"generator_exit"] = True
            raise

    proxy = _build_proxy(tmp_path, process)
    proxy.enabled = True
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
            return OutboundResult(
                params[f"delivery_id"],
                DeliveryState.ACKNOWLEDGED,
            ).to_mapping()
        if method == f"channel.response.finish":
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

    monkeypatch.setattr(proxy.channel_process, f"call", fake_call)
    monkeypatch.setattr(
        proxy.channel_process,
        f"health_snapshot",
        lambda: {
            f"state": f"ready",
            f"platform_state": state[f"platform_state"],
            f"generation": 1,
        },
    )
    monkeypatch.setattr(
        proxy,
        f"_commit_turn_usage",
        AsyncMock(return_value=[]),
    )

    payload = _make_request(meta={})
    items = [item async for item in proxy._stream_with_tracker(payload)]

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
        # Route was never opened, so no finish RPC can be emitted.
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

    caps = (f"channel.generic.v1", f"response.prepare")
    proxy = _build_proxy(tmp_path, process, capabilities=caps)
    proxy.enabled = True
    diagnostics: list[str] = []
    proxy._record_diagnostic = diagnostics.append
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
            return OutboundResult(
                params[f"delivery_id"],
                DeliveryState.UNKNOWN,
                f"PLATFORM_RESULT_UNKNOWN",
            ).to_mapping()
        if method == f"channel.send":
            if mode == f"unknown_result":
                return OutboundResult(
                    params[f"delivery_id"],
                    DeliveryState.UNKNOWN,
                    f"PLATFORM_RESULT_UNKNOWN",
                ).to_mapping()
            if mode == f"call_unknown":
                raise ChannelCallUnknown(f"ch", f"channel.send", 1)
            if mode == f"rpc_unknown":
                raise RpcError(
                    RPC_LIFECYCLE_ERROR,
                    f"unknown",
                    data={f"reason_code": f"PLATFORM_RESULT_UNKNOWN"},
                )
            return OutboundResult(
                params[f"delivery_id"],
                DeliveryState.ACKNOWLEDGED,
            ).to_mapping()
        if method == f"channel.response.finish":
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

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
    monkeypatch.setattr(
        proxy,
        f"_commit_turn_usage",
        AsyncMock(return_value=[]),
    )

    payload = {
        f"sender_id": f"u1",
        f"session_id": f"s1",
        f"content_parts": [TextContent(text=f"hi")],
        f"meta": {f"response_handle": f"qq:reply:h1"},
    }
    _ = [item async for item in proxy._stream_with_tracker(payload)]

    assert lifecycle == {f"exhausted": True, f"generator_exit": False}
    send_calls = [p for m, p in rpc_calls if m == f"channel.send"]
    finish_calls = [p for m, p in rpc_calls if m == f"channel.response.finish"]
    expected_sends = 0 if mode == f"prepare_unknown" else 1
    assert len(send_calls) == expected_sends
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
                # A media message flushes prior buffered text inline.
                media_msg = Message(
                    id=f"m_media",
                    type=MessageType.MESSAGE,
                    role=Role.ASSISTANT,
                    content=[TextContent(text=f"")],
                    status=RunStatus.Completed,
                )
                media_msg.object = f"message"
                yield media_msg
            yield _completed_message(f"final-body", f"m2")
            yield _completed_response()
            lifecycle[f"exhausted"] = True
        except GeneratorExit:
            lifecycle[f"generator_exit"] = True
            raise

    caps = (f"channel.generic.v1", TEXT_MERGE_CAPABILITY)
    proxy = _build_proxy(tmp_path, process, capabilities=caps)
    proxy.enabled = True
    sent_texts: list[str] = []
    finish_outcomes: list[str] = []

    if trigger == f"inline_flush":
        orig_parts = proxy._message_to_content_parts

        def parts_with_media(message):
            if getattr(message, f"id", f"") == f"m_media":
                return [
                    SimpleNamespace(
                        model_dump=lambda **kw: {
                            f"type": f"image",
                            f"image_url": f"https://example.com/a.png",
                        },
                        type=f"image",
                    ),
                ]
            return orig_parts(message)

        monkeypatch.setattr(
            proxy,
            f"_message_to_content_parts",
            parts_with_media,
        )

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
                return OutboundResult(
                    params[f"delivery_id"],
                    DeliveryState.FAILED,
                    f"PLATFORM_REJECTED",
                ).to_mapping()
            return OutboundResult(
                params[f"delivery_id"],
                DeliveryState.ACKNOWLEDGED,
            ).to_mapping()
        if method == f"channel.response.finish":
            finish_outcomes.append(params[f"outcome"])
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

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
    monkeypatch.setattr(
        proxy,
        f"_commit_turn_usage",
        AsyncMock(return_value=[]),
    )

    payload = {
        f"sender_id": f"u1",
        f"session_id": f"s1",
        f"content_parts": [TextContent(text=f"hi")],
        f"meta": {f"response_handle": f"qq:reply:merge-1"},
    }
    _ = [item async for item in proxy._stream_with_tracker(payload)]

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

    caps = (f"channel.generic.v1", TEXT_MERGE_CAPABILITY)
    proxy = _build_proxy(tmp_path, process, capabilities=caps)
    proxy.enabled = True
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
            return OutboundResult(
                params[f"delivery_id"],
                DeliveryState.UNKNOWN,
                f"PLATFORM_RESULT_UNKNOWN",
            ).to_mapping()
        if method == f"channel.response.finish":
            return {f"status": f"ok"}
        raise AssertionError(f"Unexpected RPC: {method}")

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
    monkeypatch.setattr(
        proxy,
        f"_commit_turn_usage",
        AsyncMock(return_value=[]),
    )

    payload = {
        f"sender_id": f"u1",
        f"session_id": f"s1",
        f"content_parts": [TextContent(text=f"hi")],
        f"meta": {f"response_handle": f"qq:reply:merge-u"},
    }
    _ = [item async for item in proxy._stream_with_tracker(payload)]

    assert lifecycle == {f"exhausted": True, f"generator_exit": False}
    assert send_calls == 1

    # Verify _ChannelLifecycleError is never treated as clearable.
    proxy._response_context.set(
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
        proxy._response_context.set(None)


@pytest.mark.asyncio
async def test_streaming_failures_do_not_cancel_runtime_or_double_send():
    """Streaming start/delta/end failures stay isolated without fallback."""
    lifecycle = {f"exhausted": False, f"generator_exit": False}

    async def process(_request):
        try:
            in_prog = Message(
                id=f"msg-s",
                type=MessageType.MESSAGE,
                role=Role.ASSISTANT,
                content=[],
                status=RunStatus.InProgress,
            )
            in_prog.object = f"message"
            yield in_prog

            delta1 = TextContent(text=f"hel", delta=True, index=0)
            delta1.object = f"content"
            delta1.msg_id = f"msg-s"
            yield delta1
            await asyncio.sleep(0.02)

            delta2 = TextContent(text=f"lo", delta=True, index=0)
            delta2.object = f"content"
            delta2.msg_id = f"msg-s"
            yield delta2
            await asyncio.sleep(0.02)

            done = _completed_message(f"hello", f"msg-s")
            yield done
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

    _ = [item async for item in channel._stream_with_tracker(_make_request())]

    assert lifecycle == {f"exhausted": True, f"generator_exit": False}
    assert delta_calls == 2
    # Failed stream.end must not fall through to on_event_message_completed.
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

    caps = (
        f"channel.generic.v1",
        f"reaction",
        RUN_EVENTS_CAPABILITY,
        TEXT_MERGE_CAPABILITY,
    )
    proxy = _build_proxy(tmp_path, process, capabilities=caps)
    proxy.enabled = True
    diagnostics: list[str] = []
    proxy._record_diagnostic = diagnostics.append
    run_events: list[tuple[str, str]] = []
    usage_mock = AsyncMock(return_value=[])
    monkeypatch.setattr(proxy, f"_commit_turn_usage", usage_mock)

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
                return OutboundResult(
                    params[f"delivery_id"],
                    DeliveryState.FAILED,
                    f"PLATFORM_REJECTED",
                ).to_mapping()
            return OutboundResult(
                params[f"delivery_id"],
                DeliveryState.ACKNOWLEDGED,
            ).to_mapping()
        if method == f"channel.reaction":
            return OutboundResult(
                params[f"delivery_id"],
                DeliveryState.FAILED,
                f"REACTION_REJECTED",
            ).to_mapping()
        if method == f"channel.response.finish":
            if params[f"response_handle"] == f"qq:reply:proactive":
                return {f"status": f"ok"}
            raise RuntimeError(f"finish boom")
        raise AssertionError(f"Unexpected RPC: {method}")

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

    payload = {
        f"sender_id": f"u1",
        f"session_id": f"s1",
        f"content_parts": [TextContent(text=f"hi")],
        f"meta": {f"response_handle": f"qq:reply:r1"},
    }
    _ = [item async for item in proxy._stream_with_tracker(payload)]

    assert lifecycle == {f"exhausted": True, f"generator_exit": False}
    usage_mock.assert_awaited_once()
    assert run_events == [(f"start", f"running"), (f"end", f"failed")]
    assert f"RESPONSE_FINISH_FAILED" in diagnostics

    # Proactive send must still raise ChannelDeliveryError to direct callers.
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
            text = f"".join(b.text for b in message.content)
            sent_calls.append(text)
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

    class _Scope:
        def __init__(self):
            self.tasks: list[asyncio.Task] = []

        def task(self, coro, _name):
            task = asyncio.create_task(coro)
            self.tasks.append(task)
            return task

    class _Inv:
        def __init__(self):
            self.resources = SimpleNamespace()
            self.session_id = f"s1"
            self.deadline = None
            self._is_cancelled = lambda: False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _Plugin:
        def __init__(self):
            self.id = f"sdk-test"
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
            self.guard_calls = 0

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
            self.guard_calls += 1
            if mode == f"stale_guard" and self.guard_calls >= 1:
                raise StaleContextError(f"stopped")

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
    spec = ChannelSpec(f"sdk-inproc", f"SDK Inproc", _Backend)
    register_sdk_channel(plugin, spec)
    adapter_cls = plugin.registered
    adapter = adapter_cls(process, {}, None, None, True)
    adapter._backend = _Backend()
    adapter._sdk_scope = _Scope()
    adapter._workspace = SimpleNamespace(agent_id=f"ws1")
    adapter._receiving = True
    adapter._sdk_context = _Ctx(None, f"s1", None, lambda: False)
    adapter._commit_turn_usage = AsyncMock(return_value=[])

    request = _make_request()
    _ = [item async for item in adapter._stream_with_tracker(request)]

    assert lifecycle == {f"exhausted": True, f"generator_exit": False}
    if mode == f"stale_guard":
        assert sent_calls == []
    elif expect_second_call:
        assert sent_calls == [f"first", f"second"]
    else:
        assert sent_calls == [f"first"]
    assert run_events == [(f"start", f"running"), (f"end", f"failed")]


@pytest.mark.asyncio
async def test_real_runtime_error_and_cancellation_preserve_semantics():
    """Real runtime failures and /stop cancellation must still propagate."""

    async def failing_process(_request):
        yield _completed_message(f"partial", f"m1")
        raise ValueError(f"runtime boom")

    channel = _StubChannel(failing_process)

    async def broken_consume_error(*args, **kwargs):
        raise RuntimeError(f"CHANNEL_NOT_CONNECTED")

    channel._on_consume_error = broken_consume_error

    with pytest.raises(ValueError, match=f"runtime boom"):
        _ = [
            item
            async for item in channel._stream_with_tracker(_make_request())
        ]

    # Cancellation must still propagate and interrupt the runtime generator.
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
        async for _ in cancel_channel._stream_with_tracker(_make_request()):
            pass

    task = asyncio.create_task(consume())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancel_state[f"interrupted"] is True
