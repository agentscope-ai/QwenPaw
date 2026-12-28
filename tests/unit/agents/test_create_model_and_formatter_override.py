# -*- coding: utf-8 -*-
"""Tests for ``create_model_and_formatter`` model override support."""

# pylint: disable=protected-access,redefined-outer-name
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import logging
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from agentscope.formatter import OpenAIChatFormatter, OpenAIResponseFormatter

try:
    from agentscope.formatter import AnthropicChatFormatter
except ImportError:
    AnthropicChatFormatter = None

try:
    from agentscope.formatter import GeminiChatFormatter
except ImportError:
    GeminiChatFormatter = None

from qwenpaw.agents import model_factory
from qwenpaw.config import config as config_module
from qwenpaw.config.config import AgentProfileConfig, ModelSlotConfig
from qwenpaw.exceptions import (
    ModelNotFoundException,
    ProviderError,
    convert_model_exception,
)
from qwenpaw.providers import fallback_chat_model
from qwenpaw.providers import hub_managed
from qwenpaw.providers import provider as provider_module
from qwenpaw.providers.model_info import ModelInfo
from qwenpaw.providers.openai_provider import OpenAIProvider
from qwenpaw.providers.capping_formatter import _CappingOpenAIFormatter
from qwenpaw.providers.dashscope_provider import DashScopeProvider
from qwenpaw.providers.provider_manager import ProviderManager
from qwenpaw.providers.retry_chat_model import RetryChatModel
from qwenpaw.services.session_thinking import apply_chat_model_settings
from qwenpaw.token_usage import TokenRecordingModelWrapper


_REAL_INSTALL_MODEL_FORMATTER = model_factory._install_model_formatter


class _FakeChatModel:
    """Minimal provider model used by the factory tests."""

    def __init__(self, identifier: str) -> None:
        self.identifier = identifier
        self.formatter = SimpleNamespace()
        self.max_retries = 3
        self.qwenpaw_provider_id = "credential-derived"

    def bind_qwenpaw_provider_id(self, provider_id: str) -> None:
        """Record the provider identity selected by the factory."""
        self.qwenpaw_provider_id = provider_id


class _FakeProvider(SimpleNamespace):
    """Provider stub with no additional catalog metadata to resolve."""

    require_api_key = False
    validate_chat_model = provider_module.Provider.validate_chat_model
    validate_chat_model_override = (
        provider_module.Provider.validate_chat_model_override
    )
    validate_model_selection = (
        provider_module.Provider.validate_model_selection
    )
    model_available = provider_module.Provider.model_available

    def resolve_model_info(self, model_id):
        """Return the stub's already configured model information."""
        return self.get_model_info(model_id)


def _patched_load_agent_config(_agent_id):  # noqa: ARG001
    """Return fake agent config with an overridable active model."""
    return SimpleNamespace(
        active_model=ModelSlotConfig(
            provider_id="default-provider",
            model="default-model",
        ),
        running=SimpleNamespace(
            llm_retry_enabled=False,
            llm_max_retries=0,
            llm_backoff_base=1.0,
            llm_backoff_cap=10.0,
            llm_max_concurrent=None,
            llm_max_qpm=None,
            llm_rate_limit_pause=None,
            llm_rate_limit_jitter=None,
            llm_acquire_timeout=None,
            light_context_config=SimpleNamespace(
                context_compact_config=SimpleNamespace(enabled=False),
            ),
        ),
    )


@pytest.fixture(autouse=True)
def _patch_dependencies(monkeypatch):
    """Avoid touching the real provider manager / retry wrappers."""
    formatter_provider_ids = []

    def install_formatter(model, provider_id=None, *, model_info=None):
        del model_info
        formatter_provider_ids.append(provider_id)
        formatter = "formatter"
        if hasattr(model, "formatter"):
            model.formatter = formatter
        return formatter

    monkeypatch.setattr(
        config_module,
        "load_agent_config",
        _patched_load_agent_config,
    )
    monkeypatch.setattr(
        model_factory,
        "ProviderManager",
        SimpleNamespace(
            get_instance=lambda: SimpleNamespace(
                get_provider=lambda provider_id: _FakeProvider(
                    enabled=True,
                    get_model_info=lambda model_id: provider_module.ModelInfo(
                        id=model_id,
                        name=model_id,
                    ),
                    id=provider_id,
                    get_chat_model_instance=(
                        lambda model_name: _FakeChatModel(
                            f"{provider_id}/{model_name}",
                        )
                    ),
                ),
                get_active_chat_model=lambda: None,
                get_active_model=lambda: None,
            ),
        ),
    )
    monkeypatch.setattr(
        model_factory,
        "_install_model_formatter",
        install_formatter,
    )
    monkeypatch.setattr(
        model_factory,
        "TokenRecordingModelWrapper",
        lambda _provider_id, model, **_kwargs: model,
    )
    monkeypatch.setattr(
        model_factory,
        "RetryChatModel",
        lambda model, **_kwargs: model,
    )
    return formatter_provider_ids


def test_override_with_model_slot_config(_patch_dependencies):
    """Passing a ``ModelSlotConfig`` instance overrides ``active_model``."""
    override = ModelSlotConfig(provider_id="p", model="m")

    with patch.object(model_factory, "RetryConfig") as retry_cls:
        retry_cls.return_value = "rc"
        model, fmt = model_factory.create_model_and_formatter(
            agent_id="agent-1",
            model_slot_override=override,
        )

    assert model.identifier == "p/m"
    assert fmt == "formatter"
    assert _patch_dependencies == ["p"]


def test_context_size_is_restored_when_missing():
    """Restore a missing context window from the provider."""
    model = SimpleNamespace(context_size=None)
    provider = SimpleNamespace(
        id="provider",
        get_context_size=lambda _model_id: 131_072,
        get_model_info=lambda _model_id: SimpleNamespace(
            max_input_length_configured=False,
        ),
    )

    model_factory._ensure_model_context_size(model, provider, "model")

    assert model.context_size == 131_072


def test_implicit_default_context_size_is_replaced():
    """Replace an implicit AgentScope default with provider metadata."""
    model = SimpleNamespace(context_size=32_768)
    provider = SimpleNamespace(
        id="provider",
        get_context_size=lambda _model_id: 131_072,
        get_model_info=lambda _model_id: SimpleNamespace(
            max_input_length_configured=False,
        ),
    )

    model_factory._ensure_model_context_size(model, provider, "model")

    assert model.context_size == 131_072


@pytest.mark.parametrize("configured_size", [131_072, 32_768])
@pytest.mark.parametrize("current_size", [None, 32_768])
def test_factory_restores_explicit_context_size(
    monkeypatch,
    configured_size,
    current_size,
):
    """Use provider resolution for missing or defaulted model windows."""
    model_id = "qwen3.8-max"
    provider = DashScopeProvider(
        id="dashscope",
        name="DashScope",
        api_key="test-key",
        models=[
            provider_module.ModelInfo(
                id=model_id,
                name=model_id,
                max_input_length_auto_detected=262_144,
            ),
        ],
    )
    assert provider.update_model_config(
        model_id,
        {"max_input_length": configured_size},
    )
    assert provider.get_context_size(model_id) == configured_size

    model = _FakeChatModel(model_id)
    model.context_size = current_size
    monkeypatch.setattr(
        DashScopeProvider,
        "get_chat_model_instance",
        lambda _self, _model_id: model,
    )
    monkeypatch.setattr(
        model_factory.ProviderManager,
        "get_instance",
        lambda: SimpleNamespace(get_provider=lambda _provider_id: provider),
    )

    actual, _ = model_factory.create_model_and_formatter(
        agent_id="agent-1",
        model_slot_override=f"dashscope:{model_id}",
    )

    assert actual.context_size == configured_size


def test_factory_binds_returned_formatter_to_provider_model():
    """Callers that ignore the formatter return still use the enhanced one."""
    with patch.object(model_factory, "RetryConfig") as retry_cls:
        retry_cls.return_value = "rc"
        model, fmt = model_factory.create_model_and_formatter(
            agent_id="agent-1",
        )

    assert model.formatter is fmt


def test_factory_uses_resolved_provider_id(
    monkeypatch,
    _patch_dependencies,
):
    """Resolved provider identity overrides credential-derived fallback."""
    canonical_model = _FakeChatModel("canonical-provider/model")
    wrapper_provider_ids = []
    manager = SimpleNamespace(
        get_provider=lambda _provider_id: _FakeProvider(
            enabled=True,
            get_model_info=lambda model_id: provider_module.ModelInfo(
                id=model_id,
                name=model_id,
            ),
            id="canonical-provider",
            get_chat_model_instance=lambda _model_name: canonical_model,
        ),
    )
    monkeypatch.setattr(
        model_factory,
        "ProviderManager",
        SimpleNamespace(get_instance=lambda: manager),
    )
    monkeypatch.setattr(
        model_factory,
        "TokenRecordingModelWrapper",
        lambda provider_id, model, **_kwargs: (
            wrapper_provider_ids.append(provider_id) or model
        ),
    )

    with patch.object(model_factory, "RetryConfig") as retry_cls:
        retry_cls.return_value = "rc"
        model_factory.create_model_and_formatter(
            agent_id="agent-1",
            model_slot_override="configured-alias:model",
        )

    assert _patch_dependencies == ["canonical-provider"]
    assert wrapper_provider_ids == ["canonical-provider"]
    assert canonical_model.qwenpaw_provider_id == "canonical-provider"


def test_override_with_dict():
    """A dict matching the ModelSlotConfig schema is validated."""
    with patch.object(model_factory, "RetryConfig") as retry_cls:
        retry_cls.return_value = "rc"
        model, _ = model_factory.create_model_and_formatter(
            agent_id="agent-1",
            model_slot_override={"provider_id": "p", "model": "m"},
        )

    assert model.identifier == "p/m"


def test_override_with_string():
    """A ``"provider:model"`` string is parsed via ``str.partition``."""
    with patch.object(model_factory, "RetryConfig") as retry_cls:
        retry_cls.return_value = "rc"
        model, _ = model_factory.create_model_and_formatter(
            agent_id="agent-1",
            model_slot_override="p:m",
        )

    assert model.identifier == "p/m"


def test_override_with_string_preserves_colon_in_model_name():
    """Version tags in model names survive first-colon-only splitting."""
    with patch.object(model_factory, "RetryConfig") as retry_cls:
        retry_cls.return_value = "rc"
        model, _ = model_factory.create_model_and_formatter(
            agent_id="agent-1",
            model_slot_override="openai:gpt-4o:2024-08-06",
        )

    assert model.identifier == "openai/gpt-4o:2024-08-06"


def test_override_with_invalid_string_falls_back_to_active_model():
    """An invalid override string is ignored and the agent's model wins."""
    with patch.object(model_factory, "RetryConfig") as retry_cls:
        retry_cls.return_value = "rc"
        model, _ = model_factory.create_model_and_formatter(
            agent_id="agent-1",
            model_slot_override="no-colon-here",
        )

    assert model.identifier == "default-provider/default-model"


def test_override_with_unsupported_type_falls_back_to_active_model():
    """Non-str/dict/ModelSlotConfig values are ignored."""
    with patch.object(model_factory, "RetryConfig") as retry_cls:
        retry_cls.return_value = "rc"
        model, _ = model_factory.create_model_and_formatter(
            agent_id="agent-1",
            model_slot_override=12345,
        )

    assert model.identifier == "default-provider/default-model"


def test_no_override_uses_active_model():
    """Without an override, the agent's persisted active_model is used."""
    with patch.object(model_factory, "RetryConfig") as retry_cls:
        retry_cls.return_value = "rc"
        model, _ = model_factory.create_model_and_formatter(
            agent_id="agent-1",
        )

    assert model.identifier == "default-provider/default-model"


def _fallback_test_providers():
    """Provider stubs for disabled-provider fallback tests (#8579)."""
    return {
        f"default-provider": _FakeProvider(
            enabled=False,
            get_model_info=lambda model_id: provider_module.ModelInfo(
                id=model_id,
                name=model_id,
            ),
            id=f"default-provider",
            get_chat_model_instance=lambda model_name: _FakeChatModel(
                f"default-provider/{model_name}",
            ),
        ),
        f"disabled-global": _FakeProvider(
            enabled=False,
            get_model_info=lambda model_id: provider_module.ModelInfo(
                id=model_id,
                name=model_id,
            ),
            id=f"disabled-global",
            get_chat_model_instance=lambda model_name: _FakeChatModel(
                f"disabled-global/{model_name}",
            ),
        ),
        f"global-provider": _FakeProvider(
            enabled=True,
            get_model_info=lambda model_id: provider_module.ModelInfo(
                id=model_id,
                name=model_id,
            ),
            id=f"global-provider",
            get_chat_model_instance=lambda model_name: _FakeChatModel(
                f"global-provider/{model_name}",
            ),
        ),
    }


def _patch_fallback_manager(monkeypatch, active_model):
    """Point the factory at the fallback-test provider stubs."""
    providers = _fallback_test_providers()
    monkeypatch.setattr(
        model_factory,
        f"ProviderManager",
        SimpleNamespace(
            get_instance=lambda: SimpleNamespace(
                get_provider=providers.get,
                get_active_model=lambda: active_model,
            ),
        ),
    )


def test_disabled_run_config_model_falls_back_to_global_default(
    monkeypatch,
    caplog,
):
    """A run-config model on a disabled provider uses the global default."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    _patch_fallback_manager(
        monkeypatch,
        ModelSlotConfig(
            provider_id=f"global-provider",
            model=f"global-model",
        ),
    )

    with patch.object(model_factory, f"RetryConfig") as retry_cls:
        retry_cls.return_value = f"rc"
        with caplog.at_level(logging.WARNING):
            model, _ = model_factory.create_model_and_formatter(
                agent_id=f"agent-1",
            )

    assert model.identifier == f"global-provider/global-model"
    assert f"disabled provider 'default-provider'" in caplog.text
    assert f"global-provider/global-model" in caplog.text


def test_disabled_run_config_fallback_sanitizes_log_values(
    monkeypatch,
    caplog,
):
    """Fallback warning logs escape line breaks from agent identifiers."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    _patch_fallback_manager(
        monkeypatch,
        ModelSlotConfig(
            provider_id=f"global-provider",
            model=f"global-model",
        ),
    )

    with patch.object(model_factory, f"RetryConfig") as retry_cls:
        retry_cls.return_value = f"rc"
        with caplog.at_level(logging.WARNING):
            model_factory.create_model_and_formatter(
                agent_id=f"agent-1\r\nforged",
            )

    assert caplog.records
    for record in caplog.records:
        message = record.getMessage()
        assert f"\r" not in message
        assert f"\n" not in message


@pytest.mark.parametrize(
    f"override",
    [
        f"default-provider:model",
        {f"provider_id": f"default-provider", f"model": f"model"},
        ModelSlotConfig(provider_id=f"default-provider", model=f"model"),
    ],
)
def test_explicit_override_of_disabled_provider_keeps_raising(
    monkeypatch,
    override,
):
    """A complete per-request override of a disabled provider still fails."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    _patch_fallback_manager(
        monkeypatch,
        ModelSlotConfig(
            provider_id=f"global-provider",
            model=f"global-model",
        ),
    )

    with pytest.raises(
        model_factory.ProviderError,
        match=(
            f"Provider 'default-provider' is disabled; "
            f"choose another model for agent 'agent-1'"
        ),
    ):
        model_factory.create_model_and_formatter(
            agent_id=f"agent-1",
            model_slot_override=override,
        )


@pytest.mark.asyncio
async def test_saved_session_model_on_disabled_provider_keeps_raising(
    monkeypatch,
):
    """A disabled saved session model must not silently switch providers."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    global_slot = ModelSlotConfig(
        provider_id=f"global-provider",
        model=f"global-model",
    )
    _patch_fallback_manager(monkeypatch, global_slot)
    config = AgentProfileConfig(
        id=f"agent-1",
        name=f"Agent 1",
        active_model=global_slot,
    )
    meta = {
        f"runtime_context": {
            f"model": {
                f"provider_id": f"default-provider",
                f"model": f"session-model",
            },
            f"thinking": {
                f"default-provider:session-model": {
                    f"level": f"high",
                    f"budget_tokens": None,
                },
            },
        },
    }
    resolved_config = await apply_chat_model_settings(config, meta)
    assert resolved_config.active_model_source() == f"session"
    assert resolved_config.thinking_level == f"high"

    with pytest.raises(
        model_factory.ProviderError,
        match=(
            f"Provider 'default-provider' is disabled; "
            f"choose another model for agent 'agent-1'"
        ),
    ):
        model_factory.create_model_and_formatter(
            agent_id=f"agent-1",
            agent_config=resolved_config,
        )


@pytest.mark.parametrize(
    f"incomplete_override",
    [
        {},
        {f"provider_id": f"default-provider"},
        {f"model": f"only-model"},
        ModelSlotConfig(),
        ModelSlotConfig(provider_id=f"global-provider"),
    ],
)
def test_incomplete_override_does_not_block_disabled_provider_fallback(
    monkeypatch,
    incomplete_override,
):
    """Incomplete overrides are ignored and allow disabled-slot fallback."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    _patch_fallback_manager(
        monkeypatch,
        ModelSlotConfig(
            provider_id=f"global-provider",
            model=f"global-model",
        ),
    )

    with patch.object(model_factory, f"RetryConfig") as retry_cls:
        retry_cls.return_value = f"rc"
        model, _ = model_factory.create_model_and_formatter(
            agent_id=f"agent-1",
            model_slot_override=incomplete_override,
        )

    assert model.identifier == f"global-provider/global-model"


@pytest.mark.parametrize(
    f"incomplete_override",
    [
        {},
        {f"provider_id": f"global-provider"},
        ModelSlotConfig(),
    ],
)
def test_incomplete_override_preserves_persisted_fallback_chain(
    monkeypatch,
    incomplete_override,
):
    """Ignored incomplete overrides do not suppress agent fallback chains."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    config = _patched_load_agent_config(f"agent-1")
    config.fallback_models = [
        ModelSlotConfig(provider_id=f"fallback-provider", model=f"fallback"),
    ]
    config.fallback_policy = SimpleNamespace(
        enabled=True,
        target_scope=f"any",
    )
    fallback_calls = []
    monkeypatch.setattr(
        fallback_chat_model,
        f"FallbackChatModel",
        lambda models: fallback_calls.append(models) or models[0],
    )

    with patch.object(model_factory, f"RetryConfig") as retry_cls:
        retry_cls.return_value = f"rc"
        model, _ = model_factory.create_model_and_formatter(
            agent_id=f"agent-1",
            agent_config=config,
            model_slot_override=incomplete_override,
        )

    assert model.identifier == f"default-provider/default-model"
    assert len(fallback_calls) == 1
    assert [m.identifier for m in fallback_calls[0]] == [
        f"default-provider/default-model",
        f"fallback-provider/fallback",
    ]


@pytest.mark.parametrize(
    f"global_model",
    [
        None,
        ModelSlotConfig(provider_id=f"", model=f"global-model"),
        ModelSlotConfig(provider_id=f"global-provider", model=f""),
        ModelSlotConfig(provider_id=f"missing-provider", model=f"m"),
        ModelSlotConfig(provider_id=f"disabled-global", model=f"m"),
    ],
)
def test_disabled_run_config_without_usable_default_raises_actionably(
    monkeypatch,
    global_model,
):
    """Without a usable global default the error names the disabled slot."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    _patch_fallback_manager(monkeypatch, global_model)

    with pytest.raises(
        model_factory.ProviderError,
        match=(
            f"Provider 'default-provider' is disabled and no enabled global "
            f"default model is available; reselect a model for agent 'agent-1'"
        ),
    ):
        model_factory.create_model_and_formatter(agent_id=f"agent-1")


def test_disabled_run_config_falls_back_to_hub_managed_via_hub_builder(
    monkeypatch,
    caplog,
):
    """Fallback to hub-managed uses the Hub builder once without retries."""
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")

    config = _patched_load_agent_config(f"agent-1")
    config.fallback_models = [
        ModelSlotConfig(provider_id=f"global-provider", model=f"personal-fb"),
    ]
    config.fallback_policy = SimpleNamespace(
        enabled=True,
        target_scope=f"any",
    )

    providers = _fallback_test_providers()
    get_provider_calls = []
    get_active_model_calls = []
    hub_slot = ModelSlotConfig(
        provider_id=hub_managed.PROVIDER_ID,
        model=f"org-model",
    )

    def fake_get_provider(provider_id):
        get_provider_calls.append(provider_id)
        return providers.get(provider_id)

    def fake_get_active_model():
        get_active_model_calls.append(True)
        return hub_slot

    monkeypatch.setattr(
        model_factory,
        f"ProviderManager",
        SimpleNamespace(
            get_instance=lambda: SimpleNamespace(
                active_model=hub_slot,
                get_provider=fake_get_provider,
                get_active_model=fake_get_active_model,
            ),
        ),
    )

    directory_calls = []
    catalog = {
        f"models": [
            {
                f"id": f"org-model",
                f"name": f"Org Model",
                f"supports_image": True,
                f"input_token_limit": 128000,
                f"output_token_limit": 8192,
                f"supports_agent_thinking": False,
            },
        ],
    }

    def fake_directory():
        directory_calls.append(True)
        return catalog

    monkeypatch.setattr(hub_managed, f"directory", fake_directory)

    def fake_hub_chat_model(_self, model_id):
        chat_model = _FakeChatModel(f"hub-managed/{model_id}")
        chat_model.formatter = _CappingOpenAIFormatter(max_bytes=1000)
        return chat_model

    monkeypatch.setattr(
        hub_managed.ManagedProvider,
        f"get_chat_model_instance",
        fake_hub_chat_model,
    )
    monkeypatch.setattr(
        model_factory,
        f"_install_model_formatter",
        _REAL_INSTALL_MODEL_FORMATTER,
    )

    retry_calls = []
    monkeypatch.setattr(
        model_factory,
        f"RetryChatModel",
        lambda model, **kwargs: retry_calls.append((model, kwargs)) or model,
    )
    fallback_calls = []
    monkeypatch.setattr(
        fallback_chat_model,
        f"FallbackChatModel",
        lambda models: fallback_calls.append(models) or models[0],
    )

    with caplog.at_level(logging.WARNING):
        model, formatter = model_factory.create_model_and_formatter(
            agent_id=f"agent-1",
            agent_config=config,
            resize_images_to_max_bytes=True,
        )

    assert model.identifier == f"hub-managed/org-model"
    assert model.display_name == f"Org Model"
    assert formatter.resize_images_to_max_bytes is True
    assert len(directory_calls) == 1
    assert get_provider_calls == [f"default-provider"]
    assert not get_active_model_calls
    assert not retry_calls
    assert not fallback_calls
    assert f"hub-managed/org-model" in caplog.text


def test_disabled_run_config_with_revoked_hub_default_raises_actionably(
    monkeypatch,
    caplog,
):
    """Revoked Hub global default raises an actionable error without logging."""
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")

    config = _patched_load_agent_config(f"agent-1")
    providers = _fallback_test_providers()
    hub_slot = ModelSlotConfig(
        provider_id=hub_managed.PROVIDER_ID,
        model=f"revoked-model",
    )
    monkeypatch.setattr(
        model_factory,
        f"ProviderManager",
        SimpleNamespace(
            get_instance=lambda: SimpleNamespace(
                active_model=hub_slot,
                get_provider=providers.get,
                get_active_model=lambda: pytest.fail(
                    f"should read active_model",
                ),
            ),
        ),
    )

    directory_calls = []

    def fake_directory():
        directory_calls.append(True)
        return {f"models": []}

    monkeypatch.setattr(hub_managed, f"directory", fake_directory)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(
            model_factory.ProviderError,
            match=(
                f"Provider 'default-provider' is disabled and no enabled "
                f"global default model is available; reselect a model for "
                f"agent 'agent-1'"
            ),
        ):
            model_factory.create_model_and_formatter(
                agent_id=f"agent-1",
                agent_config=config,
            )

    assert len(directory_calls) == 1
    assert f"falling back to the global default model" not in caplog.text


def test_disabled_run_config_with_hub_directory_outage_propagates_without_log(
    monkeypatch,
    caplog,
):
    """Hub catalog outages propagate directly without a false fallback log."""
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")

    config = _patched_load_agent_config(f"agent-1")
    providers = _fallback_test_providers()
    hub_slot = ModelSlotConfig(
        provider_id=hub_managed.PROVIDER_ID,
        model=f"org-model",
    )
    monkeypatch.setattr(
        model_factory,
        f"ProviderManager",
        SimpleNamespace(
            get_instance=lambda: SimpleNamespace(
                active_model=hub_slot,
                get_provider=providers.get,
                get_active_model=lambda: pytest.fail(
                    f"should read active_model",
                ),
            ),
        ),
    )

    directory_calls = []

    def failing_directory():
        directory_calls.append(True)
        raise model_factory.ProviderError(
            message=f"Organization model directory unavailable; contact admin",
        )

    monkeypatch.setattr(hub_managed, f"directory", failing_directory)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(
            model_factory.ProviderError,
            match=f"Organization model directory unavailable",
        ):
            model_factory.create_model_and_formatter(
                agent_id=f"agent-1",
                agent_config=config,
            )

    assert len(directory_calls) == 1
    assert f"falling back to the global default model" not in caplog.text


@pytest.mark.parametrize("next_provider_id", ["dashscope", "other-dashscope"])
def test_global_model_switch_during_construction_keeps_context(
    monkeypatch,
    next_provider_id,
):
    """Keep model identity and context from the same global selection."""
    providers = {
        provider_id: DashScopeProvider(
            id=provider_id,
            name=provider_id,
            api_key="test-key",
            models=[
                provider_module.ModelInfo(
                    id=model_id,
                    name=model_id,
                    max_input_length=context_size,
                    max_input_length_configured=True,
                )
                for model_id, context_size in [
                    ("model-a", 32_768),
                    ("model-b", 131_072),
                ]
            ],
        )
        for provider_id in ("dashscope", next_provider_id)
    }
    manager = object.__new__(ProviderManager)
    manager.default_models = {"chat": None, "decision": None}
    manager.active_model = ModelSlotConfig(
        provider_id="dashscope",
        model="model-a",
    )
    monkeypatch.setattr(manager, "get_provider", providers.get)
    monkeypatch.setattr(ProviderManager, "get_instance", lambda: manager)
    monkeypatch.setattr(model_factory, "ProviderManager", ProviderManager)
    monkeypatch.setattr(model_factory, "RetryChatModel", RetryChatModel)
    monkeypatch.setattr(
        model_factory,
        "TokenRecordingModelWrapper",
        TokenRecordingModelWrapper,
    )
    monkeypatch.setattr(
        model_factory,
        "_install_model_formatter",
        _REAL_INSTALL_MODEL_FORMATTER,
    )
    config = SimpleNamespace(
        active_model=None,
        running=config_module.AgentsRunningConfig(),
    )
    constructed = threading.Event()
    resume = threading.Event()
    build_model = DashScopeProvider.get_chat_model_instance

    def pause_after_construction(provider, model_id):
        model = build_model(provider, model_id)
        if model_id == "model-a":
            constructed.set()
            assert resume.wait(timeout=10), "Model switch did not finish"
        return model

    monkeypatch.setattr(
        DashScopeProvider,
        "get_chat_model_instance",
        pause_after_construction,
    )
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(
            model_factory.create_model_and_formatter,
            agent_id="agent-1",
            agent_config=config,
        )
        try:
            assert constructed.wait(timeout=10), "Model was not constructed"
            manager.active_model = ModelSlotConfig(
                provider_id=next_provider_id,
                model="model-b",
            )
        finally:
            resume.set()
        actual, _ = pending.result(timeout=10)

    assert actual.model == "model-a"
    assert actual.context_size == 32_768
    assert actual.model_key == "dashscope:model-a"
    assert actual._inner.context_size == 32_768
    assert actual._inner._model.context_size == 32_768

    next_model, _ = model_factory.create_model_and_formatter(
        agent_id="agent-1",
        agent_config=config,
    )
    assert next_model.model_key == f"{next_provider_id}:model-b"
    assert next_model.context_size == 131_072


@pytest.mark.parametrize(
    "global_slot",
    [None, ("", "model-a"), ("dashscope", ""), ("dashscope", "model-a")],
)
def test_global_model_configuration_errors(monkeypatch, global_slot):
    """Report missing global models or providers before construction."""
    global_model = (
        ModelSlotConfig(provider_id=global_slot[0], model=global_slot[1])
        if global_slot is not None
        else None
    )
    manager = SimpleNamespace(
        get_active_model=lambda: global_model,
        get_provider=lambda _provider_id: None,
    )
    monkeypatch.setattr(
        model_factory.ProviderManager,
        "get_instance",
        lambda: manager,
    )
    expected = (
        "Provider 'dashscope' not found"
        if global_slot == ("dashscope", "model-a")
        else "No active model configured"
    )
    config = _patched_load_agent_config("agent-1")
    config.active_model = None

    with pytest.raises(model_factory.ProviderError, match=expected):
        model_factory.create_model_and_formatter(
            agent_id="agent-1",
            agent_config=config,
        )


async def test_async_factory_builds_model_in_worker_thread(monkeypatch):
    """The public async factory offloads the complete model build."""
    caller_thread = threading.get_ident()
    build_threads = []

    def record_build(**_kwargs):
        build_threads.append(threading.get_ident())
        return "model", "formatter"

    monkeypatch.setattr(
        model_factory,
        "create_model_and_formatter",
        record_build,
    )

    result = await model_factory.create_model_and_formatter_async(
        agent_id="agent-1",
    )

    assert result == ("model", "formatter")
    assert build_threads and build_threads[0] != caller_thread


def test_preloaded_agent_config_preserves_model_settings(monkeypatch):
    """A preloaded config avoids disk I/O and preserves routing settings."""
    config = _patched_load_agent_config("agent-1")
    config.thinking_level = "high"
    config.fallback_models = [
        ModelSlotConfig(provider_id="fallback-provider", model="fallback"),
    ]
    config.fallback_policy = SimpleNamespace(
        enabled=True,
        target_scope="any",
    )
    config.running.llm_retry_enabled = True
    config.running.llm_max_retries = 4
    config.running.llm_max_concurrent = 2
    config.running.light_context_config.context_compact_config = (
        SimpleNamespace(enabled=True, compact_threshold_ratio=0.75)
    )
    monkeypatch.setattr(
        config_module,
        "load_agent_config",
        lambda _agent_id: pytest.fail("preloaded config must be reused"),
    )
    providers = {
        "default-provider": _FakeProvider(
            enabled=True,
            get_model_info=lambda model_id: provider_module.ModelInfo(
                id=model_id,
                name=model_id,
            ),
            get_chat_model_instance=lambda model_name: (
                _FakeChatModel(f"default-provider/{model_name}")
            ),
        ),
        "fallback-provider": _FakeProvider(
            enabled=True,
            get_model_info=lambda _model_name: SimpleNamespace(
                is_free=False,
                model_type="chat",
            ),
            get_chat_model_instance=lambda model_name: (
                _FakeChatModel(f"fallback-provider/{model_name}")
            ),
        ),
    }
    monkeypatch.setattr(
        model_factory,
        "ProviderManager",
        SimpleNamespace(
            get_instance=lambda: SimpleNamespace(
                get_provider=providers.get,
            ),
        ),
    )
    retry_configs = []
    rate_limit_configs = []
    compact_thresholds = []
    thinking_levels = []

    @contextmanager
    def record_thinking_level(level, _budget=None):
        thinking_levels.append(level)
        yield

    def record_retry(model, **kwargs):
        retry_configs.append(kwargs["retry_config"])
        rate_limit_configs.append(kwargs["rate_limit_config"])
        return model

    def record_tokens(_provider_id, model, **kwargs):
        compact_thresholds.append(kwargs["compact_threshold"])
        return model

    monkeypatch.setattr(model_factory, "RetryChatModel", record_retry)
    monkeypatch.setattr(
        model_factory,
        "TokenRecordingModelWrapper",
        record_tokens,
    )
    monkeypatch.setattr(
        fallback_chat_model,
        "FallbackChatModel",
        lambda models: SimpleNamespace(models=models),
    )
    monkeypatch.setattr(
        model_factory,
        "agent_thinking_level",
        record_thinking_level,
    )

    model, _ = model_factory.create_model_and_formatter(
        agent_id="agent-1",
        agent_config=config,
    )

    assert [item.identifier for item in model.models] == [
        "default-provider/default-model",
        "fallback-provider/fallback",
    ]
    assert [item.max_retries for item in retry_configs] == [4, 4]
    assert [item.max_concurrent for item in rate_limit_configs] == [2, 2]
    assert compact_thresholds == [0.75, 0.75]
    assert thinking_levels == ["high", "high"]


def test_each_fallback_model_gets_its_own_formatter(monkeypatch):
    """Install the protocol formatter before wrapping every model."""
    config = _patched_load_agent_config("agent-1")
    config.fallback_models = [
        ModelSlotConfig(provider_id="fallback-provider", model="fallback"),
    ]
    config.fallback_policy = SimpleNamespace(
        enabled=True,
        target_scope="any",
    )
    monkeypatch.setattr(
        config_module,
        "load_agent_config",
        lambda _agent_id: config,
    )
    providers = {
        "default-provider": _FakeProvider(
            enabled=True,
            get_model_info=lambda model_id: provider_module.ModelInfo(
                id=model_id,
                name=model_id,
            ),
            get_chat_model_instance=lambda model_name: (
                _FakeChatModel(f"default-provider/{model_name}")
            ),
        ),
        "fallback-provider": _FakeProvider(
            enabled=True,
            get_model_info=lambda _model_name: SimpleNamespace(
                is_free=False,
                model_type="chat",
            ),
            get_chat_model_instance=lambda model_name: (
                _FakeChatModel(f"fallback-provider/{model_name}")
            ),
        ),
    }
    monkeypatch.setattr(
        model_factory,
        "ProviderManager",
        SimpleNamespace(
            get_instance=lambda: SimpleNamespace(
                get_provider=lambda provider_id: providers[provider_id],
            ),
        ),
    )
    installed = []

    def install(model, provider_id=None, *, model_info=None):
        del model_info
        installed.append((model.identifier, provider_id))
        return f"formatter:{model.identifier}"

    monkeypatch.setattr(model_factory, "_install_model_formatter", install)
    monkeypatch.setattr(
        fallback_chat_model,
        "FallbackChatModel",
        lambda models: SimpleNamespace(models=models),
    )

    model, formatter = model_factory.create_model_and_formatter(
        agent_id="agent-1",
    )

    assert [item.identifier for item in model.models] == [
        "default-provider/default-model",
        "fallback-provider/fallback",
    ]
    assert formatter == "formatter:default-provider/default-model"
    assert installed == [
        ("default-provider/default-model", "default-provider"),
        ("fallback-provider/fallback", "fallback-provider"),
    ]


def test_model_override_disables_persisted_fallback_chain(monkeypatch):
    """Per-request and subagent overrides use only the selected model."""
    config = _patched_load_agent_config("agent-1")
    config.fallback_models = [
        ModelSlotConfig(provider_id="fallback-provider", model="fallback"),
    ]
    config.fallback_policy = SimpleNamespace(
        enabled=True,
        target_scope="any",
    )
    monkeypatch.setattr(
        config_module,
        "load_agent_config",
        lambda _agent_id: config,
    )
    providers = {
        "override-provider": _FakeProvider(
            enabled=True,
            get_model_info=lambda model_id: provider_module.ModelInfo(
                id=model_id,
                name=model_id,
            ),
            get_chat_model_instance=lambda model_name: (
                _FakeChatModel(f"override-provider/{model_name}")
            ),
        ),
        "fallback-provider": _FakeProvider(
            enabled=True,
            get_model_info=lambda _model_name: SimpleNamespace(
                is_free=False,
                model_type="chat",
            ),
            get_chat_model_instance=lambda model_name: (
                _FakeChatModel(f"fallback-provider/{model_name}")
            ),
        ),
    }
    monkeypatch.setattr(
        model_factory,
        "ProviderManager",
        SimpleNamespace(
            get_instance=lambda: SimpleNamespace(
                get_provider=providers.get,
            ),
        ),
    )
    fallback_calls = []
    monkeypatch.setattr(
        fallback_chat_model,
        "FallbackChatModel",
        fallback_calls.append,
    )

    model, _ = model_factory.create_model_and_formatter(
        agent_id="agent-1",
        model_slot_override={
            "provider_id": "override-provider",
            "model": "override",
        },
    )

    assert model.identifier == "override-provider/override"
    assert not fallback_calls


def test_invalid_fallback_slots_are_skipped(monkeypatch):
    """Missing providers and unknown models do not enter the chain."""
    config = _patched_load_agent_config("agent-1")
    config.fallback_models = [
        ModelSlotConfig(provider_id="missing-provider", model="missing"),
        ModelSlotConfig(provider_id="known-provider", model="unknown"),
    ]
    config.fallback_policy = SimpleNamespace(
        enabled=True,
        target_scope="any",
    )
    monkeypatch.setattr(
        config_module,
        "load_agent_config",
        lambda _agent_id: config,
    )
    providers = {
        "default-provider": _FakeProvider(
            enabled=True,
            get_model_info=lambda model_id: provider_module.ModelInfo(
                id=model_id,
                name=model_id,
            ),
            get_chat_model_instance=lambda model_name: (
                _FakeChatModel(f"default-provider/{model_name}")
            ),
        ),
        "known-provider": SimpleNamespace(
            enabled=True,
            get_model_info=lambda _model_name: None,
        ),
    }
    monkeypatch.setattr(
        model_factory,
        "ProviderManager",
        SimpleNamespace(
            get_instance=lambda: SimpleNamespace(
                get_provider=providers.get,
            ),
        ),
    )
    fallback_calls = []
    monkeypatch.setattr(
        fallback_chat_model,
        "FallbackChatModel",
        fallback_calls.append,
    )

    model, _ = model_factory.create_model_and_formatter(agent_id="agent-1")

    assert model.identifier == "default-provider/default-model"
    assert not fallback_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("require_images", [False, True])
@pytest.mark.parametrize("primary_support", [False, True])
async def test_image_memory_filters_fallbacks_and_fits_every_formatter(
    monkeypatch,
    require_images,
    primary_support,
):
    """Image jobs keep visual evidence; text jobs retain ordinary routing."""
    import base64
    from io import BytesIO
    import random

    from PIL import Image
    from agentscope.message import Base64Source, DataBlock, UserMsg
    from qwenpaw.providers.capping_formatter import _CappingOpenAIFormatter

    config = _patched_load_agent_config("agent-1")
    config.fallback_models = [
        ModelSlotConfig(provider_id="default-provider", model=name)
        for name in ("text", "unknown", "vision")
    ]
    config.fallback_policy = SimpleNamespace(enabled=True, target_scope="any")
    capabilities = {
        "default-model": primary_support,
        "text": False,
        "unknown": None,
        "vision": True,
    }

    def make_model(name):
        model = _FakeChatModel(name)
        model.formatter = _CappingOpenAIFormatter(max_bytes=1000)
        return model

    provider = _FakeProvider(
        id="default-provider",
        enabled=True,
        get_model_info=lambda name: provider_module.ModelInfo(
            id=name,
            name=name,
            supports_image=capabilities[name],
        ),
        get_chat_model_instance=make_model,
    )
    monkeypatch.setattr(
        model_factory,
        "ProviderManager",
        SimpleNamespace(
            get_instance=lambda: SimpleNamespace(
                get_provider=lambda _provider_id: provider,
            ),
        ),
    )
    monkeypatch.setattr(
        model_factory,
        "_install_model_formatter",
        _REAL_INSTALL_MODEL_FORMATTER,
    )
    monkeypatch.setattr(
        fallback_chat_model,
        "FallbackChatModel",
        lambda models: SimpleNamespace(models=models),
    )
    model, formatter = model_factory.create_model_and_formatter(
        agent_id="agent-1",
        agent_config=config,
        require_image_support=require_images,
        resize_images_to_max_bytes=True,
    )
    expected = (
        ["default-model", "vision"]
        if require_images and primary_support
        else ["default-model", "text", "unknown", "vision"]
    )
    assert [candidate.identifier for candidate in model.models] == expected
    assert all(
        candidate.formatter.resize_images_to_max_bytes
        for candidate in model.models
    )
    assert model.models[0].formatter is formatter
    image = Image.frombytes(
        "RGB",
        (32, 32),
        random.Random(8347).randbytes(3072),
    )
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    original = base64.b64encode(buffer.getvalue()).decode()
    message = UserMsg(
        name="user",
        content=[
            DataBlock(
                source=Base64Source(data=original, media_type="image/png"),
            ),
        ],
    )
    assert len(buffer.getvalue()) > 1000
    for candidate in model.models:
        if capabilities[candidate.identifier] is not True:
            continue
        formatted = await candidate.formatter.format([message])
        url = formatted[0]["content"][0]["image_url"]["url"]
        assert url.startswith("data:image/png;base64,")
        assert len(base64.b64decode(url.split(",", 1)[1])) <= 1000
    assert message.content[0].source.data == original


@pytest.mark.parametrize(
    "formatter_class",
    [
        formatter
        for formatter in (
            OpenAIChatFormatter,
            OpenAIResponseFormatter,
            AnthropicChatFormatter,
            GeminiChatFormatter,
        )
        if formatter is not None
    ],
)
def test_installs_extended_formatter_for_each_protocol(formatter_class):
    """Install QwenPaw extensions on every supported protocol family."""
    native_formatter = formatter_class()
    model = SimpleNamespace(formatter=native_formatter)

    installed = _REAL_INSTALL_MODEL_FORMATTER(model)

    assert installed is model.formatter
    assert installed is not native_formatter
    assert isinstance(installed, formatter_class)


@pytest.mark.asyncio
async def test_session_override_disabled_provider_includes_recovery_hint(
    monkeypatch,
):
    """Disabled saved session provider includes /model reset guidance."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    global_slot = ModelSlotConfig(
        provider_id=f"global-provider",
        model=f"global-model",
    )
    _patch_fallback_manager(monkeypatch, global_slot)
    config = AgentProfileConfig(
        id=f"agent-1",
        name=f"Agent 1",
        active_model=global_slot,
    )
    meta = {
        f"runtime_context": {
            f"model": {
                f"provider_id": f"default-provider",
                f"model": f"session-model",
            },
        },
    }
    resolved_config = await apply_chat_model_settings(config, meta)
    with pytest.raises(ProviderError) as exc_info:
        model_factory.create_model_and_formatter(
            agent_id=f"agent-1",
            agent_config=resolved_config,
        )
    msg = str(exc_info.value)
    assert f"Provider 'default-provider' is disabled;" in msg
    assert f"for agent 'agent-1'. Run /model reset" in msg
    assert f"/model <provider>:<model>" in msg


@pytest.mark.asyncio
async def test_request_override_disabled_provider_omits_session_hint(
    monkeypatch,
):
    """Explicit per-request override does not suggest /model reset."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    _patch_fallback_manager(
        monkeypatch,
        ModelSlotConfig(
            provider_id=f"global-provider",
            model=f"global-model",
        ),
    )
    with pytest.raises(ProviderError) as exc_info:
        model_factory.create_model_and_formatter(
            agent_id=f"agent-1",
            model_slot_override=f"default-provider:override-model",
        )
    assert f"/model reset" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_session_override_missing_provider_includes_recovery_hint(
    monkeypatch,
):
    """Removed saved session provider includes /model reset guidance."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    manager = SimpleNamespace(
        active_model=None,
        get_provider=lambda _pid: None,
        get_active_model=lambda: None,
    )
    monkeypatch.setattr(ProviderManager, f"get_instance", lambda: manager)
    monkeypatch.setattr(
        model_factory,
        f"ProviderManager",
        SimpleNamespace(get_instance=lambda: manager),
    )
    config = AgentProfileConfig(id=f"agent-1", name=f"Agent 1")
    meta = {
        f"runtime_context": {
            f"model": {
                f"provider_id": f"removed-provider",
                f"model": f"old-model",
            },
        },
    }
    resolved = await apply_chat_model_settings(config, meta)
    with pytest.raises(ProviderError) as exc_info:
        model_factory.create_model_and_formatter(
            agent_id=f"agent-1",
            agent_config=resolved,
        )
    msg = str(exc_info.value)
    assert f"Provider 'removed-provider' not found." in msg
    assert f"Run /model reset" in msg


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (f"model_id", f"expected_exc", f"expected_snippet"),
    [
        (f"deleted-model", ModelNotFoundException, f"not found"),
        (f"decision-model", ProviderError, f"not a chat model"),
    ],
)
async def test_session_override_invalid_model_includes_recovery_hint(
    monkeypatch,
    model_id,
    expected_exc,
    expected_snippet,
):
    """Removed or non-chat saved session models include /model reset hint."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    provider = OpenAIProvider(
        id=f"demo",
        name=f"Demo",
        api_key=f"sk-test",
        models=[
            ModelInfo(
                id=f"decision-model",
                name=f"Decision",
                model_type=f"decision",
            ),
            ModelInfo(id=f"chat-model", name=f"Chat"),
        ],
    )
    manager = SimpleNamespace(
        active_model=None,
        get_provider=lambda pid: provider if pid == f"demo" else None,
        get_active_model=lambda: None,
    )
    monkeypatch.setattr(ProviderManager, f"get_instance", lambda: manager)
    monkeypatch.setattr(
        model_factory,
        f"ProviderManager",
        SimpleNamespace(get_instance=lambda: manager),
    )
    config = AgentProfileConfig(id=f"agent-1", name=f"Agent 1")
    meta = {
        f"runtime_context": {
            f"model": {f"provider_id": f"demo", f"model": model_id},
        },
    }
    resolved = await apply_chat_model_settings(config, meta)
    with pytest.raises(expected_exc) as exc_info:
        model_factory.create_model_and_formatter(
            agent_id=f"agent-1",
            agent_config=resolved,
        )
    msg = str(exc_info.value)
    assert expected_snippet in msg
    assert f"Run /model reset" in msg


@pytest.mark.asyncio
async def test_session_override_unavailable_hub_model_includes_recovery_hint(
    monkeypatch,
):
    """Unavailable Hub saved session model includes /model reset hint."""
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
    monkeypatch.setattr(
        hub_managed,
        f"directory",
        lambda: {f"models": []},
    )
    config = AgentProfileConfig(id=f"agent-1", name=f"Agent 1")
    meta = {
        f"runtime_context": {
            f"model": {
                f"provider_id": hub_managed.PROVIDER_ID,
                f"model": f"retired-org-model",
            },
        },
    }
    resolved = await apply_chat_model_settings(config, meta)
    with pytest.raises(hub_managed.HubModelUnavailableError) as exc_info:
        model_factory.create_model_and_formatter(
            agent_id=f"agent-1",
            agent_config=resolved,
        )
    msg = str(exc_info.value)
    assert f"Organization model is no longer available" in msg
    assert f"Run /model reset" in msg


def test_convert_model_exception_preserves_provider_and_not_found_errors():
    """ProviderError and ModelNotFoundException are not wrapped or cut."""
    long_provider = f"custom-enterprise-provider-identifier-east"
    long_agent = f"production-assistant-workspace-01"
    raw = ProviderError(
        message=(
            f"Provider '{long_provider}' is disabled; choose another model "
            f"for agent '{long_agent}'. Run /model reset to use the agent "
            f"default, or /model <provider>:<model> to switch."
        ),
    )
    assert len(raw.message) > 200
    converted = convert_model_exception(raw)
    assert converted is raw
    assert converted.error_code == f"PROVIDER_ERROR"
    assert converted.message == raw.message

    missing = ModelNotFoundException(model_name=f"demo/deleted")
    assert convert_model_exception(missing) is missing
