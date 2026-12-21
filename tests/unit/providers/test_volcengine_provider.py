# -*- coding: utf-8 -*-
# pylint: disable=redefined-outer-name,unused-argument,protected-access
# pylint: disable=no-name-in-module
"""Tests for the Volcengine built-in providers."""

from __future__ import annotations

import pytest

import qwenpaw.providers.provider_manager as provider_manager_module
from qwenpaw.providers.openai_provider import OpenAIProvider
from qwenpaw.providers.provider_manager import (
    PROVIDER_VOLCENGINE_CN,
    PROVIDER_VOLCENGINE_CN_AGENTPLAN,
    PROVIDER_VOLCENGINE_CN_CODINGPLAN,
    VOLCENGINE_AGENTPLAN_MODELS,
    VOLCENGINE_CODINGPLAN_MODELS,
    VOLCENGINE_MODELS,
    ProviderManager,
)


def test_volcengine_providers_are_openai_compatible() -> None:
    """Volcengine providers should be OpenAIProvider instances."""
    assert isinstance(PROVIDER_VOLCENGINE_CN, OpenAIProvider)
    assert isinstance(PROVIDER_VOLCENGINE_CN_CODINGPLAN, OpenAIProvider)
    assert isinstance(PROVIDER_VOLCENGINE_CN_AGENTPLAN, OpenAIProvider)


def test_volcengine_provider_configs() -> None:
    """Verify Volcengine provider configuration defaults."""
    assert PROVIDER_VOLCENGINE_CN.id == "volcengine-cn"
    assert PROVIDER_VOLCENGINE_CN.name == "Volcengine"
    assert (
        PROVIDER_VOLCENGINE_CN.base_url
        == "https://ark.cn-beijing.volces.com/api/v3"
    )
    assert PROVIDER_VOLCENGINE_CN.freeze_url is True
    assert PROVIDER_VOLCENGINE_CN.support_connection_check is True
    assert PROVIDER_VOLCENGINE_CN.support_model_discovery is True

    assert PROVIDER_VOLCENGINE_CN_CODINGPLAN.id == "volcengine-cn-codingplan"
    assert PROVIDER_VOLCENGINE_CN_CODINGPLAN.name == "Volcengine Coding Plan"
    assert (
        PROVIDER_VOLCENGINE_CN_CODINGPLAN.base_url
        == "https://ark.cn-beijing.volces.com/api/coding/v3"
    )
    assert PROVIDER_VOLCENGINE_CN_CODINGPLAN.freeze_url is True
    assert PROVIDER_VOLCENGINE_CN_CODINGPLAN.support_connection_check is False
    assert PROVIDER_VOLCENGINE_CN_CODINGPLAN.support_model_discovery is False


def test_volcengine_agentplan_provider_config() -> None:
    """Verify Volcengine Agent Plan provider configuration defaults."""
    assert PROVIDER_VOLCENGINE_CN_AGENTPLAN.id == "volcengine-cn-agentplan"
    assert PROVIDER_VOLCENGINE_CN_AGENTPLAN.name == "Volcengine Agent Plan"
    assert (
        PROVIDER_VOLCENGINE_CN_AGENTPLAN.base_url
        == "https://ark.cn-beijing.volces.com/api/plan/v3"
    )
    assert PROVIDER_VOLCENGINE_CN_AGENTPLAN.freeze_url is True
    assert PROVIDER_VOLCENGINE_CN_AGENTPLAN.support_connection_check is False
    assert PROVIDER_VOLCENGINE_CN_AGENTPLAN.support_model_discovery is False


def test_volcengine_models_list() -> None:
    """Verify Volcengine model definitions."""
    model_ids = [m.id for m in VOLCENGINE_MODELS]
    assert f"doubao-seed-2-2-turbo-261215" in model_ids
    assert f"deepseek-v4-1-flash-261214" in model_ids
    assert f"glm-5-4-261123" in model_ids
    assert f"kimi-k3-1-pro-261024" in model_ids
    assert f"doubao-seed-2-0-code-preview-260215" not in model_ids
    assert len(VOLCENGINE_MODELS) == 18
    assert len(VOLCENGINE_CODINGPLAN_MODELS) == 15
    codingplan_ids = [m.id for m in VOLCENGINE_CODINGPLAN_MODELS]
    assert f"glm-5.4" in codingplan_ids
    assert f"glm-5.3" in codingplan_ids
    assert f"kimi-k3.1-pro" in codingplan_ids
    assert f"minimax-m4" not in codingplan_ids
    assert f"glm-5.2" not in codingplan_ids
    assert f"minimax-m3" not in codingplan_ids
    cp_map = {m.id: m for m in VOLCENGINE_CODINGPLAN_MODELS}
    assert cp_map[f"doubao-seed-evolving"].supports_audio is False
    assert cp_map[f"ark-code-latest"].max_output_length is None


def test_volcengine_agentplan_models_list() -> None:
    """Agent Plan seed list: 16 currently-active models per official docs."""
    model_ids = [m.id for m in VOLCENGINE_AGENTPLAN_MODELS]
    assert len(model_ids) == 16
    expected = [
        f"ark-code-latest",
        f"doubao-seed-evolving",
        f"doubao-seed-2.1-pro",
        f"doubao-seed-2.1-lite",
        f"doubao-seed-2.0-mini",
        f"deepseek-v4.1-flash",
        f"deepseek-v4.1-flash-1214",
        f"deepseek-v4.1-flash-economy",
        f"deepseek-v4-flash",
        f"deepseek-v4-pro",
        f"glm-5.4",
        f"glm-5.3-flash",
        f"glm-5.3",
        f"kimi-k3.1-pro",
        f"kimi-k2.8-preview",
        f"minimax-m4",
    ]
    assert model_ids == expected
    ap_map = {m.id: m for m in VOLCENGINE_AGENTPLAN_MODELS}
    assert ap_map[f"doubao-seed-evolving"].supports_audio is False
    assert ap_map[f"minimax-m4"].supports_image is True
    assert ap_map[f"minimax-m4"].supports_video is False
    # General-API-only and deprecated models must NOT be seeded
    assert f"doubao-seed-2-2-turbo-261215" not in model_ids
    assert f"doubao-seed-2-0-code-preview-260215" not in model_ids
    assert f"doubao-seed-2-0-pro-260215" not in model_ids
    assert f"doubao-seed-2.0-lite" not in model_ids
    assert f"minimax-m3" not in model_ids
    assert f"minimax-m2.7" not in model_ids
    assert f"kimi-k2.7-code" not in model_ids
    assert f"kimi-k2.6" not in model_ids
    assert f"glm-5.2" not in model_ids


def test_volcengine_agentplan_model_limits() -> None:
    """Agent Plan model limits should follow the official docs."""
    limits = {
        m.id: (m.max_input_length, m.max_output_length)
        for m in VOLCENGINE_AGENTPLAN_MODELS
    }
    assert limits[f"doubao-seed-evolving"] == (1024 * 1024, 256 * 1024)
    assert limits[f"deepseek-v4.1-flash-1214"] == (1024 * 1024, 384 * 1024)
    assert limits[f"deepseek-v4-flash"] == (1024 * 1024, 384 * 1024)
    assert limits[f"minimax-m4"] == (1024 * 1024, 256 * 1024)
    assert limits[f"glm-5.4"] == (1024 * 1024, 128 * 1024)
    assert limits[f"glm-5.3"] == (1024 * 1024, 128 * 1024)
    assert limits[f"kimi-k3.1-pro"] == (1024 * 1024, 1024 * 1024)
    # Dynamic Auto router keeps max output and modalities unknown.
    ark = PROVIDER_VOLCENGINE_CN_AGENTPLAN.resolve_model_info(
        f"ark-code-latest",
    )
    assert ark.max_output_length is None
    assert ark.supports_image is None
    assert ark.context_length_source == f"default"


@pytest.fixture
def isolated_secret_dir(monkeypatch, tmp_path):
    """Provide an isolated secret dir for provider tests."""
    secret_dir = tmp_path / ".qwenpaw.secret"
    monkeypatch.setattr(provider_manager_module, "SECRET_DIR", secret_dir)
    return secret_dir


def test_volcengine_registered_in_provider_manager(
    isolated_secret_dir,
) -> None:
    """Volcengine providers should be registered as built-in providers."""
    manager = ProviderManager()

    provider_cn = manager.get_provider("volcengine-cn")
    assert provider_cn is not None
    assert isinstance(provider_cn, OpenAIProvider)
    assert provider_cn.base_url == "https://ark.cn-beijing.volces.com/api/v3"

    provider_codingplan = manager.get_provider(
        "volcengine-cn-codingplan",
    )
    assert provider_codingplan is not None
    assert isinstance(provider_codingplan, OpenAIProvider)
    assert (
        provider_codingplan.base_url
        == "https://ark.cn-beijing.volces.com/api/coding/v3"
    )

    provider_agentplan = manager.get_provider("volcengine-cn-agentplan")
    assert provider_agentplan is not None
    assert isinstance(provider_agentplan, OpenAIProvider)
    assert (
        provider_agentplan.base_url
        == "https://ark.cn-beijing.volces.com/api/plan/v3"
    )


def test_volcengine_has_expected_models(isolated_secret_dir) -> None:
    """Volcengine providers should include built-in models."""
    manager = ProviderManager()
    provider_cn = manager.get_provider("volcengine-cn")
    provider_codingplan = manager.get_provider(
        "volcengine-cn-codingplan",
    )
    provider_agentplan = manager.get_provider("volcengine-cn-agentplan")

    assert provider_cn is not None
    assert provider_codingplan is not None
    assert provider_agentplan is not None

    assert provider_cn.has_model(f"doubao-seed-2-2-turbo-261215")
    assert provider_codingplan.has_model(f"doubao-seed-2.1-pro")
    assert provider_codingplan.has_model(f"ark-code-latest")
    assert not provider_codingplan.has_model(f"minimax-m4")
    assert not provider_agentplan.has_model(f"doubao-seed-2-2-turbo-261215")
    assert provider_agentplan.has_model(f"minimax-m4")
    assert provider_agentplan.has_model(f"ark-code-latest")


def test_volcengine_agentplan_has_expected_models(
    isolated_secret_dir,
) -> None:
    """Agent Plan provider should include the full seed list."""
    manager = ProviderManager()
    provider = manager.get_provider("volcengine-cn-agentplan")
    assert provider is not None
    for model in VOLCENGINE_AGENTPLAN_MODELS:
        assert provider.has_model(model.id)
