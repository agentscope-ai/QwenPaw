# -*- coding: utf-8 -*-
# pylint: disable=protected-access
# flake8: noqa: E501
"""Config-tree resolution: env fallbacks, request overrides, turn limits."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from models import config
from models import image as image_models
from models.config import (
    DEFAULT_MAINLINE_MAX_MODEL_TURNS,
    DEFAULT_SPECIALIST_MAX_MODEL_TURNS,
    get_mainline_max_model_turns,
    get_specialist_max_model_turns,
    scale_mainline_max_model_turns,
)
from models.image.base import _mask_key as mask_image_api_key
from models.image.dashscope_provider import DashScopeImageModel
from models.image.openai_provider import OpenAIImageModel

pytestmark = pytest.mark.unit


def test_image_api_key_mask_never_reveals_a_secret_fragment() -> None:
    secret = "sk-sensitive-prefix-and-private-suffix"

    assert mask_image_api_key(secret) == "[redacted]"
    assert mask_image_api_key("") == "(empty)"


def _patch_user_config(monkeypatch, data: dict) -> None:
    monkeypatch.setattr(config, "_get_user_config", lambda: data)


@contextmanager
def _tool_configs(configs: dict | None = None):
    token = config.set_request_tool_configs(configs or {})
    try:
        yield
    finally:
        config.reset_request_tool_configs(token)


# ---------------------------------------------------------------------------
# Image backend selection and concurrency
# ---------------------------------------------------------------------------


def test_image_tool_allows_clearing_key_to_use_environment(
    monkeypatch,
) -> None:
    manifest = Path(__file__).resolve().parents[3] / "plugin.json"
    tools = json.loads(manifest.read_text(encoding="utf-8"))["meta"]["tools"]
    name = config.CREATOR_IMAGE_CONFIG_TOOL
    tool = next(item for item in tools if item["name"] == name)
    key = next(f for f in tool["config_fields"] if f["name"] == "api_key")
    assert key["type"] == "password"
    assert not key["required"]

    _patch_user_config(monkeypatch, {})
    monkeypatch.delenv("OPENAI_IMAGE_API_KEY", raising=False)
    monkeypatch.setenv("IMAGE_API_KEY", "env-key")
    with _tool_configs({name: {"api_key": ""}}):
        assert OpenAIImageModel.from_config().api_key == "env-key"
    with _tool_configs({name: {"api_key": "tool-key"}}):
        assert OpenAIImageModel.from_config().api_key == "tool-key"


def test_generic_qwen_image_env_selects_dashscope_and_is_consumed(
    monkeypatch,
) -> None:
    for name in (
        "IMAGE_MODEL",
        "DASHSCOPE_IMAGE_API_KEY",
        "DASHSCOPE_IMAGE_BASE_URL",
        "DASHSCOPE_IMAGE_MODEL_NAME",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("IMAGE_API_KEY", "generic-image-key")
    monkeypatch.setenv(
        "IMAGE_BASE_URL",
        "https://workspace.example/api/v1/services/aigc/multimodal-generation/generation",
    )
    monkeypatch.setenv("IMAGE_MODEL_NAME", "qwen-image-2.0-pro")
    with _tool_configs():
        assert image_models.get_image_backend() == "DASHSCOPE"
        provider = image_models.get_image_model()
        assert provider.api_key == "generic-image-key"
        assert provider.model_name == "qwen-image-2.0-pro"
        assert provider.generation_url.endswith(
            "/multimodal-generation/generation",
        )


def test_explicit_image_backend_still_wins(monkeypatch) -> None:
    monkeypatch.setenv("IMAGE_MODEL", "OPENAI")
    monkeypatch.setenv("IMAGE_MODEL_NAME", "qwen-image-2.0-pro")
    assert image_models.get_image_backend() == "OPENAI"


def test_saved_minimax_image_protocol_outranks_image_model_env(
    monkeypatch,
) -> None:
    """A saved MiniMax config must survive an ``IMAGE_MODEL`` deploy var.

    This drives ``request_tool_configs``, the writer behind the highest
    priority selector. It carried its own copy of the protocol rule, so
    adding MiniMax left this path returning nothing and the env var
    below picked OpenAI, which sent the MiniMax key and model to
    ``/v1/images/generations``. The connection test still passed because
    it reads the protocol through a separate branch, so the failure only
    surfaced at generation time.
    """
    from api import model_routes
    from api.model_routes import _defaults
    from schemas.models import ImageConfig

    monkeypatch.setenv("IMAGE_MODEL", "OPENAI")
    defaults = _defaults()
    monkeypatch.setattr(
        model_routes,
        "load_model_config",
        lambda: defaults.model_copy(
            update={
                "image": ImageConfig(
                    enabled=True,
                    protocol="MiniMax（国内站）",
                    model_name="image-01",
                    api_key="sk-minimax",
                    base_url="https://api.minimax.cn",
                ),
            },
        ),
    )

    configs = model_routes.request_tool_configs()

    tool_cfg = configs[config.CREATOR_IMAGE_CONFIG_TOOL]
    assert tool_cfg["_image_backend"] == "MINIMAX"
    with _tool_configs(configs):
        assert isinstance(
            image_models.get_image_model(),
            image_models.MiniMaxImageModel,
        )


def test_every_image_protocol_resolves_to_a_registered_provider() -> None:
    """Keep the protocol list and the provider registry from drifting.

    An unmapped label makes ``request_tool_configs`` omit the selector
    and lets ``IMAGE_MODEL`` win; a label mapped to an unregistered key
    falls back to OpenAI. Neither shows up in a connection test, so the
    whole list is asserted here.
    """
    # Mirrors IMAGE_PROTOCOLS in ui/.../creator/ModelConfigModal.tsx.
    from models.image import _PROVIDERS

    image_protocols = (
        "OpenAI 协议",
        "DashScope（百炼）",
        "Google Gemini",
        "Volcano Engine（火山引擎）",
        "Black Forest Labs（FLUX）",
        "Ideogram",
        "MiniMax（国内站）",
        "MiniMax（国际站）",
        "Aliyun Token Plan",
    )

    unresolved = {
        label: image_models.image_backend_for_protocol(label)
        for label in image_protocols
        if image_models.image_backend_for_protocol(label) not in _PROVIDERS
    }

    assert unresolved == {}


def test_persisted_image_backend_log_never_contains_api_key(
    monkeypatch,
) -> None:
    secret = "sk-creator-must-never-reach-logs"
    _patch_user_config(
        monkeypatch,
        {
            "image": {
                "enabled": True,
                "protocol": "DashScope（百炼）",
                "model_name": "qwen-image-2.0-pro",
                "base_url": "https://workspace.example/api/v1",
                "api_key": secret,
            },
        },
    )
    monkeypatch.delenv("IMAGE_MODEL", raising=False)
    emitted: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        image_models.logger,
        "info",
        lambda *args, **_kwargs: emitted.append(args),
    )

    assert image_models.get_image_backend() == "DASHSCOPE"
    assert secret not in repr(emitted)
    assert "workspace.example" in repr(emitted)


def test_unconfigured_concurrency_follows_the_scheduler_dispatch_cap(
    monkeypatch,
) -> None:
    """The provider semaphore must not default below media_parallelism.

    A silent 1-slot default serialized renders behind model_slot("image")
    while the work graph showed parallel RUNNING nodes (field runs
    2026-08-06/07); the fix couples the default to the scheduler's cap.
    """

    for name in (
        "DASHSCOPE_IMAGE_CONCURRENCY",
        "OPENAI_IMAGE_CONCURRENCY",
        "IMAGE_CONCURRENCY",
    ):
        monkeypatch.delenv(name, raising=False)
    expected = config.get_media_parallelism()
    assert expected >= 5  # the new dispatch-cap default
    assert DashScopeImageModel.from_config().concurrency == expected
    assert OpenAIImageModel.from_config().concurrency == expected


def test_qwen_image3_uses_long_multireference_timeout_by_default(
    monkeypatch,
) -> None:
    for name in (
        "DASHSCOPE_IMAGE_TIMEOUT",
        "IMAGE_TIMEOUT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DASHSCOPE_IMAGE_MODEL_NAME", "qwen-image-3.0-pro")
    with _tool_configs():
        assert DashScopeImageModel.from_config().timeout == 900

    monkeypatch.setenv("DASHSCOPE_IMAGE_MODEL_NAME", "qwen-image-2.0-pro")
    with _tool_configs():
        # Other DashScope families stay on the shared 480s baseline.
        assert DashScopeImageModel.from_config().timeout == 480


# ---------------------------------------------------------------------------
# Video concurrency and endpoint URLs
# ---------------------------------------------------------------------------


def test_unconfigured_video_concurrency_follows_the_scheduler_dispatch_cap(
    monkeypatch,
) -> None:
    """The video semaphore must not default below media_parallelism.

    The old module-level VIDEO_CONCURRENCY snapshot defaulted to 1,
    serializing renders behind model_slot("video") exactly like the
    image 1-slot default did; the fix couples the default to the
    scheduler's cap.
    """

    monkeypatch.delenv("VIDEO_CONCURRENCY", raising=False)
    expected = config.get_media_parallelism()
    assert expected >= 5  # the dispatch-cap default
    assert config.get_video_concurrency() == expected


def test_wan_video_urls_accept_api_root_or_full_endpoint(monkeypatch) -> None:
    monkeypatch.setattr(config, "get_video_backend", lambda: "wan")
    monkeypatch.setattr(
        config,
        "get_video_base_url",
        lambda: "https://workspace.example/api/v1",
    )
    assert (
        config.get_video_submit_url()
        == "https://workspace.example/api/v1/services/aigc/video-generation/video-synthesis"
    )
    assert (
        config.get_video_task_url("task-1")
        == "https://workspace.example/api/v1/tasks/task-1"
    )

    # A fully-qualified submit endpoint must not gain a duplicate path.
    endpoint = "https://workspace.example/api/v1/services/aigc/video-generation/video-synthesis"
    monkeypatch.setattr(config, "get_video_base_url", lambda: endpoint)
    assert config.get_video_submit_url() == endpoint
    assert (
        config.get_video_task_url("task-2")
        == "https://workspace.example/api/v1/tasks/task-2"
    )


@pytest.mark.parametrize(
    "model_name",
    ["wan2.7", "wan3.0-video", "kling/kling-v3-video-generation"],
)
def test_bailian_video_models_accept_legacy_and_workspace_api_roots(
    monkeypatch,
    patch_attributes,
    model_name,
) -> None:
    patch_attributes(
        config,
        get_video_backend=lambda: "wan",
        get_video_model_name=lambda: model_name,
        get_video_base_url=lambda: "https://dashscope.aliyuncs.com/api/v1",
    )
    assert config.get_video_submit_url() == (
        "https://dashscope.aliyuncs.com/api/v1/"
        "services/aigc/video-generation/video-synthesis"
    )

    monkeypatch.setattr(
        config,
        "get_video_base_url",
        lambda: "https://workspace.cn-beijing.maas.aliyuncs.com/api/v1",
    )
    assert config.get_video_submit_url() == (
        "https://workspace.cn-beijing.maas.aliyuncs.com/api/v1/"
        "services/aigc/video-generation/video-synthesis"
    )
    assert config.get_video_task_url("task-wan3") == (
        "https://workspace.cn-beijing.maas.aliyuncs.com/api/v1/tasks/task-wan3"
    )


def test_video_provider_poll_interval_is_request_configurable() -> None:
    with _tool_configs(
        {config.CREATOR_VIDEO_CONFIG_TOOL: {"poll_interval_seconds": 2.5}},
    ):
        assert config.get_video_poll_interval_seconds() == 2.5


# ---------------------------------------------------------------------------
# VLM falls back to text credentials
# ---------------------------------------------------------------------------


def _clear_vlm_env(monkeypatch) -> None:
    for name in (
        "VLM_API_KEY",
        "DASHSCOPE_API_KEY",
        "VLM_BASE_URL",
        "DASHSCOPE_BASE_URL",
        "VLM_MODEL_NAME",
    ):
        monkeypatch.delenv(name, raising=False)
    _patch_user_config(monkeypatch, {})


def test_vlm_defaults_to_the_current_text_credentials_endpoint_and_model(
    monkeypatch,
) -> None:
    _clear_vlm_env(monkeypatch)
    monkeypatch.setattr(config, "get_text_api_key", lambda: "text-key")
    monkeypatch.setattr(
        config,
        "get_text_base_url",
        lambda: "https://private.example/compatible-mode/v1",
    )
    monkeypatch.setattr(config, "get_text_model_name", lambda: "qwen3.7-plus")
    with _tool_configs():
        assert config.get_vlm_api_key() == "text-key"
        assert (
            config.get_vlm_base_url()
            == "https://private.example/compatible-mode/v1"
        )
        assert config.get_vlm_model_name() == "qwen3.7-plus"
        assert (
            config.get_vlm_chat_url()
            == "https://private.example/compatible-mode/v1/chat/completions"
        )


@pytest.mark.parametrize(
    ("protocol", "configured_base_url", "model_name", "expected_url"),
    [
        (
            "Anthropic Claude",
            "https://api.anthropic.com",
            "claude-sonnet-4-20250514",
            "https://api.anthropic.com/v1/messages",
        ),
        (
            "MiniMax",
            "https://api.minimaxi.com/anthropic",
            "MiniMax-M3",
            "https://api.minimaxi.com/anthropic/v1/messages",
        ),
        (
            "Google Gemini",
            "https://generativelanguage.googleapis.com",
            "gemini-2.5-pro",
            "https://generativelanguage.googleapis.com"
            "/v1beta/models/gemini-2.5-pro:generateContent",
        ),
    ],
)
def test_vlm_chat_url_follows_the_inherited_text_protocol(
    monkeypatch,
    protocol,
    configured_base_url,
    model_name,
    expected_url,
) -> None:
    """Anthropic-style protocols post to /v1/messages, Gemini to
    :generateContent — the VLM fallback must inherit that, not assume
    OpenAI's /chat/completions."""
    _clear_vlm_env(monkeypatch)
    monkeypatch.setattr(config, "get_text_api_key", lambda: "text-key")
    monkeypatch.setattr(
        config,
        "get_text_base_url",
        lambda: configured_base_url,
    )
    monkeypatch.setattr(config, "get_text_model_name", lambda: model_name)
    monkeypatch.setattr(config, "get_text_protocol", lambda: protocol)
    with _tool_configs():
        assert config.get_vlm_protocol() == protocol
        assert config.get_vlm_chat_url() == expected_url


# ---------------------------------------------------------------------------
# Agent turn limits
# ---------------------------------------------------------------------------


def test_turn_limits_default_without_config_or_on_invalid_values(
    monkeypatch,
) -> None:
    for data in (
        {},
        {
            "agent_runtime": {
                "mainline_max_model_turns": 0,
                "specialist_max_model_turns": True,
            },
        },
    ):
        _patch_user_config(monkeypatch, data)
        assert (
            get_mainline_max_model_turns() == DEFAULT_MAINLINE_MAX_MODEL_TURNS
        )
        assert (
            get_specialist_max_model_turns()
            == DEFAULT_SPECIALIST_MAX_MODEL_TURNS
        )


def test_turn_budget_scales_with_element_count() -> None:
    # Small projects keep the configured floor.
    assert scale_mainline_max_model_turns(24, 0) == 24
    assert scale_mainline_max_model_turns(24, 5) == 24  # 8 + 15 = 23 < 24
    # Element-heavy projects raise the cap: 8 + 3 * 12 = 44.
    assert scale_mainline_max_model_turns(24, 12) == 44
    # A higher configured value is never lowered.
    assert scale_mainline_max_model_turns(64, 12) == 64
    # Negative counts (defensive) fall back to the base.
    assert scale_mainline_max_model_turns(24, -3) == 24


@pytest.mark.parametrize("case", ["encrypted", "mixed", "unavailable"])
def test_persisted_secrets_are_decoded_when_supported(
    tmp_path,
    monkeypatch,
    case,
):
    # pylint: disable=protected-access
    data = {
        "llm": {
            "api_key": "ENC:llm-key",
            "base_url": "https://example.com/v1",
        },
        "oss": {
            "access_key_secret": "ENC:oss-secret",
            "policy_api_key": "ENC:policy-key",
        },
    }
    if case == "mixed":
        data.update(
            image={"api_key": "plaintext-image-key"},
            oss={"access_key_secret": "", "policy_api_key": None},
        )
    config_file = tmp_path / "model_config.json"
    config_file.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(config, "_get_model_config_path", lambda: config_file)
    monkeypatch.setattr(
        config,
        "_SECRET_STORE_AVAILABLE",
        case != "unavailable",
    )
    monkeypatch.setattr(
        config,
        "_secret_is_encrypted",
        lambda value: value.startswith("ENC:"),
    )
    monkeypatch.setattr(config, "_secret_decrypt", lambda value: value[4:])
    expected = {
        section: {
            key: (
                value[4:]
                if case != "unavailable"
                and isinstance(value, str)
                and value.startswith("ENC:")
                else value
            )
            for key, value in fields.items()
        }
        for section, fields in data.items()
    }
    config._clear_user_config_cache()
    try:
        assert config._get_user_config() == expected
    finally:
        config._clear_user_config_cache()


def test_live_operation_defaults_on_and_persisted_disable_wins(
    tmp_path,
    monkeypatch,
):
    """Enabled by default (no settings UI exists yet to turn it on), while
    persisted config remains the authoritative off-switch over environment."""
    # pylint: disable=protected-access
    config_path = tmp_path / "model_config.json"
    monkeypatch.setenv("CREATOR_MODEL_CONFIG_PATH", str(config_path))
    monkeypatch.delenv("CREATOR_LIVE_OPERATION_ENABLED", raising=False)
    monkeypatch.delenv("CREATOR_COMPUTER_USE_ENABLED", raising=False)
    config._clear_user_config_cache()
    try:
        assert config.get_live_operation_enabled() is True
        assert config.get_computer_use_enabled() is False

        monkeypatch.setenv("CREATOR_LIVE_OPERATION_ENABLED", "0")
        assert config.get_live_operation_enabled() is False

        config_path.write_text(
            '{"live_operation":{"enabled":"false"}}',
            encoding="utf-8",
        )
        monkeypatch.setenv("CREATOR_LIVE_OPERATION_ENABLED", "1")
        config._clear_user_config_cache()
        assert config.get_live_operation_enabled() is False
    finally:
        config._clear_user_config_cache()


def test_chat_temperature_drops_seeded_and_learned_models() -> None:
    """A seeded model omits temperature up front; any other model omits it
    only after a provider refusal has been learned at runtime."""
    # pylint: disable=protected-access
    from models.model_capability_cache import get_capability_cache

    cache = get_capability_cache()
    key = config._temperature_capability_key("brand-new-model")
    cache.clear(key)
    try:
        # Seeded: the whole Kimi K2/K3 family is dropped without any prior
        # request, and the match tolerates whitespace and letter case.
        for seeded in (
            "kimi-k3",
            "kimi-k2.6",
            "kimi-k2.7",
            "kimi-k2.7-code",
            " Kimi-K2.5 ",
        ):
            assert config.chat_temperature(seeded, 0.2) is None, seeded
        # An unknown model keeps the sampling default until it is learned.
        assert config.chat_temperature("brand-new-model", 0.2) == 0.2
        config.learn_temperature_unsupported("brand-new-model")
        assert config.chat_temperature("brand-new-model", 0.2) is None
        # Learning is per-model: an unrelated model is untouched.
        assert config.chat_temperature("qwen3.7-plus", 0.2) == 0.2
    finally:
        cache.clear(key)


def test_is_temperature_unsupported_error_matches_provider_refusals() -> None:
    assert config.is_temperature_unsupported_error(
        "Parameter 'temperature'=0.2 is not supported for kimi-k3 model",
    )
    assert config.is_temperature_unsupported_error(
        "temperature is unsupported by this endpoint",
    )
    # Moonshot direct calls phrase the refusal as an invalid temperature.
    assert config.is_temperature_unsupported_error(
        "Invalid temperature: this model uses a fixed sampling temperature",
    )
    # Mentions temperature but is not a refusal of the parameter itself.
    assert not config.is_temperature_unsupported_error(
        "temperature must be a positive number",
    )
    # Unrelated failures must not be misclassified.
    assert not config.is_temperature_unsupported_error(
        "429 Too Many Requests: rate limit exceeded",
    )
    # ``invalid_request_error`` is a generic 400 wrapper: one that merely
    # echoes ``temperature`` (or pairs it with an unrelated ``invalid``) must
    # not be learned as a refusal, or the model silently loses temperature.
    assert not config.is_temperature_unsupported_error(
        '{"error": {"type": "invalid_request_error", '
        '"message": "temperature must be <= 2.0"}}',
    )
    assert not config.is_temperature_unsupported_error(
        "temperature is fine but your max_tokens is invalid",
    )


def test_persisted_grounding_disabled_wins_over_enabled_environment(
    tmp_path,
    monkeypatch,
):
    config_path = tmp_path / "model_config.json"
    config_path.write_text('{"grounding":{"enabled":false}}', encoding="utf-8")
    monkeypatch.setenv("CREATOR_MODEL_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("WEB_GROUNDING_ENABLED", "1")
    config._clear_user_config_cache()

    try:
        assert config.get_web_grounding_enabled() is False
    finally:
        config._clear_user_config_cache()


def test_runtime_reads_decrypt_persisted_search_provider_keys(
    tmp_path,
    monkeypatch,
    patch_attributes,
):
    """Encrypted-at-rest search keys must decrypt on the runtime read path."""
    config_path = tmp_path / "model_config.json"
    config_path.write_text(
        '{"grounding":{"tavily_api_key":"ENC:tvly","serper_api_key":"ENC:serper"}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("CREATOR_MODEL_CONFIG_PATH", str(config_path))
    for name in (
        "TAVILY_API_KEY",
        "WEB_GROUNDING_TAVILY_API_KEY",
        "SERPER_API_KEY",
        "WEB_GROUNDING_SERPER_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    patch_attributes(
        config,
        _SECRET_STORE_AVAILABLE=True,
        _secret_is_encrypted=lambda value: value.startswith("ENC:"),
        _secret_decrypt=lambda value: f"decrypted-{value.removeprefix('ENC:')}",
    )
    config._clear_user_config_cache()

    try:
        assert config.get_web_grounding_tavily_api_key() == "decrypted-tvly"
        assert config.get_web_grounding_serper_api_key() == "decrypted-serper"
    finally:
        config._clear_user_config_cache()


def test_grounding_reuses_creator_llm_by_default(monkeypatch):
    monkeypatch.setattr(config, "get_text_api_key", lambda: "llm-key")
    monkeypatch.setattr(
        config,
        "get_text_base_url",
        lambda: "https://llm.example.test/v1",
    )
    monkeypatch.setattr(config, "get_text_model_name", lambda: "qwen-test")
    token = config.set_request_tool_configs(
        {
            config.CREATOR_GROUNDING_CONFIG_TOOL: {
                "enabled": True,
                "reuse_llm": True,
            },
        },
    )
    try:
        assert config.get_web_grounding_model_api_key() == "llm-key"
        assert (
            config.get_web_grounding_model_base_url()
            == "https://llm.example.test/v1"
        )
        assert config.get_web_grounding_model_name() == "qwen-test"
    finally:
        config.reset_request_tool_configs(token)


def test_grounding_can_override_creator_llm():
    token = config.set_request_tool_configs(
        {
            config.CREATOR_GROUNDING_CONFIG_TOOL: {
                "enabled": True,
                "reuse_llm": False,
                "api_key": "grounding-key",
                "base_url": "https://grounding.example.test/v1",
                "model": "grounding-qwen",
            },
        },
    )
    try:
        assert config.get_web_grounding_model_api_key() == "grounding-key"
        assert (
            config.get_web_grounding_model_base_url()
            == "https://grounding.example.test/v1"
        )
        assert config.get_web_grounding_model_name() == "grounding-qwen"
    finally:
        config.reset_request_tool_configs(token)


def test_grounding_search_and_validation_models_are_independent(monkeypatch):
    monkeypatch.setattr(config, "get_vlm_api_key", lambda: "verifier-key")
    monkeypatch.setattr(
        config,
        "get_vlm_base_url",
        lambda: "https://vision.example.test/v1",
    )
    monkeypatch.setattr(config, "get_vlm_model_name", lambda: "generic-vlm")
    token = config.set_request_tool_configs(
        {
            config.CREATOR_GROUNDING_CONFIG_TOOL: {
                "enabled": True,
                "validation_source": "vlm",
                "search_reuse_llm": False,
                "search_api_key": "search-key",
                "search_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "search_model": "qwen3.7-plus",
                "search_protocol": "DashScope（百炼）",
            },
        },
    )
    try:
        assert config.get_web_grounding_model_api_key() == "verifier-key"
        assert config.get_web_grounding_model_name() == "generic-vlm"
        assert config.get_web_grounding_search_api_key() == "search-key"
        assert config.get_web_grounding_search_model_name() == "qwen3.7-plus"
    finally:
        config.reset_request_tool_configs(token)


def test_grounding_runtime_policy_does_not_read_environment(monkeypatch):
    policy = (
        (
            "WEB_GROUNDING_TIMEOUT_SECONDS",
            config.get_web_grounding_timeout_seconds,
            60,
        ),
        ("WEB_GROUNDING_MAX_SOURCES", config.get_web_grounding_max_sources, 6),
        (
            "WEB_GROUNDING_VERIFICATION_MAX_ATTEMPTS",
            config.get_web_grounding_verification_max_attempts,
            3,
        ),
    )
    for env_name, _getter, _expected in policy:
        monkeypatch.setenv(env_name, "999")

    assert [
        (env_name, getter()) for env_name, getter, _expected in policy
    ] == [(env_name, expected) for env_name, _getter, expected in policy]


def test_grounding_protocol_follows_the_borrowed_credential(
    tmp_path,
    monkeypatch,
    patch_attributes,
):
    """The verifier's wire format belongs to the key it spends.

    Reproduced from the review: a grounding section pointed at the LLM's Token
    Plan credential was judged by the VLM section's protocol, so the crop went
    to the model-bound Bailian upload that a Token Plan key cannot use
    (``getPolicy`` answers 401) and the request was assembled for a wire format
    the endpoint does not speak. Editing the unrelated VLM section was the only
    way to change either decision.
    """
    config_path = tmp_path / "model_config.json"
    config_path.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CREATOR_MODEL_CONFIG_PATH", str(config_path))
    for name in (
        "WEB_GROUNDING_VALIDATION_SOURCE",
        "WEB_GROUNDING_LLM_PROTOCOL",
        "WEB_GROUNDING_VLM_PROTOCOL",
    ):
        monkeypatch.delenv(name, raising=False)
    patch_attributes(
        config,
        get_text_protocol=lambda: "Aliyun Token Plan",
        get_vlm_protocol=lambda: "DashScope Qwen-VL",
    )
    config._clear_user_config_cache()

    try:
        monkeypatch.setenv("WEB_GROUNDING_VALIDATION_SOURCE", "llm")
        assert config.get_web_grounding_model_protocol() == "Aliyun Token Plan"
        monkeypatch.setenv("WEB_GROUNDING_VALIDATION_SOURCE", "vlm")
        assert config.get_web_grounding_model_protocol() == "DashScope Qwen-VL"
        # A section that names its own credential answers for its protocol.
        monkeypatch.setenv("WEB_GROUNDING_VALIDATION_SOURCE", "custom")
        monkeypatch.setenv("WEB_GROUNDING_LLM_PROTOCOL", "OpenAI Compatible")
        assert config.get_web_grounding_model_protocol() == "OpenAI Compatible"
    finally:
        config._clear_user_config_cache()
