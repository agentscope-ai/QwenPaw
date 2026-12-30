# -*- coding: utf-8 -*-
"""Tests for cross-model fallback boundaries."""

# pylint: disable=protected-access

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, AsyncGenerator, cast

import pytest
from agentscope.message import (
    Msg,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolResultState,
)
from agentscope.model import ChatModelBase
from agentscope.model._model_response import ChatResponse, StructuredResponse
from agentscope.model._model_usage import ChatUsage

from qwenpaw.agents import model_factory, prompt
from qwenpaw.agents.context.overflow_recovery import (
    call_with_overflow_recovery,
)
from qwenpaw.agents.memory.proactive import proactive_responder
from qwenpaw.agents.react_agent import QwenPawAgent
from qwenpaw.config.config import (
    AgentProfileConfig,
    FallbackPolicyConfig,
    ModelSlotConfig,
)
from qwenpaw.providers import model_cooldown
from qwenpaw.providers.capping_formatter import (
    _CappingAnthropicFormatter,
    _CappingOpenAIFormatter,
)
from qwenpaw.providers.fallback_chat_model import (
    FallbackChatModel,
    install_fallback_notice_sink,
)
from qwenpaw.providers.model_cooldown import CooldownPolicy
from qwenpaw.providers.model_selection import (
    current_model_slot,
    runtime_model_context,
)
from qwenpaw.providers.provider import ModelInfo
from qwenpaw.providers.rate_limiter import _limiters
from qwenpaw.providers.retry_chat_model import (
    RateLimitConfig,
    RetryChatModel,
    RetryConfig,
)
from qwenpaw.runtime.builder import AgentBuilder
from qwenpaw.token_usage.model_wrapper import TokenRecordingModelWrapper


class FakeModel(ChatModelBase):
    """Minimal model with injectable behavior."""

    def __init__(
        self,
        name: str,
        behavior: Any,
        *,
        context_size: int = 32_768,
        provider_id: str = "",
    ) -> None:
        super().__init__(
            credential=None,
            model=name,
            parameters=ChatModelBase.Parameters(),
            stream=True,
            context_size=context_size,
        )
        self.behavior = behavior
        self.calls = 0
        self._provider_id = provider_id

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        if isinstance(self.behavior, Exception):
            raise self.behavior
        return self.behavior()

    async def generate_structured_output(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        return await self(*args, **kwargs)


class _FakeFormatter:
    """Minimal stand-in for a QwenPaw formatter."""

    def __init__(self, media_types: list[str]) -> None:
        self.supported_input_media_types = media_types


class FormattingFakeModel(FakeModel):
    """Fake model that records the payload produced by its formatter."""

    def __init__(self, name: str, behavior: Any, formatter: Any) -> None:
        super().__init__(name, behavior)
        self.formatter = formatter
        self.formatted_messages: list[dict[str, Any]] = []

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        self.formatted_messages = await self.formatter.format(
            kwargs["messages"],
        )
        if isinstance(self.behavior, Exception):
            raise self.behavior
        return self.behavior()


class HttpError(Exception):
    """Exception carrying an HTTP status."""

    def __init__(self, status_code: int, message: str | None = None) -> None:
        super().__init__(message or f"HTTP {status_code}")
        self.status_code = status_code


async def _stream(
    *items: ChatResponse,
    error: Exception | None = None,
) -> AsyncGenerator[ChatResponse, None]:
    for item in items:
        yield item
    if error is not None:
        raise error


async def _idle_stream(
    state: dict[str, int],
) -> AsyncGenerator[ChatResponse, None]:
    try:
        await asyncio.Event().wait()
        yield _response("unreachable")
    finally:
        state["closed"] += 1


def _response(text: str) -> ChatResponse:
    return ChatResponse(
        content=[{"type": "text", "text": text}],
        is_last=True,
    )


def test_excluding_models_copies_nested_chain_and_preserves_policies():
    primary = FakeModel("A", lambda: _response("ok"), provider_id="p")
    memory = FakeModel("M", lambda: _response("ok"), provider_id="p")
    other = FakeModel("B", lambda: _response("ok"), provider_id="p")
    nested = FallbackChatModel([memory, other], fallback_on_any_error=True)
    original = FallbackChatModel([primary, memory, nested])

    filtered = original.without_models({("p", "M")})

    assert filtered._models[0] is primary
    assert filtered._fallback_on_any_error is False
    assert filtered._models[1] is other
    assert original._models == [primary, memory, nested]
    assert nested._models == [memory, other]
    assert original.without_models({("p", name) for name in "AMB"}) is None
    assert original.without_models({("p", name) for name in "AM"}) is other


@pytest.mark.parametrize("fallback_on_any_error", [False, True])
def test_excluding_models_retains_multi_candidate_policy(
    fallback_on_any_error,
):
    models = [
        FakeModel(name, HttpError(401), provider_id="p") for name in "MAB"
    ]
    original = FallbackChatModel(
        models,
        fallback_on_any_error=fallback_on_any_error,
    )

    filtered = original.without_models({("p", "M")})

    assert filtered._models == models[1:]
    assert filtered._fallback_on_any_error is fallback_on_any_error


def test_excluding_models_retains_cooldown_policy() -> None:
    models = [
        FakeModel(name, HttpError(503), provider_id=f"p") for name in f"MAB"
    ]
    custom_cooldown = CooldownPolicy(
        enabled=False,
        base_seconds=15.0,
        max_seconds=120.0,
    )
    original = FallbackChatModel(models, cooldown=custom_cooldown)

    filtered = original.without_models({(f"p", f"M")})

    assert isinstance(filtered, FallbackChatModel)
    assert filtered._cooldown == custom_cooldown


def _without_cooldown() -> CooldownPolicy:
    """Hold cooldown out of tests whose subject is not cooldown.

    Cooldown makes a settled request expose the candidate the next
    request will start with, so a test about identity, usage, or the
    reset invariant must disable it to keep testing what it was written
    for.  Cooldown behaviour has its own tests below.
    """
    return CooldownPolicy(enabled=False)


async def test_falls_back_on_transient_error_before_output() -> None:
    primary = FakeModel("primary", HttpError(503))
    fallback = FakeModel("fallback", lambda: _stream(_response("ok")))
    model = FallbackChatModel([primary, fallback])

    response = await model(messages=[], tools=[])
    chunks = [chunk async for chunk in response]

    assert chunks[0].content[0]["text"] == "ok"
    assert primary.calls == 1
    assert fallback.calls == 1
    assert chunks[0].metadata["qwenpaw_model_fallbacks"] == [
        {
            "type": "model_fallback",
            "from_provider_id": "",
            "from_model_id": "primary",
            "to_provider_id": "",
            "to_model_id": "fallback",
            "reason_kind": "transient",
        },
    ]


async def test_forced_fallback_handles_runtime_auth_failure() -> None:
    """A dedicated memory model may fall back on any pre-output failure."""
    memory_model = FakeModel("memory", HttpError(401))
    main_model = FakeModel("main", lambda: _stream(_response("ok")))
    model = FallbackChatModel(
        [memory_model, main_model],
        fallback_on_any_error=True,
    )

    response = await model(messages=[], tools=[])
    chunks = [chunk async for chunk in response]

    assert chunks[0].content[0]["text"] == "ok"
    assert memory_model.calls == 1
    assert main_model.calls == 1


async def test_stream_idle_timeout_falls_back_after_retries() -> None:
    _limiters.clear()
    state = {"closed": 0}
    try:
        primary = FakeModel(
            "primary",
            lambda: _idle_stream(state),
        )
        retried_primary = RetryChatModel(
            primary,
            retry_config=RetryConfig(
                enabled=True,
                max_retries=1,
                backoff_base=0.01,
                backoff_cap=0.01,
            ),
            rate_limit_config=RateLimitConfig(
                max_concurrent=1,
                max_qpm=0,
                pause_seconds=1.0,
                jitter_range=0.0,
                acquire_timeout=10.0,
            ),
            stream_first_content_timeout=0.15,
            stream_idle_timeout=0.15,
        )
        fallback = FakeModel(
            "fallback",
            lambda: _stream(_response("ok")),
        )
        model = FallbackChatModel([retried_primary, fallback])

        response = await model(messages=[], tools=[])
        chunks = [chunk async for chunk in response]

        assert chunks[-1].content[0]["text"] == "ok"
        assert primary.calls == 2
        assert fallback.calls == 1
        assert state["closed"] == 2
        assert chunks[-1].metadata["qwenpaw_model_fallbacks"] == [
            {
                "type": "model_fallback",
                "from_provider_id": "",
                "from_model_id": "primary",
                "to_provider_id": "",
                "to_model_id": "fallback",
                "reason_kind": "transient",
            },
        ]
    finally:
        _limiters.clear()


async def test_falls_back_when_primary_model_is_not_found() -> None:
    primary = FakeModel(
        "retired-primary",
        HttpError(404),
        provider_id="primary-provider",
    )
    fallback = FakeModel(
        "fallback",
        lambda: _response("fallback-ok"),
        provider_id="fallback-provider",
    )
    model = FallbackChatModel([primary, fallback])

    response = await model(messages=[], tools=[])

    assert response.content[0]["text"] == "fallback-ok"
    assert primary.calls == 1
    assert fallback.calls == 1
    assert response.metadata["qwenpaw_model_fallbacks"] == [
        {
            "type": "model_fallback",
            "from_provider_id": "primary-provider",
            "from_model_id": "retired-primary",
            "to_provider_id": "fallback-provider",
            "to_model_id": "fallback",
            "reason_kind": "model_not_found",
        },
    ]


async def test_falls_back_when_primary_quota_returns_http_400() -> None:
    primary = FakeModel(
        "primary",
        HttpError(400, "quota exceeded"),
        provider_id="primary-provider",
    )
    fallback = FakeModel(
        "fallback",
        lambda: _response("fallback-ok"),
        provider_id="fallback-provider",
    )
    model = FallbackChatModel([primary, fallback])

    response = await model(messages=[], tools=[])

    assert response.content[0]["text"] == "fallback-ok"
    assert primary.calls == 1
    assert fallback.calls == 1
    assert response.metadata["qwenpaw_model_fallbacks"] == [
        {
            "type": "model_fallback",
            "from_provider_id": "primary-provider",
            "from_model_id": "primary",
            "to_provider_id": "fallback-provider",
            "to_model_id": "fallback",
            "reason_kind": "quota_exceeded",
        },
    ]


async def test_quota_400_falls_back_without_retrying_primary() -> None:
    _limiters.clear()
    try:
        primary = FakeModel("primary", HttpError(400, "quota exceeded"))
        retried_primary = RetryChatModel(
            primary,
            retry_config=RetryConfig(
                enabled=True,
                max_retries=3,
                backoff_base=0.1,
                backoff_cap=0.1,
            ),
            rate_limit_config=RateLimitConfig(
                max_concurrent=1,
                max_qpm=0,
                pause_seconds=1.0,
                jitter_range=0.0,
                acquire_timeout=10.0,
            ),
        )
        fallback = FakeModel("fallback", lambda: _response("fallback-ok"))
        model = FallbackChatModel([retried_primary, fallback])

        response = await model(messages=[], tools=[])

        assert response.content[0]["text"] == "fallback-ok"
        assert primary.calls == 1
        assert fallback.calls == 1
    finally:
        _limiters.clear()


@pytest.mark.parametrize(
    ("primary_size", "fallback_size"),
    [
        (128_000, 1_000_000),
        (1_000_000, 128_000),
    ],
)
async def test_identity_and_context_follow_fallback(
    primary_size: int,
    fallback_size: int,
) -> None:
    primary = FakeModel(
        "primary",
        HttpError(429),
        context_size=primary_size,
        provider_id="primary-provider",
    )
    fallback = FakeModel(
        "fallback",
        lambda: _response("ok"),
        context_size=fallback_size,
        provider_id="fallback-provider",
    )
    model = FallbackChatModel(
        [primary, fallback],
        cooldown=_without_cooldown(),
    )

    response = await model(messages=[], tools=[])

    assert response.content[0]["text"] == "ok"
    # During the request the response metadata reports the serving model;
    # once the request settles, identity resets to the primary so the
    # compaction budget and capability learning size for the model the
    # NEXT request will try first.  Cooldown is disabled here so that
    # "next request" stays unambiguously the primary.
    actual = response.metadata["qwenpaw_actual_model"]
    assert actual["model_id"] == "fallback"
    assert actual["context_size"] == fallback_size
    assert model.model == "primary"
    assert model.context_size == primary_size
    assert response.metadata["qwenpaw_model_fallbacks"] == [
        {
            "type": "model_fallback",
            "from_provider_id": "primary-provider",
            "from_model_id": "primary",
            "to_provider_id": "fallback-provider",
            "to_model_id": "fallback",
            "reason_kind": "rate_limited",
        },
    ]


async def test_does_not_fallback_after_stream_output() -> None:
    primary = FakeModel(
        "primary",
        lambda: _stream(_response("partial"), error=HttpError(503)),
    )
    fallback = FakeModel("fallback", lambda: _stream(_response("unused")))
    model = FallbackChatModel([primary, fallback])

    response = await model(messages=[], tools=[])
    with pytest.raises(HttpError):
        _ = [chunk async for chunk in response]

    assert fallback.calls == 0


async def test_falls_back_after_empty_stream_control_chunk() -> None:
    primary = FakeModel(
        "primary",
        lambda: _stream(
            ChatResponse(
                content=[{"type": "text", "text": ""}],
                is_last=False,
            ),
            error=HttpError(503),
        ),
    )
    fallback = FakeModel("fallback", lambda: _stream(_response("ok")))
    model = FallbackChatModel([primary, fallback])

    response = await model(messages=[], tools=[])
    chunks = [chunk async for chunk in response]

    assert chunks[-1].content[0]["text"] == "ok"
    assert fallback.calls == 1


async def test_skips_fallback_that_fails_before_returning_stream() -> None:
    primary = FakeModel(
        "primary",
        lambda: _stream(error=HttpError(503)),
    )
    first_fallback = FakeModel("first-fallback", HttpError(429))
    second_fallback = FakeModel(
        "second-fallback",
        lambda: _stream(_response("ok")),
    )
    model = FallbackChatModel(
        [primary, first_fallback, second_fallback],
    )

    response = await model(messages=[], tools=[])
    chunks = [chunk async for chunk in response]

    assert chunks[-1].content[0]["text"] == "ok"
    assert first_fallback.calls == 1
    assert second_fallback.calls == 1


async def test_does_not_fallback_on_authentication_error() -> None:
    primary = FakeModel("primary", HttpError(401))
    fallback = FakeModel("fallback", lambda: _stream(_response("unused")))
    model = FallbackChatModel([primary, fallback])

    with pytest.raises(HttpError):
        await model(messages=[], tools=[])

    assert fallback.calls == 0


class ClosableModel(FakeModel):
    """Model that records closure of its active provider stream."""

    def __init__(self) -> None:
        super().__init__("closable", self._stream)
        self.closed = False
        self.cancelled = False
        self.generator_exited = False
        self.release = asyncio.Event()

    async def _stream(self) -> AsyncGenerator[ChatResponse, None]:
        try:
            yield ChatResponse(
                content=[{"type": "text", "text": "partial"}],
                is_last=False,
            )
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        except GeneratorExit:
            self.generator_exited = True
            raise
        finally:
            self.closed = True


def _full_wrapper_chain(inner: ChatModelBase) -> FallbackChatModel:
    recorded = TokenRecordingModelWrapper("unit", inner)
    retried = RetryChatModel(
        recorded,
        retry_config=RetryConfig(enabled=False),
        rate_limit_config=RateLimitConfig(
            max_concurrent=1,
            max_qpm=0,
            pause_seconds=1.0,
            jitter_range=0.0,
            acquire_timeout=10.0,
        ),
    )
    return FallbackChatModel([retried])


async def test_abandoned_full_wrapper_chain_closes_provider_stream() -> None:
    _limiters.clear()
    try:
        inner = ClosableModel()
        model = _full_wrapper_chain(inner)
        result = await model(messages=[], tools=[])
        stream = cast(AsyncGenerator[ChatResponse, None], result)

        await anext(stream)
        await stream.aclose()

        assert inner.closed is True
        assert inner.generator_exited is True
    finally:
        _limiters.clear()


async def test_cancelled_full_wrapper_chain_closes_provider_stream() -> None:
    _limiters.clear()
    try:
        inner = ClosableModel()
        wrapped = _full_wrapper_chain(inner)
        fallback = FakeModel(
            "fallback",
            lambda: _stream(_response("unused")),
        )
        model = FallbackChatModel([wrapped, fallback])
        result = await model(messages=[], tools=[])
        stream = cast(AsyncGenerator[ChatResponse, None], result)

        await anext(stream)
        pending = asyncio.ensure_future(anext(stream))
        await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending

        assert inner.cancelled is True
        assert inner.closed is True
        assert fallback.calls == 0
    finally:
        _limiters.clear()


async def _drain_stream(model: FallbackChatModel) -> list[ChatResponse]:
    """Call *model* and collect its streamed chunks."""
    response = await model(messages=[], tools=[])
    return [chunk async for chunk in response]


def _ok_stream_model(
    name: str,
    text: str = f"ok",
    *,
    context_size: int = 32_768,
    provider_id: str = f"",
) -> FakeModel:
    return FakeModel(
        name,
        lambda: _stream(_response(text)),
        context_size=context_size,
        provider_id=provider_id,
    )


def _window_pair(
    primary_size: int = 128_000,
    fallback_size: int = 8_192,
) -> tuple[FakeModel, FakeModel]:
    return (
        FakeModel(
            f"primary",
            HttpError(503),
            context_size=primary_size,
            provider_id=f"p-main",
        ),
        _ok_stream_model(
            f"fallback",
            context_size=fallback_size,
            provider_id=f"p-small",
        ),
    )


@pytest.mark.parametrize(
    (f"cooldown", f"expected_primary_calls"),
    [(_without_cooldown(), 2), (None, 1)],
    ids=[f"cooldown-off", f"cooldown-on"],
)
async def test_cooldown_controls_whether_next_request_skips_primary(
    cooldown: CooldownPolicy | None,
    expected_primary_calls: int,
) -> None:
    primary = FakeModel(f"primary", lambda: _stream(error=HttpError(503)))
    fallback = _ok_stream_model(f"fallback")
    model = FallbackChatModel([primary, fallback], cooldown=cooldown)

    for _ in range(2):
        await _drain_stream(model)

    assert primary.calls == expected_primary_calls
    assert fallback.calls == 2


async def test_cooling_candidate_is_a_last_resort_not_a_hole() -> None:
    """A cooling candidate moves to the back rather than being dropped."""
    primary = _ok_stream_model(f"primary", f"primary-ok")
    fallback = FakeModel(f"fallback", HttpError(503))
    model = FallbackChatModel([primary, fallback])
    model_cooldown.record_model_failure(
        f":primary",
        HttpError(503),
        CooldownPolicy(),
    )

    assert model._request_plan() == (1, 0)
    chunks = await _drain_stream(model)
    assert chunks[-1].content[0]["text"] == f"primary-ok"
    assert (primary.calls, fallback.calls) == (1, 1)


async def test_cooling_down_primary_is_retried_after_its_window(
    cooldown_clock,
) -> None:
    primary = FakeModel(f"primary", lambda: _stream(error=HttpError(503)))
    fallback = _ok_stream_model(f"fallback")
    model = FallbackChatModel([primary, fallback])

    await _drain_stream(model)
    assert primary.calls == 1

    primary.behavior = lambda: _stream(_response(f"recovered"))
    cooldown_clock.value += 61.0
    chunks = await _drain_stream(model)

    assert primary.calls == 2
    assert chunks[-1].content[0]["text"] == f"recovered"


async def test_all_candidates_cooling_down_uses_the_configured_order() -> None:
    """When every candidate is cooling down, the configured order runs."""
    primary = _ok_stream_model(f"primary", f"primary-ok")
    fallback = _ok_stream_model(f"fallback", f"unused")
    model = FallbackChatModel([primary, fallback])
    for key in (f":primary", f":fallback"):
        model_cooldown.record_model_failure(
            key,
            HttpError(503),
            CooldownPolicy(),
        )

    assert model._request_plan() == (0, 1)
    chunks = await _drain_stream(model)
    assert primary.calls == 1
    assert chunks[-1].content[0]["text"] == f"primary-ok"


async def test_skips_every_cooling_down_candidate() -> None:
    primary = FakeModel(f"primary", lambda: _stream(error=HttpError(503)))
    first_fallback = FakeModel(f"first-fallback", HttpError(503))
    second_fallback = _ok_stream_model(f"second-fallback")
    model = FallbackChatModel([primary, first_fallback, second_fallback])

    await _drain_stream(model)
    assert (primary.calls, first_fallback.calls) == (1, 1)
    assert model_cooldown.is_on_cooldown(f":primary") is True
    assert model_cooldown.is_on_cooldown(f":first-fallback") is True

    chunks = await _drain_stream(model)
    assert chunks[-1].content[0]["text"] == f"ok"
    assert (primary.calls, first_fallback.calls, second_fallback.calls) == (
        1,
        1,
        2,
    )


async def test_request_level_and_post_output_failures_do_not_cool() -> None:
    """Request-level errors and post-output stream breaks leave models hot."""
    primary = FakeModel(f"primary", lambda: _stream(error=HttpError(503)))
    first_fallback = FakeModel(
        f"first-fallback",
        ValueError(f"context length exceeded"),
    )
    second_fallback = _ok_stream_model(f"second-fallback")
    await _drain_stream(
        FallbackChatModel([primary, first_fallback, second_fallback]),
    )
    assert model_cooldown.is_on_cooldown(f":primary") is True
    assert model_cooldown.is_on_cooldown(f":first-fallback") is False

    partial_primary = FakeModel(
        f"partial",
        lambda: _stream(_response(f"partial"), error=HttpError(503)),
    )
    model = FallbackChatModel(
        [partial_primary, _ok_stream_model(f"unused")],
    )
    with pytest.raises(HttpError):
        await _drain_stream(model)
    assert model_cooldown.is_on_cooldown(f":partial") is False


async def test_cooldown_start_publishes_a_notice() -> None:
    sink = install_fallback_notice_sink()
    primary = FakeModel(f"primary", lambda: _stream(error=HttpError(503)))
    fallback = _ok_stream_model(f"fallback", provider_id=f"fallback-provider")
    model = FallbackChatModel([primary, fallback])

    await _drain_stream(model)
    sink["events"] = []
    sink["actual_model"] = None
    await _drain_stream(model)

    assert sink["events"] == [
        {
            f"type": f"model_fallback",
            f"from_provider_id": f"",
            f"from_model_id": f"primary",
            f"to_provider_id": f"fallback-provider",
            f"to_model_id": f"fallback",
            f"reason_kind": f"cooldown",
        },
    ]
    assert (sink["actual_model"] or {})["model_id"] == f"fallback"


async def test_larger_fallback_exposes_next_start_capped_at_primary(
    cooldown_clock,
) -> None:
    """Between requests, window stays capped at primary's and tracks expiry."""
    primary, fallback = _window_pair(
        primary_size=32_768,
        fallback_size=262_144,
    )
    model = FallbackChatModel([primary, fallback])

    await _drain_stream(model)
    assert model.model == f"fallback"
    assert model.model_key == f"fallback"
    assert model.context_size == 32_768

    cooldown_clock.value += 120.0
    assert model._request_plan() == (0, 1)
    assert model.model == f"primary"
    assert model.context_size == 32_768


async def test_smaller_fallback_window_tracks_fresh_chain_expiry_clear_and_task(
    cooldown_clock,
) -> None:
    """Dynamic resolution keeps pre-request budget accurate across states."""
    primary, fallback = _window_pair(primary_size=128_000, fallback_size=8_192)
    model = FallbackChatModel([primary, fallback])

    async def read_in_other_task() -> tuple[str, int]:
        return model.model, model.context_size

    await asyncio.create_task(_drain_stream(model))
    # Another task and a freshly built chain both see the cooling 8K budget.
    assert await asyncio.create_task(read_in_other_task()) == (
        f"fallback",
        8_192,
    )

    fresh = FallbackChatModel(list(_window_pair(128_000, 8_192)))
    assert (fresh.model, fresh.model_key, fresh.context_size) == (
        f"fallback",
        f"fallback",
        8_192,
    )

    # Cooldown expiry restores 128K without requiring another call.
    cooldown_clock.value += 61.0
    assert (model.model, model.context_size) == (f"primary", 128_000)

    # Re-cooling then clearing the provider's cooldowns restores 128K too.
    model_cooldown.record_model_failure(
        f"p-main:primary",
        HttpError(503),
        CooldownPolicy(),
    )
    assert model.context_size == 8_192
    model_cooldown.clear_provider_cooldowns(f"p-main")
    assert (model.model, model.context_size) == (f"primary", 128_000)


async def test_structured_output_skips_a_cooling_down_primary() -> None:
    primary = FakeModel(f"primary", HttpError(503))
    fallback = FakeModel(
        f"fallback",
        lambda: StructuredResponse(content={f"answer": f"ok"}),
    )
    model = FallbackChatModel([primary, fallback])

    await model.generate_structured_output(messages=[], tools=[])
    await model.generate_structured_output(messages=[], tools=[])
    assert (primary.calls, fallback.calls) == (1, 2)


async def test_cooldown_is_shared_across_chain_instances() -> None:
    first = FallbackChatModel(
        [
            FakeModel(f"primary", lambda: _stream(error=HttpError(503))),
            _ok_stream_model(f"fallback"),
        ],
    )
    await _drain_stream(first)

    second_primary = FakeModel(
        f"primary",
        lambda: _stream(error=HttpError(503)),
    )
    second = FallbackChatModel([second_primary, _ok_stream_model(f"fallback")])
    await _drain_stream(second)
    assert second_primary.calls == 0


async def test_shared_failures_use_per_agent_cooldown(cooldown_clock) -> None:
    """Share failures, but apply each agent's base duration and cap."""
    primary = FakeModel(f"primary", HttpError(503), provider_id=f"shared")
    first = FallbackChatModel([primary, _ok_stream_model(f"backup")])
    second = FallbackChatModel(
        [
            _ok_stream_model(f"primary", provider_id=f"shared"),
            _ok_stream_model(f"backup"),
        ],
        cooldown=CooldownPolicy(base_seconds=30, max_seconds=40),
    )

    await _drain_stream(first)
    assert second.model == f"backup"
    cooldown_clock.value += 30
    assert second.model == f"primary"
    assert first.model == f"backup"

    cooldown_clock.value += 30
    await _drain_stream(first)
    cooldown_clock.value += 39
    assert second.model == f"backup"
    cooldown_clock.value += 1
    assert second.model == f"primary"
    assert first.model == f"backup"


async def test_cooldown_keys_follow_the_wrapped_chain() -> None:
    """Keys preserve provider scope across Retry + TokenRecording wrappers."""
    _limiters.clear()
    primary = FakeModel(f"primary", HttpError(503))
    fallback = _ok_stream_model(f"fallback")
    retry_config = RetryConfig(enabled=False)
    rate_limit_config = RateLimitConfig(
        max_concurrent=1,
        max_qpm=0,
        pause_seconds=1.0,
        jitter_range=0.0,
        acquire_timeout=10.0,
    )
    model = FallbackChatModel(
        [
            RetryChatModel(
                TokenRecordingModelWrapper(provider_id, inner),
                retry_config=retry_config,
                rate_limit_config=rate_limit_config,
            )
            for provider_id, inner in (
                (f"p-prov", primary),
                (f"f-prov", fallback),
            )
        ],
    )
    sink = install_fallback_notice_sink()

    try:
        await _drain_stream(model)
        assert model_cooldown.is_on_cooldown(f"p-prov:primary") is True
        assert model_cooldown.is_on_cooldown(f"f-prov:fallback") is False
        assert sink["events"] == [
            {
                f"type": f"model_fallback",
                f"from_provider_id": f"p-prov",
                f"from_model_id": f"primary",
                f"to_provider_id": f"f-prov",
                f"to_model_id": f"fallback",
                f"reason_kind": f"transient",
            },
        ]

        chunks = await _drain_stream(model)
        assert chunks[-1].content[0]["text"] == f"ok"
        assert (primary.calls, fallback.calls) == (1, 2)
    finally:
        _limiters.clear()


async def test_quota_exceeded_4xx_cools_down_the_primary() -> None:
    primary = FakeModel(
        f"primary",
        HttpError(402, f"insufficient quota"),
        provider_id=f"p-quota",
    )
    fallback = _ok_stream_model(f"fallback", provider_id=f"p-backup")
    model = FallbackChatModel([primary, fallback])

    for _ in range(2):
        chunks = await _drain_stream(model)
        assert chunks[-1].content[0]["text"] == f"ok"

    assert (primary.calls, fallback.calls) == (1, 2)
    assert model_cooldown.is_on_cooldown(f"p-quota:primary") is True


async def test_nested_fallback_chain_manages_its_own_cooldowns() -> None:
    """Nested FallbackChatModel candidates delegate leaf cooldowns inward."""
    memory_model = FakeModel(f"memory", HttpError(503), provider_id=f"mem")
    main_primary = FakeModel(
        f"main-primary",
        HttpError(503),
        provider_id=f"main",
    )
    main_backup = _ok_stream_model(
        f"main-backup",
        f"from-backup",
        provider_id=f"backup",
    )
    outer = FallbackChatModel(
        [memory_model, FallbackChatModel([main_primary, main_backup])],
        fallback_on_any_error=True,
    )
    assert outer._cooldown_keys == (f"mem:memory", None)

    chunks = await _drain_stream(outer)
    assert chunks[-1].content[0]["text"] == f"from-backup"
    assert (memory_model.calls, main_primary.calls, main_backup.calls) == (
        1,
        1,
        1,
    )
    assert model_cooldown.is_on_cooldown(f"mem:memory") is True
    assert model_cooldown.is_on_cooldown(f"main:main-primary") is True

    sink = install_fallback_notice_sink()
    chunks = await _drain_stream(outer)
    assert chunks[-1].content[0]["text"] == f"from-backup"
    assert (memory_model.calls, main_primary.calls, main_backup.calls) == (
        1,
        1,
        2,
    )
    assert sink["events"][0]["reason_kind"] == f"cooldown"
    assert (sink["actual_model"] or {})["model_id"] == f"main-backup"


async def test_nested_fallback_all_cooling_uses_configured_order() -> None:
    """When every leaf in a nested chain is cooling, keep configured order."""
    order: list[str] = []

    class _TracingModel(FakeModel):
        async def __call__(self, *args: Any, **kwargs: Any) -> Any:
            order.append(self.model)
            return await super().__call__(*args, **kwargs)

    memory_model = _TracingModel(f"memory", HttpError(503), provider_id=f"mem")
    main_primary = _TracingModel(
        f"main-primary",
        HttpError(503),
        provider_id=f"main",
    )
    main_backup = _TracingModel(
        f"main-backup",
        HttpError(503),
        provider_id=f"backup",
    )
    outer = FallbackChatModel(
        [memory_model, FallbackChatModel([main_primary, main_backup])],
        fallback_on_any_error=True,
    )
    for key in (f"mem:memory", f"main:main-primary", f"backup:main-backup"):
        model_cooldown.record_model_failure(
            key,
            HttpError(503),
            CooldownPolicy(),
        )

    assert outer._request_plan() == (0, 1)
    sink = install_fallback_notice_sink()
    with pytest.raises(HttpError):
        await outer(messages=[], tools=[])

    assert order == [f"memory", f"main-primary", f"main-backup"]
    assert all(
        event[f"reason_kind"] != f"cooldown" for event in sink[f"events"]
    )


async def test_nested_fallback_all_cooling_moves_behind_ready_sibling() -> None:
    """A nested chain with no ready leaves yields to a healthy sibling."""
    main_primary = FakeModel(
        f"main-primary",
        HttpError(503),
        provider_id=f"main",
    )
    main_backup = FakeModel(
        f"main-backup",
        HttpError(503),
        provider_id=f"backup",
    )
    ready_sibling = _ok_stream_model(
        f"sibling",
        f"from-sibling",
        provider_id=f"sib",
    )
    outer = FallbackChatModel(
        [FallbackChatModel([main_primary, main_backup]), ready_sibling],
    )
    for key in (f"main:main-primary", f"backup:main-backup"):
        model_cooldown.record_model_failure(
            key,
            HttpError(503),
            CooldownPolicy(),
        )

    assert outer._request_plan() == (1, 0)
    chunks = await _drain_stream(outer)
    assert chunks[-1].content[0][f"text"] == f"from-sibling"
    assert (main_primary.calls, main_backup.calls, ready_sibling.calls) == (
        0,
        0,
        1,
    )


async def test_forced_fallback_non_availability_error_does_not_cool() -> None:
    """fallback_on_any_error still avoids cooling request-level errors."""
    memory_model = FakeModel(
        f"memory",
        HttpError(400, f"malformed schema"),
        provider_id=f"mem",
    )
    model = FallbackChatModel(
        [memory_model, _ok_stream_model(f"main", provider_id=f"main")],
        fallback_on_any_error=True,
    )

    chunks = await _drain_stream(model)
    assert chunks[-1].content[0]["text"] == f"ok"
    assert model_cooldown.is_on_cooldown(f"mem:memory") is False


@pytest.mark.parametrize(
    f"streaming",
    [False, True],
    ids=[f"unary", f"stream"],
)
async def test_late_failure_does_not_cool_new_connection(
    streaming: bool,
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def fail_after_update() -> ChatResponse:
        started.set()
        await release.wait()
        raise HttpError(503)

    async def delayed_stream() -> AsyncGenerator[ChatResponse, None]:
        yield await fail_after_update()

    class DelayedPrimary(FakeModel):
        async def __call__(self, *args: Any, **kwargs: Any) -> Any:
            if streaming:
                return delayed_stream()
            return await fail_after_update()

    primary = DelayedPrimary(f"primary", None, provider_id=f"p")
    model = FallbackChatModel([primary, _ok_stream_model(f"backup")])
    inflight = asyncio.create_task(_drain_stream(model))
    await started.wait()
    model_cooldown.clear_provider_cooldowns(f"p")
    release.set()

    chunks = await inflight
    assert chunks[-1].content[0][f"text"] == f"ok"
    assert model_cooldown.is_on_cooldown(f"p:primary") is False

    await _drain_stream(model)
    assert model_cooldown.is_on_cooldown(f"p:primary") is False


@pytest.mark.parametrize(f"filtered", [False, True])
async def test_old_chain_failure_does_not_skip_new_primary(
    filtered: bool,
) -> None:
    old_primary = FakeModel(f"primary", HttpError(503), provider_id=f"p")
    memory = _ok_stream_model(f"memory", provider_id=f"m")
    old = FallbackChatModel([old_primary, _ok_stream_model(f"backup"), memory])

    model_cooldown.clear_provider_cooldowns(f"p")
    if filtered:
        old = old.without_models({(f"m", f"memory")})
        assert isinstance(old, FallbackChatModel)
    new_primary = _ok_stream_model(f"primary", provider_id=f"p")
    new = FallbackChatModel([new_primary, _ok_stream_model(f"backup")])

    await _drain_stream(old)
    await _drain_stream(new)
    assert (old_primary.calls, new_primary.calls) == (1, 1)


async def test_old_chain_success_does_not_clear_new_cooldown() -> None:
    old_primary = _ok_stream_model(f"primary", provider_id=f"p")
    old_backup = FakeModel(f"backup", HttpError(503))
    old = FallbackChatModel([old_primary, old_backup])

    model_cooldown.clear_provider_cooldowns(f"p")
    new_primary = FakeModel(f"primary", HttpError(503), provider_id=f"p")
    new = FallbackChatModel([new_primary, _ok_stream_model(f"backup")])
    await _drain_stream(new)
    assert model_cooldown.is_on_cooldown(f"p:primary") is True

    await _drain_stream(old)
    assert (old_backup.calls, old_primary.calls) == (1, 1)
    assert model_cooldown.is_on_cooldown(f"p:primary") is True


@pytest.mark.parametrize(
    f"ready_error",
    [
        HttpError(400, f"maximum context length exceeded"),
        HttpError(400, f"Range of input length should be [1, 8192]"),
        HttpError(413, f"request entity too large"),
    ],
    ids=[f"context-overflow", f"dashscope-overflow", f"body-overflow"],
)
@pytest.mark.parametrize(
    f"mode",
    [
        f"unary",
        f"stream",
        f"stream-to-unary",
        f"unary-to-stream",
        f"structured",
    ],
)
async def test_cooldown_preserves_ready_recoverable_error_over_cooling_tail(
    ready_error: HttpError,
    mode: str,
) -> None:
    """Cooling tail's transient error must not mask a ready model's error."""
    tail_error = HttpError(503)
    primary_behavior: Any = (
        (lambda: _stream(error=tail_error))
        if mode in {f"stream", f"unary-to-stream"}
        else tail_error
    )
    fallback_behavior: Any = (
        (lambda: _stream(error=ready_error))
        if mode in {f"stream", f"stream-to-unary"}
        else ready_error
    )
    primary = FakeModel(f"primary", primary_behavior, provider_id=f"p-main")
    fallback = FakeModel(
        f"fallback",
        fallback_behavior,
        context_size=8_192,
        provider_id=f"p-small",
    )
    model_cooldown.record_model_failure(
        f"p-main:primary",
        tail_error,
        CooldownPolicy(),
    )
    model = FallbackChatModel([primary, fallback])
    assert model._request_plan() == (1, 0)

    with pytest.raises(HttpError) as exc_info:
        if mode == f"structured":
            await model.generate_structured_output(messages=[], tools=[])
        elif mode == f"unary":
            await model(messages=[], tools=[])
        else:
            await _drain_stream(model)

    assert exc_info.value is ready_error
    assert (primary.calls, fallback.calls) == (1, 1)
    assert model_cooldown.is_on_cooldown(f"p-main:primary") is True
    assert model_cooldown.is_on_cooldown(f"p-small:fallback") is False


async def test_cooldown_keeps_post_output_stream_error_from_cooling_model() -> None:
    """Mid-stream failure after output must not be replaced by prior error."""
    ready_error = HttpError(400, f"maximum context length exceeded")
    mid_stream_error = HttpError(503)
    primary = FakeModel(
        f"primary",
        lambda: _stream(_response(f"partial"), error=mid_stream_error),
        provider_id=f"p-main",
    )
    fallback = FakeModel(f"fallback", ready_error, provider_id=f"p-small")
    model_cooldown.record_model_failure(
        f"p-main:primary",
        HttpError(503),
        CooldownPolicy(),
    )
    model = FallbackChatModel([primary, fallback])

    response = await model(messages=[], tools=[])
    seen: list[ChatResponse] = []
    with pytest.raises(HttpError) as exc_info:
        async for chunk in cast(AsyncGenerator[ChatResponse, None], response):
            seen.append(chunk)

    assert len(seen) == 1
    assert exc_info.value is mid_stream_error


@pytest.mark.parametrize(
    (f"fallback_on_any_error", f"expect_primary"),
    [(False, True), (True, False)],
    ids=[f"default-gate", f"fallback-on-any-error"],
)
async def test_cooldown_matches_configured_primary_gate_on_auth_error(
    fallback_on_any_error: bool,
    expect_primary: bool,
) -> None:
    """Primary error gating matches the configured order when all fail."""
    primary_error = HttpError(401)
    fallback_error = HttpError(400, f"maximum context length exceeded")
    primary = FakeModel(f"primary", primary_error, provider_id=f"p-main")
    fallback = FakeModel(f"fallback", fallback_error, provider_id=f"p-small")
    model_cooldown.record_model_failure(
        f"p-main:primary",
        HttpError(503),
        CooldownPolicy(),
    )
    model = FallbackChatModel(
        [primary, fallback],
        fallback_on_any_error=fallback_on_any_error,
    )

    with pytest.raises(HttpError) as exc_info:
        await model(messages=[], tools=[])

    expected = primary_error if expect_primary else fallback_error
    assert exc_info.value is expected


@pytest.mark.parametrize(
    (f"cooling_keys", f"expected_plan"),
    [
        ((f"p:a", f"p:b"), (2, 0, 1)),
        ((f"p:b",), (0, 2, 1)),
    ],
    ids=[f"first-two-cooling", f"middle-cooling"],
)
async def test_cooldown_three_model_chain_matches_configured_final_error(
    cooling_keys: tuple[str, ...],
    expected_plan: tuple[int, ...],
) -> None:
    """Reordered 3-model chains preserve the last ready model's error."""
    overflow = HttpError(400, f"maximum context length exceeded")
    first = FakeModel(f"a", HttpError(503), provider_id=f"p")
    second = FakeModel(f"b", HttpError(503), provider_id=f"p")
    third = FakeModel(f"c", overflow, provider_id=f"p")
    for key in cooling_keys:
        model_cooldown.record_model_failure(
            key,
            HttpError(503),
            CooldownPolicy(),
        )
    model = FallbackChatModel([first, second, third])
    assert model._request_plan() == expected_plan

    with pytest.raises(HttpError) as exc_info:
        await model(messages=[], tools=[])

    assert exc_info.value is overflow
    assert (first.calls, second.calls, third.calls) == (1, 1, 1)


@pytest.mark.parametrize(
    f"cooldown",
    [_without_cooldown(), None],
    ids=[f"cooldown-off", f"cooldown-on"],
)
@pytest.mark.parametrize(
    f"streaming",
    [False, True],
    ids=[f"unary", f"stream"],
)
async def test_cooldown_allows_overflow_recovery_retry_to_succeed(
    cooldown: CooldownPolicy | None,
    streaming: bool,
) -> None:
    """Cooldown reordering must not block context-overflow recovery retries."""
    primary_error = HttpError(503)
    overflow_error = HttpError(
        400,
        f"Range of input length should be [1, 8192]",
    )

    class _WindowedBackup(FakeModel):
        async def __call__(self, *args: Any, **kwargs: Any) -> Any:
            self.calls += 1
            if len(kwargs.get(f"messages", [])) > 1:
                if streaming:
                    return _stream(error=overflow_error)
                raise overflow_error
            if streaming:
                return _stream(_response(f"recovered"))
            return _response(f"recovered")

    primary = FakeModel(
        f"primary",
        (lambda: _stream(error=primary_error)) if streaming else primary_error,
        context_size=128_000,
        provider_id=f"p-main",
    )
    backup = _WindowedBackup(
        f"backup",
        None,
        context_size=8_192,
        provider_id=f"p-small",
    )
    model = FallbackChatModel([primary, backup], cooldown=cooldown)

    async def invoke(messages: list[str]) -> ChatResponse:
        result = await model(messages=messages, tools=[])
        if streaming:
            chunks = [
                chunk
                async for chunk in cast(
                    AsyncGenerator[ChatResponse, None],
                    result,
                )
            ]
            return chunks[-1]
        return cast(ChatResponse, result)

    # First turn falls back to backup and cools primary when cooldown is on.
    first = await invoke([f"short"])
    assert first.content[0][f"text"] == f"recovered"

    # Second turn overflows backup; overflow recovery compacts and retries.
    compacted = 0

    async def recover(exc: Exception) -> Any:
        nonlocal compacted
        if not QwenPawAgent._is_context_overflow_error(exc):
            raise exc
        compacted += 1
        return await model(messages=[f"compacted"], tools=[])

    recovered = await call_with_overflow_recovery(
        model,
        recover,
        messages=[f"turn-1", f"turn-2"],
        tools=[],
    )
    if streaming:
        chunks = [
            chunk
            async for chunk in cast(
                AsyncGenerator[ChatResponse, None],
                recovered,
            )
        ]
        final = chunks[-1]
    else:
        final = cast(ChatResponse, recovered)

    assert compacted == 1
    assert final.content[0][f"text"] == f"recovered"


@pytest.mark.parametrize(
    f"mode",
    [f"stream", f"unary", f"structured"],
)
async def test_earlier_inflight_success_does_not_clear_newer_cooldown(
    cooldown_clock,
    mode: str,
) -> None:
    """An earlier in-flight call finishing must not clear a newer cooldown."""
    _ = cooldown_clock
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_stream() -> AsyncGenerator[ChatResponse, None]:
        yield ChatResponse(
            content=[{f"type": f"text", f"text": f"part-1"}],
            is_last=False,
        )
        started.set()
        await release.wait()
        yield _response(f"primary-ok")

    async def slow_unary() -> ChatResponse | StructuredResponse:
        started.set()
        await release.wait()
        if mode == f"structured":
            return StructuredResponse(content={f"answer": f"primary-ok"})
        return _response(f"primary-ok")

    class _ConcurrentPrimary(FakeModel):
        async def __call__(self, *args: Any, **kwargs: Any) -> Any:
            self.calls += 1
            if self.calls == 1:
                return (
                    slow_stream() if mode == f"stream" else await slow_unary()
                )
            raise HttpError(429)

    primary = _ConcurrentPrimary(f"primary", None, provider_id=f"p")
    backup = FakeModel(
        f"backup",
        (
            (lambda: StructuredResponse(content={f"answer": f"backup-ok"}))
            if mode == f"structured"
            else (lambda: _stream(_response(f"backup-ok")))
            if mode == f"stream"
            else (lambda: _response(f"backup-ok"))
        ),
        provider_id=f"p",
    )
    model = FallbackChatModel([primary, backup])

    async def invoke() -> str:
        if mode == f"structured":
            resp = await model.generate_structured_output(
                messages=[],
                tools=[],
            )
            return resp.content[f"answer"]
        if mode == f"stream":
            chunks = await _drain_stream(model)
            return chunks[-1].content[0][f"text"]
        resp = await model(messages=[], tools=[])
        return resp.content[0][f"text"]

    # Request A begins serving on primary.
    request_a = asyncio.create_task(invoke())
    await started.wait()

    # Request B hits 429 on primary, cools it for 60s, and falls back.
    assert await invoke() == f"backup-ok"
    assert model_cooldown.is_on_cooldown(f"p:primary") is True
    assert model_cooldown.cooldown_remaining(f"p:primary") == 60.0

    # Request A finishes cleanly; it must not erase Request B's fresher cooldown.
    release.set()
    assert await request_a == f"primary-ok"
    assert model_cooldown.is_on_cooldown(f"p:primary") is True
    assert model_cooldown.cooldown_remaining(f"p:primary") == 60.0

    # Request C skips primary and goes straight to backup.
    assert await invoke() == f"backup-ok"
    assert (primary.calls, backup.calls) == (2, 2)


async def test_post_failure_last_resort_success_clears_earlier_cooldown(
    cooldown_clock,
) -> None:
    """A request started after a failure still clears that older cooldown."""
    _ = cooldown_clock
    primary_should_fail = True
    backup_should_fail = False

    class _SwitchableModel(FakeModel):
        def __init__(self, name: str, should_fail: Any) -> None:
            super().__init__(name, None, provider_id=f"p")
            self._should_fail = should_fail

        async def __call__(self, *args: Any, **kwargs: Any) -> Any:
            self.calls += 1
            if self._should_fail():
                return _stream(error=HttpError(503))
            return _stream(_response(f"{self.model}-ok"))

    primary = _SwitchableModel(f"primary", lambda: primary_should_fail)
    backup = _SwitchableModel(f"backup", lambda: backup_should_fail)
    model = FallbackChatModel([primary, backup])

    # Request 1 cools primary.
    chunks = await _drain_stream(model)
    assert chunks[-1].content[0][f"text"] == f"backup-ok"
    assert model_cooldown.is_on_cooldown(f"p:primary") is True

    # Request 2 starts after the failure; backup fails and primary recovers.
    primary_should_fail = False
    backup_should_fail = True
    chunks = await _drain_stream(model)
    assert chunks[-1].content[0][f"text"] == f"primary-ok"
    assert model_cooldown.is_on_cooldown(f"p:primary") is False
    assert model_cooldown.is_on_cooldown(f"p:backup") is True


async def test_fallback_stream_success_does_not_clear_newer_backup_cooldown(
    cooldown_clock,
) -> None:
    """A stream started via _start_fallback also protects newer cooldowns."""
    _ = cooldown_clock
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_backup_stream() -> AsyncGenerator[ChatResponse, None]:
        yield ChatResponse(
            content=[{f"type": f"text", f"text": f"part-1"}],
            is_last=False,
        )
        started.set()
        await release.wait()
        yield _response(f"backup-ok")

    class _ConcurrentBackup(FakeModel):
        async def __call__(self, *args: Any, **kwargs: Any) -> Any:
            self.calls += 1
            if self.calls == 1:
                return slow_backup_stream()
            raise HttpError(429)

    primary = FakeModel(
        f"primary",
        lambda: _stream(error=HttpError(503)),
        provider_id=f"p",
    )
    backup = _ConcurrentBackup(f"backup", None, provider_id=f"p")
    third = _ok_stream_model(f"third", f"third-ok", provider_id=f"p")
    model = FallbackChatModel([primary, backup, third])

    # Request A fails on primary (pre-stream), falls back via _start_fallback
    # to backup, and begins streaming.
    request_a = asyncio.create_task(_drain_stream(model))
    await started.wait()

    # Request B starts on backup (primary is cooling), gets 429, cools backup,
    # and succeeds on third.
    chunks_b = await _drain_stream(model)
    assert chunks_b[-1].content[0][f"text"] == f"third-ok"
    assert model_cooldown.is_on_cooldown(f"p:backup") is True

    # Request A finishes its backup stream; backup's fresher cooldown remains.
    release.set()
    chunks_a = await request_a
    assert chunks_a[-1].content[0][f"text"] == f"backup-ok"
    assert model_cooldown.is_on_cooldown(f"p:backup") is True


@pytest.mark.parametrize(
    f"mode",
    [f"unary", f"stream", f"stream-fallback", f"structured"],
)
async def test_last_candidate_availability_failure_enters_cooldown(
    cooldown_clock,
    mode: str,
) -> None:
    """Exhausting a chain still cools the failing terminal candidate."""
    _ = cooldown_clock
    first_behavior: Any = (
        (lambda: _stream(error=HttpError(503)))
        if mode in {f"stream", f"stream-fallback"}
        else HttpError(503)
    )
    second_behavior: Any = (
        (lambda: _stream(error=HttpError(429)))
        if mode == f"stream"
        else HttpError(429)
    )
    model_a = FakeModel(f"a", first_behavior, provider_id=f"p")
    model_b = FakeModel(f"b", second_behavior, provider_id=f"p")
    chain_ab = FallbackChatModel([model_a, model_b])

    with pytest.raises(HttpError) as exc_info:
        if mode == f"structured":
            await chain_ab.generate_structured_output(messages=[], tools=[])
        elif mode == f"unary":
            await chain_ab(messages=[], tools=[])
        else:
            await _drain_stream(chain_ab)

    assert exc_info.value.status_code == 429
    assert model_cooldown.is_on_cooldown(f"p:a") is True
    assert model_cooldown.is_on_cooldown(f"p:b") is True
    # Both candidates are cooling, so A -> B restores configured primary order.
    assert chain_ab._request_plan() == (0, 1)

    # Another chain B -> C immediately skips the cooling B and serves from C.
    other_b = FakeModel(f"b", HttpError(429), provider_id=f"p")
    model_c = (
        FakeModel(
            f"c",
            lambda: StructuredResponse(content={f"answer": f"c-ok"}),
            provider_id=f"p",
        )
        if mode == f"structured"
        else _ok_stream_model(f"c", f"c-ok", provider_id=f"p")
        if mode in {f"stream", f"stream-fallback"}
        else FakeModel(f"c", lambda: _response(f"c-ok"), provider_id=f"p")
    )
    chain_bc = FallbackChatModel([other_b, model_c])
    if mode == f"structured":
        result = await chain_bc.generate_structured_output(
            messages=[],
            tools=[],
        )
        assert result.content[f"answer"] == f"c-ok"
    elif mode == f"unary":
        result = await chain_bc(messages=[], tools=[])
        assert result.content[0][f"text"] == f"c-ok"
    else:
        chunks = await _drain_stream(chain_bc)
        assert chunks[-1].content[0][f"text"] == f"c-ok"
    assert (other_b.calls, model_c.calls) == (0, 1)


async def test_primary_auth_failure_does_not_cool_or_bypass_next_request() -> None:
    """Primary 401 must not enter cooldown and skip primary on the next hop."""
    primary = FakeModel(f"a", HttpError(401), provider_id=f"p")
    backup = _ok_stream_model(f"b", f"b-ok", provider_id=f"p")
    model = FallbackChatModel([primary, backup])

    for _ in range(2):
        with pytest.raises(HttpError) as exc_info:
            await model(messages=[], tools=[])
        assert exc_info.value.status_code == 401

    assert (primary.calls, backup.calls) == (2, 0)
    assert model_cooldown.is_on_cooldown(f"p:a") is False


async def test_secondary_auth_failure_does_not_bypass_other_chain_primary() -> None:
    """A 401 on a secondary candidate must not cool another chain's primary."""
    chain_a = FallbackChatModel(
        [
            FakeModel(f"m1", HttpError(429), provider_id=f"p"),
            FakeModel(f"m2", HttpError(401), provider_id=f"p"),
            _ok_stream_model(f"m3", f"m3-ok", provider_id=f"p"),
        ],
    )
    chunks = await _drain_stream(chain_a)
    assert chunks[-1].content[0][f"text"] == f"m3-ok"
    assert model_cooldown.is_on_cooldown(f"p:m1") is True
    assert model_cooldown.is_on_cooldown(f"p:m2") is False

    # Agent B has M2 as its configured primary: M2's 401 must still raise
    # rather than silently skipping to M3 via shared cooldown.
    primary_m2 = FakeModel(f"m2", HttpError(401), provider_id=f"p")
    backup_m3 = _ok_stream_model(f"m3", f"m3-ok", provider_id=f"p")
    chain_b = FallbackChatModel([primary_m2, backup_m3])
    with pytest.raises(HttpError) as exc_info:
        await chain_b(messages=[], tools=[])
    assert exc_info.value.status_code == 401
    assert (primary_m2.calls, backup_m3.calls) == (1, 0)


async def test_zero_base_cooldown_does_not_mutate_shared_cooldown_state() -> None:
    """A zero-second policy neither writes nor clears shared cooldowns."""
    zero_policy = CooldownPolicy(base_seconds=0.0)
    agent_a_primary = FakeModel(f"primary", HttpError(503), provider_id=f"p")
    agent_a = FallbackChatModel(
        [agent_a_primary, _ok_stream_model(f"backup", provider_id=f"p")],
        cooldown=zero_policy,
    )
    agent_b_primary = FakeModel(f"primary", HttpError(503), provider_id=f"p")
    agent_b = FallbackChatModel(
        [agent_b_primary, _ok_stream_model(f"backup", provider_id=f"p")],
    )

    # Agent A fails with 0s cooldown: Agent B's 60s policy must not see it.
    await _drain_stream(agent_a)
    assert model_cooldown.is_on_cooldown(f"p:primary", CooldownPolicy()) is (
        False
    )
    assert agent_b._request_plan() == (0, 1)

    # Agent B cools p:primary; Agent A succeeding later must not clear it.
    await _drain_stream(agent_b)
    assert model_cooldown.is_on_cooldown(f"p:primary", CooldownPolicy()) is (
        True
    )
    agent_a_primary.behavior = lambda: _stream(_response(f"primary-ok"))
    await _drain_stream(agent_a)
    assert model_cooldown.is_on_cooldown(f"p:primary", CooldownPolicy()) is (
        True
    )


async def test_concurrent_requests_keep_fallback_state_isolated() -> None:
    primary = FakeModel(
        "primary",
        lambda: _stream(error=HttpError(503)),
    )
    fallback = FakeModel("fallback", lambda: _stream(_response("ok")))
    model = FallbackChatModel(
        [primary, fallback],
        cooldown=_without_cooldown(),
    )

    async def consume() -> list[ChatResponse]:
        response = await model(messages=[], tools=[])
        return [chunk async for chunk in response]

    results = await asyncio.gather(consume(), consume())

    assert [result[-1].content[0]["text"] for result in results] == [
        "ok",
        "ok",
    ]
    assert primary.calls == 2
    assert fallback.calls == 2


async def test_concurrent_requests_keep_active_metadata_isolated() -> None:
    first_release = asyncio.Event()
    second_release = asyncio.Event()
    call_count = 0

    async def primary_stream():
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            await first_release.wait()
            raise HttpError(503)
        await second_release.wait()
        yield _response("primary-ok")

    primary = FakeModel(
        "primary",
        primary_stream,
        context_size=128_000,
        provider_id="primary-provider",
    )
    fallback = FakeModel(
        "fallback",
        lambda: _stream(_response("fallback-ok")),
        context_size=1_000_000,
        provider_id="fallback-provider",
    )
    model = FallbackChatModel(
        [primary, fallback],
        cooldown=_without_cooldown(),
    )

    async def consume_first():
        response = await model(messages=[], tools=[])
        first_release.set()
        chunks = []
        during = []
        async for chunk in response:
            chunks.append(chunk)
            during.append((model.model_key, model.context_size))
        return chunks[-1], during[-1]

    async def consume_second():
        response = await model(messages=[], tools=[])
        second_release.set()
        chunks = []
        during = []
        async for chunk in response:
            chunks.append(chunk)
            during.append((model.model_key, model.context_size))
        return chunks[-1], during[-1]

    first, second = await asyncio.gather(consume_first(), consume_second())

    # While each stream is live, the tasks see their own serving model.
    # The window is reported capped at the primary's, since the budget the
    # next request runs under has to fit the primary too.
    assert first[1] == ("fallback", 128_000)
    assert second[1] == ("primary", 128_000)
    # After both requests settle, identity is back on the primary
    # (cooldown is off, so the primary is unambiguously next in line).
    assert model.model_key == "primary"
    assert model.context_size == 128_000
    assert first[0].metadata["qwenpaw_actual_model"] == {
        "provider_id": "fallback-provider",
        "model_id": "fallback",
        "context_size": 1_000_000,
    }
    assert second[0].metadata["qwenpaw_actual_model"] == {
        "provider_id": "primary-provider",
        "model_id": "primary",
        "context_size": 128_000,
    }


async def test_usage_and_model_key_follow_actual_fallback(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "qwenpaw.app.agent_context.get_current_session_id",
        lambda: "fallback-session",
    )
    primary = FakeModel("primary", HttpError(503))
    fallback = FakeModel(
        "fallback",
        lambda: _stream(
            ChatResponse(
                content=[{"type": "text", "text": "ok"}],
                is_last=True,
                usage=ChatUsage(
                    input_tokens=7,
                    output_tokens=3,
                    time=0.1,
                ),
            ),
        ),
    )
    wrapped_primary = TokenRecordingModelWrapper("primary-provider", primary)
    wrapped_fallback = TokenRecordingModelWrapper(
        "fallback-provider",
        fallback,
    )
    model = FallbackChatModel(
        [wrapped_primary, wrapped_fallback],
        cooldown=_without_cooldown(),
    )

    primary_slot = ModelSlotConfig(
        provider_id="primary-provider",
        model="primary",
    )
    fallback_slot = ModelSlotConfig(
        provider_id="fallback-provider",
        model="fallback",
    )
    with runtime_model_context(model):
        assert current_model_slot() == primary_slot
        response = await model(messages=[], tools=[])
        assert model.model_key == "fallback-provider:fallback"
        async for chunk in response:
            assert current_model_slot() == fallback_slot
            assert chunk.metadata["qwenpaw_actual_model"]["provider_id"] == (
                fallback_slot.provider_id
            )
        assert current_model_slot() == primary_slot
    usage = TokenRecordingModelWrapper.pop_usage_for_session(
        "fallback-session",
    )

    # Usage is attributed per slot by TokenRecordingModelWrapper; the
    # wrapper's own identity resets to the primary once the stream ends
    # (cooldown is off, so the primary is unambiguously next in line).
    assert model.model_key == "primary-provider:primary"
    assert usage is not None
    assert usage["provider_id"] == "fallback-provider"
    assert usage["model_name"] == "fallback"


async def test_structured_output_reports_multi_hop_fallback() -> None:
    primary = FakeModel(
        "primary",
        HttpError(503),
        provider_id="primary-provider",
    )
    first_fallback = FakeModel(
        "first-fallback",
        HttpError(429),
        provider_id="first-provider",
    )
    final_fallback = FakeModel(
        "final-fallback",
        lambda: StructuredResponse(content={"answer": "ok"}),
        context_size=1_000_000,
        provider_id="final-provider",
    )
    model = FallbackChatModel(
        [primary, first_fallback, final_fallback],
        cooldown=_without_cooldown(),
    )

    response = await model.generate_structured_output(messages=[], tools=[])

    assert response.content == {"answer": "ok"}
    assert response.metadata["qwenpaw_model_fallbacks"] == [
        {
            "type": "model_fallback",
            "from_provider_id": "primary-provider",
            "from_model_id": "primary",
            "to_provider_id": "first-provider",
            "to_model_id": "first-fallback",
            "reason_kind": "transient",
        },
        {
            "type": "model_fallback",
            "from_provider_id": "first-provider",
            "from_model_id": "first-fallback",
            "to_provider_id": "final-provider",
            "to_model_id": "final-fallback",
            "reason_kind": "rate_limited",
        },
    ]
    assert response.metadata["qwenpaw_actual_model"] == {
        "provider_id": "final-provider",
        "model_id": "final-fallback",
        "context_size": 1_000_000,
    }
    assert model.model == "primary"
    assert model.context_size == 32_768


async def test_structured_output_rejects_ineligible_failure() -> None:
    primary = FakeModel("primary", HttpError(401))
    fallback = FakeModel(
        "fallback",
        lambda: StructuredResponse(content={"unused": True}),
    )
    model = FallbackChatModel([primary, fallback])

    with pytest.raises(HttpError):
        await model.generate_structured_output(messages=[], tools=[])

    assert fallback.calls == 0


async def test_concurrent_structured_fallback_events_are_isolated() -> None:
    primary = FakeModel("primary", HttpError(503))
    fallback = FakeModel(
        "fallback",
        lambda: StructuredResponse(content={"answer": "ok"}),
    )
    model = FallbackChatModel([primary, fallback])

    responses = await asyncio.gather(
        model.generate_structured_output(messages=[], tools=[]),
        model.generate_structured_output(messages=[], tools=[]),
    )

    assert all(
        len(response.metadata["qwenpaw_model_fallbacks"]) == 1
        for response in responses
    )
    assert responses[0].metadata is not responses[1].metadata


async def test_broken_candidate_does_not_block_rest_of_chain() -> None:
    """A revoked-key candidate must not mask healthy models behind it."""
    primary = FakeModel("primary", HttpError(429))
    revoked = FakeModel("revoked", HttpError(401))
    healthy = FakeModel("healthy", lambda: _response("ok"))
    model = FallbackChatModel([primary, revoked, healthy])

    response = await model()

    assert revoked.calls == 1
    assert healthy.calls == 1
    events = response.metadata["qwenpaw_model_fallbacks"]
    assert [event["to_model_id"] for event in events] == [
        "revoked",
        "healthy",
    ]
    actual = response.metadata["qwenpaw_actual_model"]
    assert actual["model_id"] == "healthy"


async def test_structured_output_skips_broken_candidate() -> None:
    primary = FakeModel("primary", HttpError(503))
    revoked = FakeModel("revoked", HttpError(401))
    healthy = FakeModel(
        "healthy",
        lambda: StructuredResponse(content={"answer": "ok"}),
    )
    model = FallbackChatModel([primary, revoked, healthy])

    response = await model.generate_structured_output(messages=[], tools=[])

    assert healthy.calls == 1
    events = response.metadata["qwenpaw_model_fallbacks"]
    assert len(events) == 2


async def test_fallback_sink_records_events_and_actual_model() -> None:
    """The reply loop reads fallback data from the request sink."""
    sink = install_fallback_notice_sink()
    primary = FakeModel("primary", HttpError(429))
    fallback = FakeModel("fallback", lambda: _response("ok"))
    model = FallbackChatModel([primary, fallback])

    await model()

    assert len(sink["events"]) == 1
    assert sink["events"][0]["type"] == "model_fallback"
    assert sink["events"][0]["to_model_id"] == "fallback"
    assert (sink["actual_model"] or {})["model_id"] == "fallback"


async def test_active_model_resets_after_streamed_fallback() -> None:
    """The last-served fallback must not leak past the stream's end."""
    primary = FakeModel(
        "primary",
        HttpError(503),
        context_size=32_768,
    )
    fallback = FakeModel(
        "fallback",
        lambda: _stream(_response("ok")),
        context_size=262_144,
    )
    model = FallbackChatModel(
        [primary, fallback],
        cooldown=_without_cooldown(),
    )

    response = await model(messages=[], tools=[])
    during: list[tuple[str, int]] = []
    async for _chunk in cast(AsyncGenerator[ChatResponse, None], response):
        during.append((model.model, model.context_size))

    # While the fallback serves the stream, identity follows it.  Its
    # window is reported capped at the primary's, because the budget the
    # next request will run under must fit the primary too.
    assert during == [("fallback", 32_768)]
    # ... and once the stream settles it resets to the primary, which
    # the next request tries first (compaction must budget for it).
    assert model.model == "primary"
    assert model.context_size == 32_768
    assert model.model_key == "primary"


async def test_active_model_resets_when_all_models_fail() -> None:
    primary = FakeModel("primary", HttpError(503), context_size=32_768)
    fallback = FakeModel("fallback", HttpError(503), context_size=262_144)
    model = FallbackChatModel(
        [primary, fallback],
        cooldown=_without_cooldown(),
    )

    with pytest.raises(HttpError):
        await model(messages=[], tools=[])

    assert model.model == "primary"
    assert model.context_size == 32_768


async def test_active_model_resets_after_structured_fallback() -> None:
    primary = FakeModel("primary", HttpError(429), context_size=32_768)
    fallback = FakeModel(
        "fallback",
        lambda: StructuredResponse(content={"answer": "ok"}),
        context_size=262_144,
    )
    model = FallbackChatModel(
        [primary, fallback],
        cooldown=_without_cooldown(),
    )

    await model.generate_structured_output(messages=[], tools=[])

    assert model.model == "primary"
    assert model.context_size == 32_768


async def test_late_close_of_abandoned_stream_keeps_primary_active() -> None:
    """Out-of-order token resets must not reinstate the leaked model.

    Scenario: request 1's stream is abandoned without closing (token
    still owned by the suspended generator), request 2 starts in the
    same task, the abandoned stream is closed mid-request-2, and
    request 2 then finishes.  CPython restores an outdated token's
    snapshot silently, so without the invariant enforcement request 2's
    reset would reinstate request 1's leaked fallback model.
    """
    primary = FakeModel("primary", HttpError(503), context_size=32_768)
    fallback = FakeModel(
        "fallback",
        lambda: _stream(_response("one"), _response("two")),
        context_size=262_144,
    )
    model = FallbackChatModel(
        [primary, fallback],
        cooldown=_without_cooldown(),
    )

    stream1 = await model(messages=[], tools=[])
    first = await stream1.__anext__()
    assert first.content[0]["text"] == "one"

    primary.behavior = lambda: _stream(_response("ok"))
    stream2 = await model(messages=[], tools=[])
    await stream1.aclose()
    _ = [chunk async for chunk in stream2]

    assert model.model == "primary"
    assert model.context_size == 32_768


def test_fallback_wrapper_exposes_active_model_formatter() -> None:
    """AgentScope can inspect media support on the outermost model.

    ``ChatModelBase`` declares no formatter, so an unforwarded attribute
    lookup raises instead of degrading to a default instance.
    """
    primary = FakeModel("primary", lambda: _response("ok"))
    fallback = FakeModel("fallback", lambda: _response("ok"))
    primary_formatter = _FakeFormatter(["image/*"])
    fallback_formatter = _FakeFormatter([])
    primary.formatter = primary_formatter
    fallback.formatter = fallback_formatter
    model = FallbackChatModel([primary, fallback])

    assert model.formatter is primary_formatter
    assert model.formatter.supported_input_media_types == ["image/*"]

    # Identity follows the model serving the request, so a fallback that
    # supports different media reports its own capabilities.
    model._activate_model(fallback)  # pylint: disable=protected-access
    assert model.formatter is fallback_formatter


@pytest.mark.parametrize(f"proactive", [False, True])
async def test_builder_preserves_fallback_formatter_during_cooldown(
    monkeypatch,
    proactive,
) -> None:
    primary = _ok_stream_model(f"primary", provider_id=f"openai")
    primary.formatter = _CappingOpenAIFormatter()
    fallback = _ok_stream_model(f"backup", provider_id=f"anthropic")
    fallback_formatter = _CappingAnthropicFormatter()
    fallback.formatter = fallback_formatter
    model_cooldown.record_model_failure(
        f"openai:primary",
        HttpError(503),
        CooldownPolicy(),
    )
    chain = FallbackChatModel([primary, fallback])
    monkeypatch.setattr(
        model_factory,
        f"create_model_and_formatter",
        lambda **kwargs: (chain, primary.formatter),
    )

    config = SimpleNamespace(id=f"agent")
    if proactive:
        monkeypatch.setattr(
            proactive_responder,
            f"load_agent_config",
            lambda _: config,
        )
        monkeypatch.setattr(
            prompt,
            f"get_active_model_supports_multimodal",
            lambda: False,
        )
        agent = await proactive_responder._initialize_single_proactive_agent()
        model = agent.model
    else:
        model, _ = AgentBuilder().build_model(config)

    assert model.model == f"backup"
    assert model.formatter is fallback_formatter


@pytest.mark.parametrize(
    (f"primary", f"backup"),
    [(f"text", f"vision"), (f"vision", f"text")],
)
async def test_proactive_screenshot_follows_cooldown(
    monkeypatch,
    primary,
    backup,
):
    models = [
        TokenRecordingModelWrapper(f"unit", _ok_stream_model(name))
        for name in (primary, backup)
    ]
    chain = FallbackChatModel(models)
    model_cooldown.record_model_failure(
        models[0].model_key,
        HttpError(503),
        CooldownPolicy(),
    )
    infos = [
        ModelInfo(id=f"text", name=f"Text", supports_multimodal=False),
        ModelInfo(id=f"vision", name=f"Vision", supports_image=True),
    ]
    provider = SimpleNamespace(all_models=lambda: infos)
    monkeypatch.setattr(
        model_factory.ProviderManager,
        f"get_instance",
        lambda: SimpleNamespace(get_provider=lambda _: provider),
    )
    monkeypatch.setattr(
        model_factory,
        f"create_model_and_formatter",
        lambda **kwargs: (chain, None),
    )
    monkeypatch.setattr(
        proactive_responder,
        f"load_agent_config",
        lambda _: SimpleNamespace(id=f"agent"),
    )

    with runtime_model_context(models[0]):
        agent = await proactive_responder._initialize_single_proactive_agent()

    assert agent.model.model == backup
    screenshot = await agent.toolkit.get_tool(f"desktop_screenshot")
    assert (screenshot is not None) == (backup == f"vision")


def test_factory_metadata_follows_cooldown(monkeypatch, cooldown_clock):
    """The name and image capability follow the planned start model."""
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        active_model=ModelSlotConfig(provider_id=f"unit", model=f"text"),
        fallback_models=[
            ModelSlotConfig(provider_id=f"unit", model=f"vision"),
        ],
        fallback_policy=FallbackPolicyConfig(enabled=True),
    )
    infos = {
        f"text": ModelInfo(id=f"text", name=f"Text", supports_image=False),
        f"vision": ModelInfo(
            id=f"vision",
            name=f"Vision",
            supports_image=True,
        ),
    }
    provider = SimpleNamespace(
        id=f"unit",
        enabled=True,
        get_model_info=infos.get,
        resolve_model_info=infos.get,
        get_context_size=lambda _: 32_768,
    )
    monkeypatch.setattr(
        model_factory.ProviderManager,
        f"get_instance",
        lambda: SimpleNamespace(get_provider=lambda _: provider),
    )
    monkeypatch.setattr(
        model_factory,
        f"_create_provider_model",
        lambda _, name, **kw: FormattingFakeModel(
            name,
            None,
            _CappingOpenAIFormatter(),
        ),
    )
    model_cooldown.record_model_failure(
        f"unit:text",
        HttpError(503),
        CooldownPolicy(),
    )

    model, _ = model_factory.create_model_and_formatter(
        agent_id=config.id,
        agent_config=config,
    )
    assert model.model_key == f"unit:vision"
    assert model.display_name == f"Vision"
    assert model.resolved_model_info.supports_image is True

    cooldown_clock.value += 61.0
    assert model.model_key == f"unit:text"
    assert model.display_name == f"Text"
    assert model.resolved_model_info.supports_image is False


def test_fallback_formatter_assignment_reaches_provider_model() -> None:
    """Installing a formatter traverses Retry and Token wrappers."""
    provider_model = FakeModel("primary", lambda: _response("ok"))
    provider_model.formatter = _FakeFormatter([])
    wrapped = RetryChatModel(
        TokenRecordingModelWrapper(provider_id="unit", model=provider_model),
        retry_config=RetryConfig(enabled=False),
    )
    fallback = FakeModel("fallback", lambda: _response("ok"))
    fallback.formatter = _FakeFormatter([])
    model = FallbackChatModel([wrapped, fallback])

    replacement = _FakeFormatter(["video/*"])
    model.formatter = replacement

    assert provider_model.formatter is replacement
    assert model.formatter is replacement
    # The idle fallback keeps its own formatter until it serves a request.
    assert fallback.formatter is not replacement


def _wrapped_formatting_model(
    model: FormattingFakeModel,
    provider_id: str,
) -> RetryChatModel:
    """Build the same provider wrapper chain used by model_factory."""
    return RetryChatModel(
        TokenRecordingModelWrapper(provider_id, model),
        retry_config=RetryConfig(enabled=False),
    )


async def test_fallback_propagates_thinking_omissions() -> None:
    """Every OpenAI-compatible fallback formats with the same omissions."""
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    primary = FormattingFakeModel(
        "primary",
        HttpError(503),
        formatter_class(relay_reasoning_content=True),
    )
    fallback = FormattingFakeModel(
        "fallback",
        lambda: _response("ok"),
        formatter_class(relay_reasoning_content=True),
    )
    model = FallbackChatModel(
        [
            _wrapped_formatting_model(primary, "primary-provider"),
            _wrapped_formatting_model(fallback, "fallback-provider"),
        ],
    )
    thought = ThinkingBlock(thinking="already consumed")
    messages = [
        Msg(
            name="assistant",
            role="assistant",
            content=[thought, TextBlock(text="continue")],
        ),
    ]

    assert model.set_thinking_omit_ids({thought.id}) is True
    response = await model(messages=messages, tools=[])

    assert response.content[0]["text"] == "ok"
    assert "reasoning_content" not in primary.formatted_messages[0]
    assert "reasoning_content" not in fallback.formatted_messages[0]


async def test_deepseek_fallback_preserves_exact_reasoning() -> None:
    """Omission capability follows the actual serving fallback provider."""
    primary_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        provider_id="openai-compatible",
    )
    deepseek_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        provider_id="deepseek",
        model_id="deepseek-reasoner",
    )
    primary = FormattingFakeModel(
        "primary",
        HttpError(503),
        primary_class(relay_reasoning_content=True),
    )
    fallback = FormattingFakeModel(
        "deepseek-reasoner",
        lambda: _response("ok"),
        deepseek_class(relay_reasoning_content=True),
    )
    model = FallbackChatModel(
        [
            _wrapped_formatting_model(primary, "primary-provider"),
            _wrapped_formatting_model(fallback, "deepseek"),
        ],
    )
    thought = ThinkingBlock(thinking="must be replayed to DeepSeek")
    messages = [
        Msg(
            name="assistant",
            role="assistant",
            content=[
                thought,
                ToolCallBlock(id="call_1", name="tool", input="{}"),
                ToolResultBlock(
                    id="call_1",
                    name="tool",
                    output=[TextBlock(text="result")],
                    state=ToolResultState.SUCCESS,
                ),
                TextBlock(text="done"),
            ],
        ),
    ]

    assert model.set_thinking_omit_ids({thought.id}) is True
    await model(
        messages=messages,
        tools=[{"type": "function", "function": {"name": "tool"}}],
    )

    primary_assistants = [
        item
        for item in primary.formatted_messages
        if item.get("role") == "assistant"
    ]
    fallback_assistants = [
        item
        for item in fallback.formatted_messages
        if item.get("role") == "assistant"
    ]
    assert "reasoning_content" not in primary_assistants[0]
    assert fallback_assistants[0]["reasoning_content"] == (
        "must be replayed to DeepSeek"
    )
    assert fallback.formatter._qwenpaw_omit_thinking_ids == set()


async def test_anthropic_fallback_preserves_native_thinking() -> None:
    """An Anthropic fallback keeps signed thinking despite outer omissions."""
    if model_factory.AnthropicChatFormatter is None:
        pytest.skip("AnthropicChatFormatter not available")
    openai_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    anthropic_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
    )
    primary = FormattingFakeModel(
        "primary",
        HttpError(503),
        openai_class(relay_reasoning_content=True),
    )
    fallback = FormattingFakeModel(
        "fallback",
        lambda: _response("ok"),
        anthropic_class(),
    )
    model = FallbackChatModel(
        [
            _wrapped_formatting_model(primary, "primary-provider"),
            _wrapped_formatting_model(fallback, "anthropic"),
        ],
    )
    thought = ThinkingBlock(
        thinking="signed native reasoning",
        signature="signature-abc",
    )
    messages = [
        Msg(
            name="assistant",
            role="assistant",
            content=[thought, TextBlock(text="continue")],
        ),
    ]

    assert model.set_thinking_omit_ids({thought.id}) is True
    await model(messages=messages, tools=[])

    native_thinking = fallback.formatted_messages[0]["content"][0]
    assert native_thinking == {
        "type": "thinking",
        "thinking": "signed native reasoning",
        "signature": "signature-abc",
    }


async def test_bound_candidate_cooldown_epoch_ignores_later_provider_bump(
    cooldown_clock,
) -> None:
    """Candidates keep the provider epoch captured before chain assembly."""
    _ = cooldown_clock
    stamp_before = model_cooldown.provider_cooldown_stamp(f"p")
    model_cooldown.clear_provider_cooldowns(f"p")
    stamp_after = model_cooldown.provider_cooldown_stamp(f"p")

    old_primary = FakeModel(f"primary", HttpError(503), provider_id=f"p")
    old_primary._cooldown_epoch = stamp_before
    old_backup = FakeModel(
        f"backup",
        lambda: _response(f"backup-ok"),
        provider_id=f"b",
    )
    old_chain = FallbackChatModel([old_primary, old_backup])

    new_primary = FakeModel(f"primary", HttpError(503), provider_id=f"p")
    new_primary._cooldown_epoch = stamp_after
    new_backup = FakeModel(
        f"backup",
        lambda: _response(f"backup-ok"),
        provider_id=f"b",
    )
    new_chain = FallbackChatModel([new_primary, new_backup])

    # Old chain was assembled after the bump, yet its bound stamp still blocks
    # polluting the new connection's cooldown state.
    result = await old_chain(messages=[], tools=[])
    assert result.content[0][f"text"] == f"backup-ok"
    assert model_cooldown.is_on_cooldown(f"p:primary") is False
    assert new_chain._request_plan() == (0, 1)

    # New chain's own failure cools the new connection normally.
    result = await new_chain(messages=[], tools=[])
    assert result.content[0][f"text"] == f"backup-ok"
    assert model_cooldown.is_on_cooldown(f"p:primary") is True
    assert new_chain._request_plan() == (1, 0)


async def test_pre_reset_bound_stamp_stays_valid_until_post_reset_bump(
    cooldown_clock,
) -> None:
    """Resetting cooldowns aligns pre-reset stamps to epoch 0 cleanly."""
    _ = cooldown_clock
    model_cooldown.clear_provider_cooldowns(f"p")
    pre_reset_stamp = model_cooldown.provider_cooldown_stamp(f"p")
    model_cooldown.reset_model_cooldowns()

    primary = FakeModel(f"primary", HttpError(503), provider_id=f"p")
    primary._cooldown_epoch = pre_reset_stamp
    backup = FakeModel(
        f"backup",
        lambda: _response(f"backup-ok"),
        provider_id=f"b",
    )
    chain = FallbackChatModel([primary, backup])

    await chain(messages=[], tools=[])
    assert model_cooldown.is_on_cooldown(f"p:primary") is True

    # Once a post-reset update bumps the provider epoch, the pre-reset stamp
    # loses and cannot cool the new connection.
    model_cooldown.clear_provider_cooldowns(f"p")
    stale_primary = FakeModel(f"primary", HttpError(503), provider_id=f"p")
    stale_primary._cooldown_epoch = pre_reset_stamp
    stale_chain = FallbackChatModel([stale_primary, backup])

    await stale_chain(messages=[], tools=[])
    assert model_cooldown.is_on_cooldown(f"p:primary") is False
