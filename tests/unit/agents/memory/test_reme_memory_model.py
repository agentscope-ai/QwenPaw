# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Tests for the configurable memory-writing model slot."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.agents.memory import reme_light_memory_manager
from qwenpaw.config.config import AgentProfileConfig, ModelSlotConfig
from qwenpaw.exceptions import ProviderError
from qwenpaw.providers import model_cooldown
from qwenpaw.providers.fallback_chat_model import FallbackChatModel
from qwenpaw.providers.model_cooldown import CooldownPolicy
from qwenpaw.providers.provider_manager import ProviderManager


@pytest.fixture(name="model_setup")
def fixture_model_setup(monkeypatch, make_memory_model_manager):
    """Wire mocked dependencies while retaining the real fallback wrapper."""

    def setup(*, factory, memory_model, fallback_models=None):
        agent_config = AgentProfileConfig(
            id="default",
            name="Default",
            fallback_models=list(fallback_models or ()),
        )
        agent_config.running.reme_light_memory_config.memory_model = (
            memory_model
        )
        monkeypatch.setattr(
            reme_light_memory_manager,
            "load_agent_config_async",
            AsyncMock(return_value=agent_config),
        )
        monkeypatch.setattr(
            reme_light_memory_manager,
            "create_model_and_formatter_async",
            factory,
        )
        return make_memory_model_manager()

    return setup


@pytest.mark.parametrize(
    "main_error",
    [
        ProviderError("Main provider removed"),
        ValueError("No main API key"),
    ],
)
async def test_main_construction_failure_allows_dedicated_model(
    main_error,
    model_setup,
):
    memory_model = SimpleNamespace(model="memory")
    factory = AsyncMock(side_effect=[main_error, (memory_model, None)])
    manager = model_setup(
        memory_model=ModelSlotConfig(
            provider_id="memory-provider",
            model="memory",
        ),
        factory=factory,
    )

    assert await manager._update_qwenpaw_model() is memory_model
    assert factory.await_count == 2


async def test_both_model_construction_failures_are_not_hidden(model_setup):
    factory = AsyncMock(
        side_effect=[
            ProviderError("Main provider removed"),
            ValueError("Memory key missing"),
        ],
    )
    manager = model_setup(
        memory_model=ModelSlotConfig(
            provider_id="memory-provider",
            model="memory",
        ),
        factory=factory,
    )
    with pytest.raises(ValueError, match="Memory key missing"):
        await manager._update_qwenpaw_model()
    manager._reme.update_component.assert_not_awaited()


async def test_main_construction_cancellation_does_not_try_memory(model_setup):
    factory = AsyncMock(side_effect=asyncio.CancelledError())
    manager = model_setup(
        memory_model=ModelSlotConfig(
            provider_id="memory-provider",
            model="memory",
        ),
        factory=factory,
    )
    with pytest.raises(asyncio.CancelledError):
        await manager._update_qwenpaw_model()
    factory.assert_awaited_once()
    manager._reme.update_component.assert_not_awaited()


@pytest.mark.parametrize(
    ("provider", "model", "agent_provider", "global_provider", "expected"),
    [
        ("", None, None, None, None),
        ("dashscope", "memory", None, None, "dashscope"),
        ("", "memory", "dashscope", None, "dashscope"),
        ("", "memory", None, "ollama", "ollama"),
        ("", "qwen2.5:7b", "ollama", None, "ollama"),
        ("", "memory", None, None, None),
        ("dashscope", "", None, None, None),
    ],
    ids=[
        "unset",
        "explicit",
        "agent-provider",
        "global-provider",
        "version-tag",
        "no-provider",
        "empty-model",
    ],
)
def test_memory_slot_resolution(
    monkeypatch,
    make_memory_model_manager,
    provider,
    model,
    agent_provider,
    global_provider,
    expected,
):
    config = AgentProfileConfig(
        id="default",
        name="Default",
        active_model=(
            ModelSlotConfig(provider_id=agent_provider, model="chat")
            if agent_provider
            else None
        ),
    )
    config.running.reme_light_memory_config.memory_model = (
        ModelSlotConfig(provider_id=provider, model=model)
        if model is not None
        else None
    )
    monkeypatch.setattr(
        ProviderManager,
        "_instance",
        SimpleNamespace(
            active_model=(
                ModelSlotConfig(provider_id=global_provider, model="chat")
                if global_provider
                else None
            ),
        ),
    )
    manager = make_memory_model_manager()

    assert manager._memory_model_slot(config) == (
        ModelSlotConfig(provider_id=expected, model=model)
        if expected
        else None
    )


@pytest.mark.parametrize(
    "error",
    [
        ProviderError("Provider 'missing' not found."),
        ValueError("No API key was provided."),
        RuntimeError("Provider SDK could not initialize."),
    ],
)
async def test_update_model_unavailable_slot_falls_back_to_main_model(
    error: Exception,
    model_setup,
) -> None:
    """A broken memory_model must degrade to the agent's main model."""
    slot = ModelSlotConfig(provider_id="missing", model="qwenpaw-flash-4b")
    main_model = SimpleNamespace(name="main")
    factory = AsyncMock(
        side_effect=[
            (main_model, None),
            error,
        ],
    )
    manager = model_setup(
        memory_model=slot,
        factory=factory,
    )

    actual_model = await manager._update_qwenpaw_model()

    assert actual_model is main_model
    assert factory.await_count == 2
    manager._reme.update_component.assert_awaited_once_with(
        "as_llm",
        "default",
        model=main_model,
    )


async def test_gemini_without_api_key_falls_back_and_reme_starts(
    monkeypatch,
    model_setup,
):
    """Exercise SDK construction without a model-service request."""
    from qwenpaw.providers.gemini_provider import GeminiProvider

    for variable in (
        "GOOGLE_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
    ):
        monkeypatch.delenv(variable, raising=False)
    provider = GeminiProvider(id="gemini", name="Gemini", api_key="")
    slot = ModelSlotConfig(provider_id="gemini", model="gemini-2.5-flash")
    # Prove the SDK, rather than a mock exception, reproduces the failure.
    with pytest.raises(ValueError, match="[Aa][Pp][Ii] [Kk]ey"):
        provider.get_chat_model_instance(slot.model)
    main_model = SimpleNamespace(name="healthy-main")

    async def construct_model(_agent_id, **kwargs):
        override = kwargs.get("model_slot_override")
        if override is not None:
            return provider.get_chat_model_instance(override.model), None
        return main_model, None

    factory = AsyncMock(side_effect=construct_model)
    manager = model_setup(
        memory_model=slot,
        factory=factory,
    )

    await manager.start()

    assert factory.await_count == 2
    manager._reme.update_component.assert_awaited_once_with(
        "as_llm",
        "default",
        model=main_model,
    )
    manager._reme.start.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("main_supports_images", "memory_supports_images", "expect_fallback"),
    [
        (True, True, True),
        (False, True, False),
        (None, True, False),
        (True, False, True),
    ],
)
async def test_image_jobs_exclude_unsafe_main_model_fallback(
    main_supports_images,
    memory_supports_images,
    expect_fallback,
    model_setup,
):
    """Only confirmed image-capable main models can receive memory images."""
    main_model = SimpleNamespace(model="main")
    memory_model = SimpleNamespace(model="memory")
    factory = AsyncMock(side_effect=[(main_model, None), (memory_model, None)])
    manager = model_setup(
        memory_model=ModelSlotConfig(provider_id="custom", model="vision"),
        factory=factory,
    )
    main_model.formatter = SimpleNamespace(
        qwenpaw_supports_image=main_supports_images is True,
    )
    memory_model.formatter = SimpleNamespace(
        qwenpaw_supports_image=memory_supports_images is True,
    )

    actual_model = await manager._update_qwenpaw_model(
        require_image_support=True,
    )

    for factory_call in factory.await_args_list:
        assert factory_call.kwargs["require_image_support"] is True
        assert factory_call.kwargs["resize_images_to_max_bytes"] is True
    if expect_fallback:
        assert actual_model._models == [memory_model, main_model]
        assert actual_model._fallback_on_any_error is True
    else:
        assert actual_model is memory_model
    assert (
        manager._reme.update_component.await_args.kwargs["model"]
        is actual_model
    )


class _DummyMemoryModel:
    """Minimal async chat model stub for ReMe cooldown forwarding tests."""

    def __init__(
        self,
        model_id: str,
        provider_id: str,
        *,
        error: Exception | None = None,
        text: str = f"ok",
    ) -> None:
        self.model = model_id
        self._provider_id = provider_id
        self.model_key = f"{provider_id}:{model_id}"
        self.context_size = 32_768
        self.stream = False
        self.parameters = None
        self.credential = None
        self._error = error
        self._text = text
        self.calls = 0

    async def __call__(self, *args, **kwargs):
        _ = (args, kwargs)
        self.calls += 1
        if self._error is not None:
            raise self._error
        return SimpleNamespace(
            content=[{f"type": f"text", f"text": self._text}],
        )


@pytest.mark.parametrize(
    f"old_main_fails",
    [True, False],
    ids=[f"stale-failure", f"stale-success"],
)
async def test_deduplicated_main_keeps_original_cooldown_epoch(
    model_setup,
    old_main_fails: bool,
) -> None:
    """Only the newly built memory model can update the new connection."""
    old_main = _DummyMemoryModel(
        f"main",
        f"p",
        error=ConnectionError() if old_main_fails else None,
    )
    main = FallbackChatModel([old_main, _DummyMemoryModel(f"memory", f"p")])
    memory = _DummyMemoryModel(
        f"memory",
        f"p",
        error=None if old_main_fails else ConnectionError(),
    )

    async def factory(_agent_id, **kwargs):
        if kwargs.get(f"model_slot_override") is None:
            return main, None
        model_cooldown.clear_provider_cooldowns(f"p")
        return memory, None

    manager = model_setup(
        factory=factory,
        memory_model=ModelSlotConfig(provider_id=f"p", model=f"memory"),
        fallback_models=[ModelSlotConfig(provider_id=f"p", model=f"memory")],
    )
    model = await manager._update_qwenpaw_model()
    # Cool the working candidate so both connections are tried.
    model_cooldown.record_model_failure(
        f"p:memory" if old_main_fails else f"p:main",
        ConnectionError(),
        CooldownPolicy(),
    )
    await model(messages=[])

    assert (old_main.calls, memory.calls) == (1, 1)
    assert model_cooldown.is_on_cooldown(f"p:main") is not old_main_fails
    assert model_cooldown.is_on_cooldown(f"p:memory") is not old_main_fails


async def test_reme_memory_model_respects_disabled_cooldown(
    monkeypatch,
    make_memory_model_manager,
) -> None:
    """Disabling cooldown prevents ReMe's memory model from cooling down."""
    agent_config = AgentProfileConfig(
        id=f"default",
        name=f"Default",
        fallback_models=[
            ModelSlotConfig(provider_id=f"backup-prov", model=f"backup"),
        ],
    )
    agent_config.fallback_policy.cooldown_enabled = False
    agent_config.running.reme_light_memory_config.memory_model = (
        ModelSlotConfig(provider_id=f"mem-prov", model=f"mem-fast")
    )
    main_primary = _DummyMemoryModel(f"main-chat", f"main-prov")
    main_model = FallbackChatModel(
        [main_primary, _DummyMemoryModel(f"backup", f"backup-prov")],
        cooldown=CooldownPolicy(enabled=False),
    )
    memory_model = _DummyMemoryModel(
        f"mem-fast",
        f"mem-prov",
        error=ConnectionError(f"temporary outage"),
    )
    factory = AsyncMock(side_effect=[(main_model, None), (memory_model, None)])
    monkeypatch.setattr(
        reme_light_memory_manager,
        f"load_agent_config_async",
        AsyncMock(return_value=agent_config),
    )
    monkeypatch.setattr(
        reme_light_memory_manager,
        f"create_model_and_formatter_async",
        factory,
    )
    manager = make_memory_model_manager()

    actual_model = await manager._update_qwenpaw_model()

    assert isinstance(actual_model, FallbackChatModel)
    assert actual_model._cooldown.enabled is False
    for _ in range(2):
        response = await actual_model(messages=[])
        assert response.content[0][f"text"] == f"ok"
    assert memory_model.calls == 2
    assert main_primary.calls == 2
    assert model_cooldown.is_on_cooldown(f"mem-prov:mem-fast") is False


async def test_reme_memory_model_forwards_custom_cooldown_durations(
    monkeypatch,
    make_memory_model_manager,
) -> None:
    """Custom cooldown bounds propagate to ReMe's memory fallback chain."""
    agent_config = AgentProfileConfig(
        id=f"default",
        name=f"Default",
        fallback_models=[
            ModelSlotConfig(provider_id=f"backup-prov", model=f"backup"),
        ],
    )
    agent_config.fallback_policy.cooldown_enabled = True
    agent_config.fallback_policy.cooldown_base_seconds = 15.0
    agent_config.fallback_policy.cooldown_max_seconds = 120.0
    agent_config.running.reme_light_memory_config.memory_model = (
        ModelSlotConfig(provider_id=f"mem-prov", model=f"mem-fast")
    )
    main_model = FallbackChatModel(
        [
            _DummyMemoryModel(f"main-chat", f"main-prov"),
            _DummyMemoryModel(f"backup", f"backup-prov"),
        ],
    )
    memory_model = _DummyMemoryModel(f"mem-fast", f"mem-prov")
    factory = AsyncMock(side_effect=[(main_model, None), (memory_model, None)])
    monkeypatch.setattr(
        reme_light_memory_manager,
        f"load_agent_config_async",
        AsyncMock(return_value=agent_config),
    )
    monkeypatch.setattr(
        reme_light_memory_manager,
        f"create_model_and_formatter_async",
        factory,
    )
    manager = make_memory_model_manager()

    actual_model = await manager._update_qwenpaw_model()

    assert isinstance(actual_model, FallbackChatModel)
    assert actual_model._cooldown == CooldownPolicy(
        enabled=True,
        base_seconds=15.0,
        max_seconds=120.0,
    )


@pytest.mark.parametrize(
    (f"fallback_enabled", f"fallback_models"),
    [
        (False, []),
        (True, []),
        (
            False,
            [ModelSlotConfig(provider_id=f"backup-prov", model=f"backup")],
        ),
        (
            True,
            [ModelSlotConfig(provider_id=f"backup-prov", model=f"backup")],
        ),
    ],
    ids=[
        f"disabled-no-fallbacks",
        f"enabled-no-fallbacks",
        f"disabled-list",
        f"filtered-empty-chain",
    ],
)
async def test_reme_memory_model_disables_cooldown_without_active_fallback(
    monkeypatch,
    make_memory_model_manager,
    fallback_enabled: bool,
    fallback_models: list[ModelSlotConfig],
) -> None:
    """ReMe keeps per-job fallback without cooldown when fallback is off."""
    agent_config = AgentProfileConfig(
        id=f"default",
        name=f"Default",
        fallback_models=fallback_models,
    )
    agent_config.fallback_policy.enabled = fallback_enabled
    agent_config.fallback_policy.cooldown_enabled = True
    agent_config.running.reme_light_memory_config.memory_model = (
        ModelSlotConfig(provider_id=f"mem-prov", model=f"mem-fast")
    )
    main_model = _DummyMemoryModel(
        f"main-chat",
        f"main-prov",
        text=f"from-main",
    )
    memory_model = _DummyMemoryModel(
        f"mem-fast",
        f"mem-prov",
        error=ConnectionError(f"temporary outage"),
        text=f"from-memory",
    )
    factory = AsyncMock(
        side_effect=[
            (main_model, None),
            (memory_model, None),
            (main_model, None),
            (memory_model, None),
        ],
    )
    monkeypatch.setattr(
        reme_light_memory_manager,
        f"load_agent_config_async",
        AsyncMock(return_value=agent_config),
    )
    monkeypatch.setattr(
        reme_light_memory_manager,
        f"create_model_and_formatter_async",
        factory,
    )
    manager = make_memory_model_manager()

    # First job: memory model fails once and falls back to main model.
    first_model = await manager._update_qwenpaw_model()
    assert isinstance(first_model, FallbackChatModel)
    assert first_model._cooldown.enabled is False
    first_response = await first_model(messages=[])
    assert first_response.content[0][f"text"] == f"from-main"
    assert model_cooldown.is_on_cooldown(f"mem-prov:mem-fast") is False

    # Second job: recovered memory model is used immediately, not skipped.
    memory_model._error = None
    second_model = await manager._update_qwenpaw_model()
    assert isinstance(second_model, FallbackChatModel)
    assert second_model._cooldown.enabled is False
    second_response = await second_model(messages=[])
    assert second_response.content[0][f"text"] == f"from-memory"
    assert (memory_model.calls, main_model.calls) == (2, 1)
