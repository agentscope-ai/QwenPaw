# -*- coding: utf-8 -*-
# White-box assertions and pytest fixture parameters are intentional.
# pylint: disable=unused-argument,redefined-outer-name
"""Regression tests for automatic token metadata and model templates."""

import json
from unittest.mock import Mock

import pytest

from qwenpaw.providers import model_catalog, model_metadata
from qwenpaw.providers.model_resolution import resolve_model_info
from qwenpaw.providers.openai_provider import OpenAIProvider
from qwenpaw.providers.provider import ModelInfo
from qwenpaw.providers.provider_manager import ProviderManager
from qwenpaw.providers.thinking import ThinkingPreference, resolve_thinking


@pytest.fixture
def metadata(monkeypatch, tmp_path):
    payload = {
        f"alibaba-cn": {
            f"api": f"https://dashscope.aliyuncs.com/compatible-mode/v1",
            f"models": {
                f"qwen3.8-max": {
                    f"limit": {f"context": 1_000_000, f"output": 131_072},
                },
            },
        },
        f"openai": {
            f"models": {
                f"test-model": {
                    f"limit": {f"context": 200_000, f"output": 32_768},
                },
            },
        },
    }
    providers = {}
    for key, entry in payload.items():
        providers[key] = {
            f"api_urls": [entry.get(f"api", f"https://api.openai.com/v1")],
            f"remote_id": key,
            f"template_owner": True,
            f"default_model_ids": [],
            f"models": [
                {
                    f"id": model_id,
                    f"name": model_id,
                    f"max_input_length": row[f"limit"][f"context"],
                    f"max_output_length": row[f"limit"][f"output"],
                }
                for model_id, row in entry[f"models"].items()
            ],
        }
    packaged = tmp_path / f"packaged.json"
    packaged.write_text(
        json.dumps(
            {
                f"schema_version": 2,
                f"catalog_version": f"2026.09.18",
                f"providers": providers,
            },
        ),
        encoding=f"utf-8",
    )
    monkeypatch.setattr(model_catalog, f"PACKAGED_CATALOG_PATH", packaged)
    monkeypatch.setattr(
        model_catalog,
        f"METADATA_CACHE_PATH",
        tmp_path / f"cache.json",
    )
    monkeypatch.setattr(
        model_catalog,
        f"OTA_CATALOG_PATH",
        tmp_path / f"ota.json",
    )
    monkeypatch.setattr(
        model_catalog,
        f"LOCAL_CATALOG_PATH",
        tmp_path / f"local.json",
    )
    return payload


def custom_provider(**model_fields):
    return OpenAIProvider(
        id=f"my-gateway",
        name=f"My gateway",
        is_custom=True,
        base_url=f"https://gateway.example/v1",
        extra_models=[
            ModelInfo(
                id=f"qwen3.8-max",
                name=f"Qwen",
                **model_fields,
            ),
        ],
    )


def test_partial_modalities_preserve_text_only_capability(metadata):
    provider = custom_provider(
        supports_multimodal=False,
        supports_image=False,
        supports_video=False,
    )

    info = provider.resolve_model_info("qwen3.8-max")

    assert info.supports_audio is None
    assert info.config_overrides == []
    assert info.supports_multimodal is False


async def test_custom_endpoint_uses_named_template(metadata):
    provider = custom_provider()
    assert provider.get_context_size(f"qwen3.8-max") == 1_000_000
    info = (await provider.get_info()).extra_models[0]
    assert info.effective_max_input_length == 1_000_000
    assert info.context_length_source == f"template"
    assert info.max_output_length == 131_072
    assert info.max_output_length_source == f"template"
    assert info.generate_kwargs == {}
    assert not info.max_input_length_configured
    assert provider.extra_models[0].max_output_length is None


async def test_api_and_user_override_template(metadata):
    provider = custom_provider(
        max_input_length=16_384,
        max_input_length_configured=True,
        max_input_length_auto_detected=64_000,
        max_output_length=8192,
        max_output_length_source=f"api",
    )
    info = (await provider.get_info()).extra_models[0]
    assert info.effective_max_input_length == 16_384
    assert info.automatic_max_input_length == 64_000
    assert info.context_length_source == f"user"
    assert info.max_output_length == 8192
    provider.update_model_config(f"qwen3.8-max", {f"max_input_length": None})
    assert provider.get_context_size(f"qwen3.8-max") == 64_000
    info = (await provider.get_info()).extra_models[0]
    assert info.context_length_source == f"api"
    assert f"max_input_length" not in info.config_overrides


async def test_reset_restores_template_without_freezing_it(metadata):
    provider = custom_provider(
        max_input_length=16_384,
        max_input_length_configured=True,
        config_overrides=[f"max_input_length", f"max_input_length_configured"],
    )
    provider.update_model_config(f"qwen3.8-max", {f"max_input_length": None})
    assert provider.get_context_size(f"qwen3.8-max") == 1_000_000
    assert provider.extra_models[0].config_overrides == []


def test_endpoint_match_precedes_template(metadata):
    matches = model_metadata.model_metadata(
        f"custom",
        f"https://api.openai.com/v1/",
        f"test-model",
    )
    assert matches[0].model.max_input_length == 200_000
    assert matches[0].source == f"catalog"


def test_unknown_name_is_not_fuzzy_matched(metadata):
    assert (
        model_metadata.model_metadata(
            f"custom",
            f"https://gateway.example/v1",
            f"qwen3.8-max-fake",
        )
        == []
    )


async def test_local_models_do_not_use_cloud_templates(metadata):
    provider = custom_provider()
    provider.is_local = True
    info = (await provider.get_info()).extra_models[0]
    assert info.max_output_length is None
    assert info.context_length_source != f"template"


def test_refresh_is_cached_and_failed_refresh_keeps_last_good(
    metadata,
    monkeypatch,
):
    download = Mock(return_value=json.dumps(metadata).encode())
    monkeypatch.setattr(model_catalog, f"_download_bytes", download)
    model_catalog.update_model_metadata()
    model_catalog.update_model_metadata()
    download.assert_called_once()
    cached = model_catalog.METADATA_CACHE_PATH.read_bytes()
    monkeypatch.setattr(model_catalog, f"METADATA_REFRESH_INTERVAL", 0)
    download.return_value = b"{}"
    with pytest.raises(ValueError):
        model_catalog.update_model_metadata()
    assert model_catalog.METADATA_CACHE_PATH.read_bytes() == cached
    assert model_metadata.model_metadata(f"custom", f"", f"qwen3.8-max")


def test_corrupt_cache_falls_back_to_packaged(metadata):
    model_catalog.METADATA_CACHE_PATH.write_text(f"broken", encoding=f"utf-8")
    assert model_metadata.model_metadata(f"custom", f"", f"qwen3.8-max")


def test_invalid_limits_are_not_used(metadata, monkeypatch):
    download = Mock(
        return_value=json.dumps(
            {
                f"openai": {
                    f"models": {
                        f"bad": {
                            f"limit": {
                                f"context": True,
                                f"output": -1,
                            },
                        },
                    },
                },
            },
        ).encode(),
    )
    monkeypatch.setattr(model_catalog, f"_download_bytes", download)
    with pytest.raises(ValueError):
        model_catalog.update_model_metadata()


async def test_deployment_alias_can_select_template(metadata):
    provider = OpenAIProvider(
        id=f"gateway",
        name=f"Gateway",
        is_custom=True,
        base_url=f"https://gateway.example/v1",
        extra_models=[
            ModelInfo(
                id=f"deployment-123",
                name=f"Deployment",
                template_id=f"alibaba-cn/qwen3.8-max",
            ),
        ],
    )
    info = (await provider.get_info()).extra_models[0]
    assert info.id == f"deployment-123"
    assert info.effective_max_input_length == 1_000_000
    assert info.max_output_length == 131_072
    assert info.billing == f"unknown"
    assert not info.is_free


def test_ambiguous_template_does_not_pick_first_owner(metadata):
    path = model_catalog.PACKAGED_CATALOG_PATH
    document = json.loads(path.read_text())
    document[f"providers"][f"openai"][f"models"].append(
        {
            f"id": f"qwen3.8-max",
            f"name": f"Conflicting name",
            f"max_input_length": 32_000,
        },
    )
    path.write_text(json.dumps(document))
    assert (
        model_metadata.model_metadata(
            f"gateway",
            f"https://gateway.example/v1",
            f"qwen3.8-max",
        )
        == []
    )


async def test_input_limit_constrains_total_context(metadata):
    provider = custom_provider(
        input_token_limit=80_000,
        input_token_limit_source=f"api",
    )
    info = (await provider.get_info()).extra_models[0]
    assert info.automatic_max_input_length == 80_000
    assert info.context_length_source == f"api"
    assert info.input_token_limit == 80_000
    assert info.effective_max_input_length == 80_000
    assert provider.get_context_size(info.id) == 80_000


async def test_preview_api_output_beats_template_for_unconfigured_model(
    metadata,
):
    provider = custom_provider()
    provider.extra_models = []
    provider.discovered_models = [
        ModelInfo(
            id=f"qwen3.8-max",
            name=f"Qwen",
            max_output_length=4096,
            max_output_length_source=f"api",
        ),
    ]
    resolved = resolve_model_info(
        provider,
        ModelInfo(id=f"qwen3.8-max", name=f"Qwen"),
        provider.discovered_models[0],
    )
    assert resolved.max_output_length == 4096
    assert resolved.max_output_length_source == f"api"


def test_remote_update_keeps_documented_provider_limits(metadata, monkeypatch):
    path = model_catalog.PACKAGED_CATALOG_PATH
    document = json.loads(path.read_text())
    model = document[f"providers"][f"alibaba-cn"][f"models"][0]
    model[f"max_input_length"] = 200_000
    model[f"capability_provenance"] = {
        f"max_input_length": {
            f"source": f"documentation",
            f"reference": f"https://docs.example",
        },
    }
    path.write_text(json.dumps(document))
    monkeypatch.setattr(
        model_catalog,
        f"_download_bytes",
        lambda *args: json.dumps(metadata).encode(),
    )
    model_catalog.update_model_metadata()
    provider = custom_provider()
    assert provider.get_context_size(f"qwen3.8-max") == 200_000
    provider.extra_models[0].max_input_length_auto_detected = 64_000
    assert provider.get_context_size(f"qwen3.8-max") == 64_000


def test_remote_update_ignores_non_field_provenance_keys(
    metadata,
    monkeypatch,
):
    """Non-ModelInfo provenance keys like model_card must not crash refresh."""
    path = model_catalog.PACKAGED_CATALOG_PATH
    document = json.loads(path.read_text(encoding=f"utf-8"))
    model = document[f"providers"][f"alibaba-cn"][f"models"][0]
    model[f"max_input_length"] = 200_000
    model[f"capability_provenance"] = {
        f"model_card": {
            f"source": f"documentation",
            f"reference": f"https://docs.example/card",
        },
        f"max_input_length": {
            f"source": f"documentation",
            f"reference": f"https://docs.example/limits",
        },
    }
    path.write_text(json.dumps(document), encoding=f"utf-8")
    monkeypatch.setattr(
        model_catalog,
        f"_download_bytes",
        lambda *args: json.dumps(metadata).encode(),
    )
    model_catalog.update_model_metadata()
    provider = custom_provider()
    assert provider.get_context_size(f"qwen3.8-max") == 200_000
    matches = model_metadata.model_metadata(
        f"alibaba-cn",
        f"https://dashscope.aliyuncs.com/compatible-mode/v1",
        f"qwen3.8-max",
    )
    assert matches
    assert f"model_card" in matches[0].model.capability_provenance


def test_remote_update_keeps_unknown_fields_and_stricter_gateway_caps(
    tmp_path,
    monkeypatch,
):
    """Third-party refresh must not backfill unknowns or exceed caps."""
    cache_path = tmp_path / f"remote_cache.json"
    sim_remote = {
        f"alibaba-cn": {
            f"models": {
                f"qwen4-max": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text"]},
                    f"limit": {
                        f"context": 1_000_000,
                        f"input": 1_000_000,
                        f"output": 131_072,
                    },
                },
                f"qwen4-35b-a3b": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text"]},
                    f"limit": {
                        f"context": 1_000_000,
                        f"input": 991_808,
                        f"output": 262_144,
                    },
                },
                f"qwen3.7-max": {
                    f"limit": {f"context": 1_000_000, f"output": 131_072},
                },
                f"qwen3.8-flash": {
                    f"tool_call": False,
                    f"limit": {
                        f"context": 1_000_000,
                        f"input": 1_000_000,
                        f"output": 131_072,
                    },
                    f"modalities": {f"input": [f"text"]},
                },
                f"qwen3.8-omni-flash": {
                    f"tool_call": False,
                    f"limit": {
                        f"context": 1_000_000,
                        f"input": 1_000_000,
                        f"output": 131_072,
                    },
                    f"modalities": {f"input": [f"text"]},
                },
                f"glm-5.4": {
                    f"tool_call": False,
                    f"limit": {f"context": 1_048_576, f"output": 131_072},
                    f"modalities": {f"input": [f"text", f"image"]},
                },
            },
        },
        f"anthropic": {
            f"models": {
                f"claude-fable-5-2": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text"]},
                    f"limit": {f"context": 200_000, f"output": 32_768},
                },
            },
        },
        f"google": {
            f"models": {
                f"gemini-4-neon": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text"]},
                    f"limit": {f"context": 200_000, f"output": 32_768},
                },
            },
        },
        f"zhipuai": {
            f"models": {
                f"glm-4.6v-flash": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text"]},
                    f"limit": {f"context": 131_072, f"output": 32_768},
                },
            },
        },
        f"volcengine-coding-plan": {
            f"models": {
                f"doubao-seed-2.0-mini": {
                    f"limit": {
                        f"context": 262_144,
                        f"input": 229_376,
                        f"output": 131_072,
                    },
                },
                f"ark-code-latest": {
                    f"limit": {
                        f"context": 262_144,
                        f"input": 77_777,
                        f"output": 32_768,
                    },
                },
            },
        },
        f"alibaba-token-plan-cn": {
            f"models": {
                f"qwen4-max": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text"]},
                    f"limit": {
                        f"context": 1_000_000,
                        f"input": 1_000_000,
                        f"output": 131_072,
                    },
                },
                f"auto": {
                    f"limit": {
                        f"context": 1_000_000,
                        f"input": 77_777,
                        f"output": 65_536,
                    },
                },
            },
        },
        f"alibaba-coding-plan": {
            f"models": {
                f"MiniMax-M2.5": {
                    f"limit": {
                        f"context": 196_608,
                        f"input": 196_601,
                        f"output": 32_768,
                    },
                },
            },
        },
    }
    monkeypatch.setattr(model_catalog, f"METADATA_CACHE_PATH", cache_path)
    monkeypatch.setattr(
        model_catalog,
        f"_download_bytes",
        lambda *args: json.dumps(sim_remote).encode(),
    )
    model_catalog.update_model_metadata()

    manager = ProviderManager()
    dashscope = manager.get_provider(f"dashscope")
    assert dashscope is not None
    ds_q4 = dashscope.resolve_model_info(f"qwen4-max")
    assert ds_q4.supports_image is True
    assert ds_q4.supports_video is True
    assert ds_q4.supports_audio is False
    assert ds_q4.supports_tool_calling is True
    assert ds_q4.input_token_limit == 983_616
    assert ds_q4.max_output_length == 262_144
    q35 = dashscope.resolve_model_info(f"qwen4-35b-a3b")
    assert q35.effective_max_input_length == 1_000_000
    assert q35.input_token_limit is None
    assert q35.max_output_length is None
    assert q35.supports_image is True
    assert q35.supports_video is True
    assert q35.supports_tool_calling is True
    assert dashscope.resolve_model_info(f"qwen3.7-max").max_output_length == (
        131_072
    )
    ds_glm54 = dashscope.resolve_model_info(f"glm-5.4")
    assert ds_glm54.supports_video is True
    assert ds_glm54.supports_tool_calling is True
    ds_q38f = dashscope.resolve_model_info(f"qwen3.8-flash")
    assert ds_q38f.input_token_limit == 983_616
    assert ds_q38f.thinking_control.budget_default == 131_072
    matches = model_metadata.model_metadata(
        dashscope.id,
        dashscope.base_url,
        ds_q38f.id,
    )
    origin = matches[0].model.capability_provenance[f"thinking_control"]
    assert origin[f"source"] == f"documentation"
    assert origin[f"reference"] == (
        f"https://help.aliyun.com/zh/model-studio/"
        f"qwen-api-via-openai-chat-completions"
    )
    assert ds_q38f.supports_image is True
    assert ds_q38f.supports_video is True
    assert ds_q38f.supports_tool_calling is True
    ds_q38o = dashscope.resolve_model_info(f"qwen3.8-omni-flash")
    assert ds_q38o.input_token_limit == 983_616
    assert ds_q38o.supports_image is True
    assert ds_q38o.supports_audio is True
    assert ds_q38o.supports_video is True
    assert ds_q38o.supports_tool_calling is True

    anthropic = manager.get_provider(f"anthropic")
    assert anthropic is not None
    fable = resolve_model_info(
        anthropic,
        ModelInfo(id=f"claude-fable-5-2", name=f"Claude Fable 5.2"),
    )
    assert fable.supports_image is True
    assert fable.supports_tool_calling is True
    assert fable.effective_max_input_length == 1_000_000

    gemini = manager.get_provider(f"gemini")
    assert gemini is not None
    neon = gemini.resolve_model_info(f"gemini-4-neon")
    assert neon.supports_image is True
    assert neon.supports_audio is True
    assert neon.supports_video is True
    assert neon.supports_tool_calling is True
    assert neon.effective_max_input_length == 1_048_576

    zhipu = manager.get_provider(f"zhipu-cn")
    assert zhipu is not None
    glm46v = resolve_model_info(
        zhipu,
        ModelInfo(id=f"glm-4.6v-flash", name=f"GLM-4.6V-Flash"),
    )
    assert glm46v.effective_max_input_length == 128_000
    assert glm46v.max_output_length == 32_768
    assert glm46v.capability_provenance[f"max_output_length"][
        f"reference"
    ] == (f"https://docs.bigmodel.cn/cn/guide/start/concept-param")
    assert glm46v.supports_image is True
    assert glm46v.supports_video is True
    assert glm46v.supports_tool_calling is True

    vcp = manager.get_provider(f"volcengine-cn-codingplan")
    assert vcp is not None
    assert vcp.resolve_model_info(
        f"doubao-seed-2.0-mini",
    ).input_token_limit is (None)
    ark = vcp.resolve_model_info(f"ark-code-latest")
    assert ark.input_token_limit is None
    assert ark.max_output_length is None
    assert ark.context_length_source == f"default"

    tokenplan = manager.get_provider(f"aliyun-tokenplan")
    assert tokenplan is not None
    tp_q4 = tokenplan.resolve_model_info(f"qwen4-max")
    assert tp_q4.supports_image is True
    assert tp_q4.supports_video is True
    assert tp_q4.supports_tool_calling is True
    assert tp_q4.input_token_limit == 983_616
    auto = tokenplan.resolve_model_info(f"auto")
    assert auto.input_token_limit is None
    assert auto.max_output_length is None
    assert auto.context_length_source == f"default"

    ac_intl = manager.get_provider(f"aliyun-codingplan-intl")
    assert ac_intl is not None
    assert ac_intl.resolve_model_info(f"MiniMax-M2.5").input_token_limit is (
        None
    )


def test_dashscope_direct_provider_references():
    """Direct-provider fields must cite the matching deployment."""
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        (f"dashscope",),
    )
    models = {m.id: m for m in catalog.providers[f"dashscope"].models}
    pages = {
        f"antdigital/ling-3.2-air": f"ling-3-2-air-by-antdigital",
        f"ZHIPU/GLM-5.4": f"glm-5-4-by-zhipu",
        f"ZHIPU/GLM-5.3": f"glm-5-3-by-zhipu",
        f"ZHIPU/GLM-5.3-Flash": f"glm-5-3-flash-by-zhipu",
        f"ZHIPU/GLM-5.3-FlashX": f"glm-5-3-flashx-by-zhipu",
        f"vanchin/deepseek-v4.1-flash-1214": f"deepseek-v4-1-flash-by-vanchin",
    }
    for model_id, page in pages.items():
        url = f"https://help.aliyun.com/zh/model-studio/{page}"
        assert models[model_id].input_token_limit == 1_048_576
        for field in (
            f"max_input_length",
            f"input_token_limit",
            f"max_output_length",
            f"supports_image",
            f"supports_video",
            f"supports_audio",
            f"supports_tool_calling",
        ):
            origin = models[model_id].capability_provenance[field]
            assert origin[f"source"] == f"documentation"
            assert origin[f"reference"] == url


def test_dashscope_flash_and_prime_provenance():
    """Only pin limits and capabilities documented for the exact model."""
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        (f"dashscope",),
    )
    models = {m.id: m for m in catalog.providers[f"dashscope"].models}
    base = f"https://help.aliyun.com/zh/model-studio"
    flash = models[f"deepseek-v4.1-flash"].capability_provenance
    for field in (f"max_input_length", f"max_output_length"):
        assert flash[field][f"source"] == f"documentation"
        assert flash[field][f"reference"] == f"{base}/deepseek-v4-1-flash"

    flash_0731 = models[f"deepseek-v4-flash-0731"]
    assert flash_0731.supports_tool_calling is True
    older = flash_0731.capability_provenance
    releases = f"{base}/newly-released-models"
    assert older[f"max_input_length"][f"reference"] == releases
    for field in (f"max_output_length", f"supports_tool_calling"):
        assert older[field][f"source"] == f"documentation"
        assert older[field][f"reference"] == f"{base}/deepseek-api"

    assert flash_0731.input_token_limit == 1_000_000
    assert older[f"input_token_limit"][f"reference"] == (
        f"{base}/tpm-reservation-long-input"
    )
    original = models[f"kimi-k3.1-pro"]
    prime = models[f"kimi-k3.1-pro-prime"]
    assert prime.released_at == f"2026-11-19"
    billing = prime.capability_provenance[f"billing"]
    assert billing[f"source"] == f"documentation"
    assert billing[f"reference"] == f"{base}/model-pricing"
    assert prime.capability_provenance[f"model_card"][f"reference"] == releases
    for field in (
        f"max_input_length",
        f"input_token_limit",
        f"max_output_length",
        f"supports_image",
        f"supports_video",
        f"supports_audio",
        f"supports_tool_calling",
    ):
        assert getattr(prime, field) == getattr(original, field)
        origin = prime.capability_provenance[field]
        assert origin[f"source"] == f"documentation"
        assert origin[f"reference"] == f"{base}/kimi-k3-1-pro"
        assert releases in origin[f"note"]


def test_dashscope_kimi_medium_effort():
    """DashScope's own deployment accepts medium without adaptation."""
    provider = ProviderManager().get_provider(f"dashscope")
    model = provider.resolve_model_info(f"kimi-k3.1-pro")
    efforts = [f"low", f"medium", f"high", f"max"]
    assert model.reasoning_effort_options == efforts
    assert model.thinking_control.efforts == efforts
    request = ThinkingPreference(level=f"medium")
    assert resolve_thinking(request, model.thinking_control) == (request, None)
    matches = model_metadata.model_metadata(
        provider.id,
        provider.base_url,
        model.id,
    )
    origin = matches[0].model.capability_provenance[f"thinking_control"]
    assert origin[f"source"] == f"documentation"
    assert origin[f"reference"] == (
        f"https://help.aliyun.com/zh/model-studio/qwen-api-via-dashscope"
    )


def test_zhipu_flash_catalog_by_region():
    """Only the international catalog still lists GLM-4.5-Flash."""
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        (f"zhipu-cn", f"zhipu-intl"),
    )
    cn = {m.id for m in catalog.providers[f"zhipu-cn"].models}
    intl = {m.id: m for m in catalog.providers[f"zhipu-intl"].models}
    assert f"glm-4.5-flash" not in cn
    assert f"glm-4.7-flash" in cn
    flash = intl[f"glm-4.5-flash"]
    assert flash.max_input_length == 131_072
    assert flash.is_free is True
    billing = flash.capability_provenance[f"billing"]
    assert billing[f"source"] == f"documentation"
    assert billing[f"reference"] == (
        f"https://docs.z.ai/guides/overview/pricing"
    )


def test_free_model_billing_references():
    """Free cards cite the regional price table for their deployment."""
    cases = {
        f"gemini": (
            f"https://aistudio.google.com/docs/pricing#gemma-4",
            (f"gemma-4-26b-a4b-it", f"gemma-4-31b-it"),
        ),
        f"zhipu-cn": (
            f"https://docs.bigmodel.cn/cn/guide/start/pricing",
            (f"glm-4.7-flash",),
        ),
        f"zhipu-intl": (
            f"https://docs.z.ai/guides/overview/pricing",
            (f"glm-4.7-flash",),
        ),
        f"siliconflow-cn": (
            f"https://siliconflow.cn/pricing",
            (
                f"deepseek-ai/DeepSeek-OCR",
                f"Qwen/Qwen3-8B",
                f"Qwen/Qwen3.5-4B",
                f"Qwen/Qwen2.5-7B-Instruct",
                f"PaddlePaddle/PaddleOCR-VL-1.5",
            ),
        ),
    }
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        tuple(cases),
    )
    for key, (url, ids) in cases.items():
        models = {m.id: m for m in catalog.providers[key].models}
        for model_id in ids:
            model = models[model_id]
            assert model.billing == f"free"
            origin = model.capability_provenance[f"billing"]
            assert origin[f"source"] == f"documentation"
            assert origin[f"reference"] == url


def test_paid_model_billing_uses_channel_references():
    """Cite the service that actually charges for the model."""
    speed = f"mimo-v2.6-pro-ultraspeed"
    cases = {
        (f"siliconflow-intl", f"deepseek-ai/DeepSeek-V3.1-Terminus"): (
            f"https://www.siliconflow.com/models/deepseek-v3-1-terminus"
        ),
        (f"mimo", speed): f"https://mimo.mi.com/models/en-US/{speed}",
        (
            f"mimo-tokenplan",
            speed,
        ): f"https://mimo.mi.com/docs/zh-CN/price/token-plan",
        (f"volcengine-cn-agentplan", f"doubao-seed-2.1-lite"): (
            f"https://docs.volcengine.com/docs/ark/"
            f"agent-plan-personal-afp-credits-billing-rules?lang=zh"
        ),
        (f"minimax", f"MiniMax-M3.1-Flash"): (
            f"https://platform.minimax.io/docs/pricing/overview"
        ),
        (f"minimax-cn", f"MiniMax-M3.1-Flash"): (
            f"https://platform.minimax.cn/docs/pricing/overview"
        ),
    }
    for model_id in (f"gemini-3.6-flash", f"gemini-3.1-flash-lite"):
        cases[
            (f"gemini", model_id)
        ] = f"https://aistudio.google.com/docs/pricing#{model_id}"
    glm_ids = (f"glm-5.3-flashx", f"glm-5.3-flashx-legal")
    for key, model_ids, url in (
        (
            f"dashscope",
            (
                f"deepseek-v4-pro-0813",
                f"deepseek-v4-flash-0731",
                f"deepseek-v4.1-flash",
            ),
            f"https://help.aliyun.com/zh/model-studio/model-pricing",
        ),
        (
            f"kimi-codingplan",
            (f"k3.1-pro", f"k3.1-pro-highspeed"),
            f"https://www.kimi.com/code/docs/en/kimi-code/models.html",
        ),
        (
            f"zhipu-cn",
            glm_ids,
            f"https://docs.bigmodel.cn/cn/guide/start/pricing",
        ),
        (f"zhipu-intl", glm_ids, f"https://docs.z.ai/guides/overview/pricing"),
    ):
        for model_id in model_ids:
            cases[(key, model_id)] = url
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        tuple(dict.fromkeys(key for key, _ in cases)),
    )
    for (key, model_id), url in cases.items():
        model = next(
            m for m in catalog.providers[key].models if m.id == model_id
        )
        assert model.billing == f"paid"
        assert model.is_free is False
        origin = model.capability_provenance[f"billing"]
        assert origin[f"source"] == f"documentation"
        assert origin[f"reference"] == url


def test_agent_plan_capability_references():
    """The plan table lists audio input only for Mini among these models."""
    key = f"volcengine-cn-agentplan"
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        (key,),
    )
    models = {m.id: m for m in catalog.providers[key].models}
    for model_id in (
        f"doubao-seed-evolving",
        f"doubao-seed-2.0-mini",
        f"deepseek-v4-flash",
        f"deepseek-v4-pro",
        f"glm-5.3",
    ):
        model = models[model_id]
        assert model.supports_audio is (model_id == f"doubao-seed-2.0-mini")
        assert model.supports_tool_calling is None
        assert (
            model.capability_provenance[f"supports_tool_calling"][f"status"]
            == f"unknown"
        )
        for field in (
            f"max_input_length",
            f"max_output_length",
            f"supports_image",
            f"supports_video",
            f"supports_audio",
        ):
            origin = model.capability_provenance[field]
            assert origin[f"source"] == f"documentation"
            assert origin[f"reference"] == (
                f"https://docs.volcengine.com/docs/ark/"
                f"agent-plan-personal-plan-overview?lang=zh"
            )


def test_siliconflow_model_references():
    """Each region cites its own model pages for documented fields."""
    common = (
        f"zai-org/GLM-5.3-Flash",
        f"zai-org/GLM-5.3",
        f"moonshotai/Kimi-K2.7-Code",
        f"meituan-longcat/LongCat-2.0",
    )
    cases = {
        f"siliconflow-cn": (
            *common,
            f"deepseek-ai/DeepSeek-V4.1-Flash",
            f"Qwen/Qwen3.6-27B",
            f"Qwen/Qwen3.8-27B",
        ),
        f"siliconflow-intl": (
            *common,
            f"moonshotai/Kimi-K3",
            f"deepseek-ai/DeepSeek-V4-Flash-0731",
            f"deepseek-ai/DeepSeek-V4-Flash-Vision-Exp",
            f"deepseek-ai/DeepSeek-V4-Pro-0813",
            f"Qwen/Qwen3.8-2.4T-A95B",
            f"MiniMaxAI/MiniMax-M3",
        ),
    }
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        tuple(cases),
    )
    for key, ids in cases.items():
        models = {m.id: m for m in catalog.providers[key].models}
        fields = (
            f"supports_image",
            f"supports_tool_calling",
            f"max_input_length",
            f"input_token_limit",
            f"max_output_length",
        )
        for model_id in ids:
            model = models[model_id]
            provenance = model.capability_provenance
            assert model.input_token_limit is None
            assert provenance[f"input_token_limit"][f"status"] == f"unknown"
            if key == f"siliconflow-cn":
                assert model.max_output_length is None
                output = provenance[f"max_output_length"]
                assert output[f"status"] == f"unknown"
                slug = model_id.replace(f"/", f"%2F")
                url = f"https://www.siliconflow.cn/models/{slug}"
            else:
                window = (
                    262_144
                    if model_id == f"moonshotai/Kimi-K2.7-Code"
                    else 1_048_576
                )
                assert model.max_input_length == window
                slug = model_id.split(f"/")[-1].lower().replace(f".", f"-")
                url = f"https://www.siliconflow.com/models/{slug}"
            for field in (*fields, f"supports_audio", f"supports_video"):
                origin = provenance[field]
                assert origin[f"source"] == f"documentation"
                assert origin[f"reference"] == url
            for field in (f"supports_audio", f"supports_video"):
                assert getattr(model, field) is None
                assert provenance[field][f"status"] == f"unknown"


def test_siliconflow_intl_output_limits():
    """Use each model page's exact max_tokens maximum."""
    limits = {
        f"zai-org/GLM-5.3-Flash": 262_144,
        f"zai-org/GLM-5.3": 262_144,
        f"moonshotai/Kimi-K2.7-Code": 262_144,
        f"moonshotai/Kimi-K3": 262_144,
        f"deepseek-ai/DeepSeek-V4-Flash-0731": 393_216,
        f"deepseek-ai/DeepSeek-V4-Flash-Vision-Exp": 393_216,
        f"deepseek-ai/DeepSeek-V4-Pro-0813": 393_216,
        f"meituan-longcat/LongCat-2.0": 131_072,
        f"Qwen/Qwen3.5-27B": 262_144,
        f"Qwen/Qwen3.5-35B-A3B": 262_144,
        f"Qwen/Qwen3.8-2.4T-A95B": 131_072,
        f"MiniMaxAI/MiniMax-M3": 131_072,
    }
    key = f"siliconflow-intl"
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        (key,),
    )
    models = {m.id: m for m in catalog.providers[key].models}
    retired = {
        f"stepfun-ai/Step-3.5-Flash",
        f"tencent/Hy3",
        f"google/gemma-4-12B-it",
        f"Qwen/Qwen3-VL-30B-A3B-Thinking",
        f"Qwen/Qwen3-Coder-480B-A35B-Instruct",
    }
    assert retired.isdisjoint(models)
    for model_id, limit in limits.items():
        model = models[model_id]
        assert model.max_output_length == limit
        origin = model.capability_provenance[f"max_output_length"]
        slug = model_id.split(f"/")[-1].lower().replace(f".", f"-")
        assert origin[f"source"] == f"documentation"
        url = f"https://www.siliconflow.com/models/{slug}"
        assert origin[f"reference"] == url
        if model_id.startswith(f"Qwen/Qwen3.5-"):
            assert model.supports_image is True
            assert model.max_input_length == 262_144
            assert model.input_token_limit is None
            for field in (f"max_input_length", f"input_token_limit"):
                origin = model.capability_provenance[field]
                assert origin[f"source"] == f"documentation"
                assert origin[f"reference"] == url
            assert origin[f"status"] == f"unknown"


@pytest.mark.parametrize(
    (f"key", f"url"),
    [
        (f"opencode", f"https://opencode.ai/zen/v1/models"),
        (f"kilo", f"https://api.kilo.ai/api/gateway/models"),
    ],
)
def test_free_gateway_model_provenance(key, url):
    """Free model capabilities cite the serving gateway catalog."""
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        (key,),
    )
    provider = catalog.providers[key]
    for model in provider.models:
        if model.id not in provider.default_model_ids:
            continue
        if model.id == f"kilo-auto/free":
            continue
        for field in (
            f"max_input_length",
            f"input_token_limit",
            f"max_output_length",
            f"supports_image",
            f"supports_video",
            f"supports_audio",
            f"supports_tool_calling",
            f"billing",
        ):
            origin = model.capability_provenance[field]
            assert origin[f"source"] == f"documentation"
            assert origin[f"reference"] == url
        if model.input_token_limit is None:
            limit = model.capability_provenance[f"input_token_limit"]
            assert limit[f"status"] == f"unknown"


def test_paid_zen_model_provenance():
    """Paid Zen cards cite the same official catalog as free models."""
    key = f"opencode"
    url = f"https://opencode.ai/zen/v1/models"
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        (key,),
    )
    models = {m.id: m for m in catalog.providers[key].models}
    paid = [model for model in models.values() if model.billing == f"paid"]
    assert paid
    for model in paid:
        billing = model.capability_provenance[f"billing"]
        assert billing[f"source"] == f"documentation"
        assert billing[f"reference"] == url
    for model_id, fields in (
        (
            f"amazon-ergo-1.0",
            (
                f"max_input_length",
                f"max_output_length",
                f"supports_image",
                f"supports_video",
                f"supports_audio",
                f"supports_tool_calling",
            ),
        ),
        (f"gpt-5", (f"input_token_limit",)),
    ):
        for field in fields:
            origin = models[model_id].capability_provenance[field]
            assert origin[f"source"] == f"documentation"
            assert origin[f"reference"] == url
    for model_id in (
        f"amazon-ergo-1.0",
        f"claude-fable-5-2",
        f"qwen3.8-omni-flash",
    ):
        model = models[model_id]
        origin = model.capability_provenance[f"input_token_limit"]
        assert model.input_token_limit is None
        assert origin[f"status"] == f"unknown"
        assert origin[f"source"] == f"documentation"
        assert origin[f"reference"] == url


def test_modelscope_provenance():
    """Native specs and tool templates are distinct from service limits."""
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        (f"modelscope",),
    )
    provider = catalog.providers[f"modelscope"]
    models = {m.id: m for m in provider.models}
    qwen4 = f"Qwen/Qwen4-35B-A3B"
    assert set(provider.default_model_ids) == {
        qwen4,
        f"deepseek-ai/DeepSeek-V4.1-Flash-1214",
        f"Qwen/Qwen3.8-Flash-Next",
        f"ZhipuAI/GLM-5.2",
    }
    for model_id, model in models.items():
        origins = model.capability_provenance
        assert model.billing == f"unknown"
        assert model.is_free is False
        billing = origins[f"billing"]
        assert billing[f"source"] == f"documentation"
        assert billing[f"status"] == f"unknown"
        assert billing[f"reference"].endswith(f"/API-Inference/intro")
        for field in (
            f"max_input_length",
            f"supports_image",
            f"supports_video",
            f"supports_audio",
            f"supports_tool_calling",
        ):
            origin = origins[field]
            assert origin[f"source"] == f"documentation"
            if field == f"supports_audio" and model_id == qwen4:
                assert origin[f"reference"] == (
                    f"https://www.qwencloud.com/models/qwen4-35b-a3b"
                )
            else:
                assert model_id in origin[f"reference"]
        for field in (f"input_token_limit", f"max_output_length"):
            origin = origins[field]
            assert origin[f"source"] == f"documentation"
            assert origin[f"status"] == f"unknown"
            assert origin[f"reference"].endswith(f"/API-Inference/intro")


def test_documented_default_model_fields():
    """The model card's spec table also backs each declared field."""
    context = f"max_input_length"
    output = f"max_output_length"
    vision = (f"supports_image", f"supports_video")
    modalities = (*vision, f"supports_audio")
    mimo = (f"mimo-v2.6-pro-ultraspeed",)
    mimo_fields = (context, output, *modalities, f"supports_tool_calling")
    cases = {
        f"azure-openai": (
            (
                f"gpt-6.2-sol",
                f"gpt-6-astra",
                f"gpt-6-luna",
                f"gpt-5.6-sol",
                f"gpt-5.4",
                f"gpt-5.4-mini",
                f"gpt-5.4-nano",
                f"gpt-5.2",
            ),
            (context, f"input_token_limit", output, *modalities),
        ),
        f"volcengine-cn-agentplan": (
            (
                f"doubao-seed-2.1-pro",
                f"doubao-seed-2.1-lite",
                f"deepseek-v4.1-flash",
                f"deepseek-v4.1-flash-1214",
                f"deepseek-v4.1-flash-economy",
                f"glm-5.4",
                f"glm-5.3-flash",
                f"kimi-k3.1-pro",
                f"kimi-k2.8-preview",
                f"minimax-m4",
            ),
            (context, output, *modalities),
        ),
        f"kimi-codingplan": (
            (
                f"kimi-for-coding",
                f"kimi-for-coding-highspeed",
                f"k3.1-pro",
                f"k3.1-pro-highspeed",
            ),
            (context, *vision),
        ),
        f"mimo": (mimo, mimo_fields),
        f"mimo-tokenplan": (mimo, mimo_fields),
    }
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        tuple(cases),
    )
    for key, (ids, fields) in cases.items():
        models = {m.id: m for m in catalog.providers[key].models}
        for model_id in ids:
            origins = models[model_id].capability_provenance
            if key in (f"mimo", f"mimo-tokenplan"):
                assert models[model_id].max_output_length == 131_072
            expected = fields
            if key == f"kimi-codingplan" and model_id.startswith(f"k3.1-"):
                expected = (*fields, f"thinking_control")
            if key == f"azure-openai" and model_id.startswith(f"gpt-5."):
                expected = (*fields, f"supports_tool_calling")
            for field in expected:
                assert origins[field][f"source"] == f"documentation"
                assert origins[field][f"reference"] == (
                    origins[f"model_card"][f"reference"]
                )


def test_minimax_output_limit_references():
    """Both regions publish output limits in the model comparison table."""
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        (f"minimax", f"minimax-cn"),
    )
    for key, region in ((f"minimax", f"io"), (f"minimax-cn", f"cn")):
        url = (
            f"https://platform.minimax.{region}/docs/guides/text-models-matrix"
        )
        for model in catalog.providers[key].models:
            origin = model.capability_provenance[f"max_output_length"]
            assert origin[f"source"] == f"documentation"
            assert origin[f"reference"] == url


def test_thinking_control_references():
    """Thinking controls cite the provider's reasoning settings."""
    studio = f"https://help.aliyun.com/zh/model-studio"
    cn = f"{studio}/deep-thinking"
    ds_api = f"{studio}/deepseek-api"
    ds_guide = f"https://api-docs.deepseek.com/guides/thinking_mode/"
    intl = f"https://docs.modelstudio.console.alibabacloud.com/en/model-studio"
    kimi = f"https://www.kimi.com/code/docs/en/kimi-code/models.html"
    moonshot = f"{studio}/kimi-api-by-moonshot-ai"
    cases = {
        f"dashscope": {
            f"glm-5.4": cn,
            f"qwen4-max": f"{studio}/qwen4-max",
            f"kimi/kimi-k3.1-pro": moonshot,
            f"kimi/kimi-k3.1-pro-highspeed": moonshot,
            f"qwen3.8-max": f"{studio}/qwen-api-via-openai-chat-completions",
            f"qwen3.7-max": f"{studio}/qwen3-7-max",
            f"qwen3.7-plus": f"{studio}/qwen3-7-plus",
            f"deepseek-v4-pro": ds_api,
            f"deepseek-v4-pro-0813": ds_api,
            f"deepseek-v4-flash-0731": ds_api,
            f"deepseek-v4.1-flash": ds_api,
        },
        f"deepseek": {
            f"deepseek-v4-pro": ds_guide,
            f"deepseek-flash": ds_guide,
        },
        f"aliyun-tokenplan": {
            f"glm-5.4": cn,
            f"qwen4-max": f"{studio}/qwen4-max",
        },
        f"aliyun-tokenplan-intl": {
            f"glm-5.4": f"{intl}/deep-thinking",
            f"qwen4-max": f"{intl}/qwen4-max",
        },
        f"openai-response": dict.fromkeys(
            (f"gpt-6.2-astra", f"gpt-6.2-sol"),
            f"https://developers.openai.com/api/docs/guides/deployment-checklist",
        ),
        f"kimi-codingplan": {f"kimi-for-coding": kimi},
    }
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        tuple(cases),
    )
    for key, references in cases.items():
        models = {m.id: m for m in catalog.providers[key].models}
        for model_id, url in references.items():
            model = models[model_id]
            origin = model.capability_provenance[f"thinking_control"]
            assert origin[f"source"] == f"documentation"
            assert origin[f"reference"] == url
            if url == moonshot:
                control = model.thinking_control
                assert control is not None
                assert control.kind == f"effort"
                assert control.efforts == [f"max"]
                assert control.supports_off is False
                assert control.wire == f"native"
        if key.startswith(f"aliyun-tokenplan"):
            model = models[f"kimi-k3.1-pro"]
            origin = model.capability_provenance[f"thinking_control"]
            assert model.thinking_control is None
            assert origin[f"source"] == f"documentation"
            assert origin[f"status"] == f"unknown"
            assert origin[f"reference"].endswith(f"/token-plan-team-overview")


@pytest.mark.parametrize(
    (f"provider_id", f"url"),
    [
        (
            f"aliyun-tokenplan",
            f"https://help.aliyun.com/zh/model-studio/qwenpaw",
        ),
        (
            f"aliyun-tokenplan-intl",
            f"https://docs.modelstudio.console.alibabacloud.com"
            f"/en/model-studio/qwenpaw",
        ),
    ],
)
def test_token_plan_deepseek_0731_context_reference(provider_id, url):
    """Use the regional Token Plan configuration for the context window."""
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        (provider_id,),
    )
    model = next(
        m
        for m in catalog.providers[provider_id].models
        if m.id == f"deepseek-v4-flash-0731"
    )
    assert model.max_input_length == 1_000_000
    origin = model.capability_provenance[f"max_input_length"]
    assert origin[f"source"] == f"documentation"
    assert origin[f"reference"] == url


def test_openai_healthcare_responses_only():
    """Healthcare configurations are specific to the Responses API."""
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        (f"openai", f"openai-response"),
    )
    chat_ids = {m.id for m in catalog.providers[f"openai"].models}
    responses = {m.id: m for m in catalog.providers[f"openai-response"].models}
    sources = {
        f"model_card": (
            f"https://help.openai.com/en/articles/"
            f"20001656-healthcare-model-configurations-in-the-openai-api"
        ),
        f"billing": f"https://developers.openai.com/api/docs/pricing",
    }
    for model_id in (
        f"gpt-6.3-astra-healthcare",
        f"gpt-6.2-sol-healthcare",
        f"gpt-6.2-astra-healthcare",
        f"gpt-6.1-terra-healthcare",
        f"gpt-6.1-sol-healthcare",
        f"gpt-6-astra-healthcare",
        f"gpt-6-luna-healthcare",
    ):
        assert model_id not in chat_ids
        model = responses[model_id]
        assert model.billing == f"paid"
        for field, url in sources.items():
            origin = model.capability_provenance[field]
            assert origin[f"source"] == f"documentation"
            assert origin[f"reference"] == url
    astra = responses[f"gpt-6.3-astra-healthcare"]
    audio = astra.capability_provenance[f"supports_audio"]
    assert astra.supports_audio is None
    assert audio[f"source"] == f"documentation"
    assert audio[f"status"] == f"unknown"
    assert audio[f"reference"] == sources[f"model_card"]
    assert responses[f"gpt-6.3-astra"].supports_audio is True


def test_openai_undeclared_input_limits():
    """Context minus max output is not a documented input limit."""
    keys = (f"openai", f"openai-response")
    catalog = model_catalog._read_document(
        model_catalog.PACKAGED_CATALOG_PATH,
        keys,
    )
    for key in keys:
        models = {m.id: m for m in catalog.providers[key].models}
        ids = (
            f"gpt-5.4",
            f"gpt-5.4-mini",
            f"gpt-5.6",
            f"gpt-5.6-luna",
            f"gpt-5.6-terra",
            f"gpt-6-sol",
            f"gpt-6.1-terra",
            f"gpt-5.3-codex",
            f"gpt-5.4-nano",
            f"gpt-5.6-sol",
            f"gpt-6-astra",
            f"gpt-6-luna",
            f"gpt-6.1-sol",
        )
        if key == f"openai-response":
            ids += (
                f"gpt-6.1-terra-healthcare",
                f"gpt-6.1-sol-healthcare",
                f"gpt-6-astra-healthcare",
                f"gpt-6-luna-healthcare",
            )
        for model_id in ids:
            model = models[model_id]
            assert model.input_token_limit is None
            assert model.input_token_limit_source == f"unknown"
            origin = model.capability_provenance[f"input_token_limit"]
            assert origin[f"source"] == f"documentation"
            assert origin[f"status"] == f"unknown"
        assert models[f"gpt-6.2-sol"].input_token_limit == 922_000


def _capability_snapshot(model: ModelInfo) -> tuple:
    """Capture resolved limits and modality/tool flags for diff checks."""
    return (
        model.max_input_length,
        model.input_token_limit,
        model.effective_max_input_length,
        model.max_output_length,
        model.supports_image,
        model.supports_video,
        model.supports_audio,
        model.supports_tool_calling,
    )


def test_remote_update_preserves_documented_capabilities_consistency(
    tmp_path,
    monkeypatch,
):
    """Conflicting refreshes preserve documented capabilities."""
    cache_path = tmp_path / f"consistency_cache.json"
    monkeypatch.setattr(model_catalog, f"METADATA_CACHE_PATH", cache_path)

    deepseek_id = f"deepseek-ai/DeepSeek-V4.1-Flash"
    targets = (
        (f"opencode", f"mimo-v2.6-flash-free"),
        (f"opencode", f"nemotron-3.5-super-vl-free"),
        (f"siliconflow-cn", deepseek_id),
        (f"siliconflow-intl", f"moonshotai/Kimi-K3"),
        (f"aliyun-tokenplan", f"glm-5.4"),
        (f"aliyun-tokenplan", f"qwen4-max"),
        (f"aliyun-tokenplan", f"qwen3.8-flash"),
        (f"aliyun-tokenplan", f"deepseek-v4.1-flash-1214"),
        (f"aliyun-tokenplan", f"kimi-k3.1-pro"),
        (f"aliyun-tokenplan", f"auto"),
        (f"aliyun-tokenplan-intl", f"glm-5.4"),
        (f"aliyun-tokenplan-intl", f"qwen4-max"),
        (f"aliyun-tokenplan-intl", f"deepseek-v4.1-flash-1214"),
        (f"aliyun-tokenplan-intl", f"kimi-k3.1-pro"),
        (f"aliyun-codingplan", f"qwen3.5-plus"),
        (f"aliyun-codingplan", f"kimi-k2.5"),
        (f"aliyun-codingplan-intl", f"qwen3.5-plus"),
        (f"aliyun-codingplan-intl", f"kimi-k2.5"),
        (f"dashscope", f"qwen4-max"),
        (f"dashscope", f"qwen4-35b-a3b"),
        (f"dashscope", f"qwen3.8-max"),
        (f"dashscope", f"qwen3.7-max"),
        (f"dashscope", f"qwen3.7-plus"),
        (f"dashscope", f"qwen3.8-flash"),
        (f"dashscope", f"qwen3.8-omni-flash"),
        (f"dashscope", f"deepseek-v4-pro"),
        (f"dashscope", f"glm-5.4"),
        (f"dashscope", f"kimi-k3.1-pro"),
        (f"dashscope", f"kimi-k3.1-pro-prime"),
        (f"dashscope", f"kimi/kimi-k3.1-pro-highspeed"),
        (f"dashscope", f"kimi/kimi-k3.1-pro"),
        (f"dashscope", f"MiniMax/MiniMax-M3"),
        (f"dashscope", f"ZHIPU/GLM-5.4"),
        (f"dashscope", f"vanchin/deepseek-v4.1-flash-1214"),
        (f"dashscope", f"stepfun/step-5"),
        (f"dashscope", f"antdigital/ling-3.2-air"),
        (f"openai", f"gpt-5.4"),
        (f"openai-response", f"gpt-5.4"),
        (f"openai", f"gpt-5.4-mini"),
        (f"openai-response", f"gpt-5.4-mini"),
        (f"openai", f"gpt-5.6"),
        (f"openai-response", f"gpt-5.6"),
        (f"openai", f"gpt-5.6-luna"),
        (f"openai-response", f"gpt-5.6-luna"),
        (f"openai", f"gpt-5.6-terra"),
        (f"openai-response", f"gpt-5.6-terra"),
        (f"openai", f"gpt-6-sol"),
        (f"openai-response", f"gpt-6-sol"),
        (f"openai-response", f"gpt-6.3-astra-healthcare"),
        (f"volcengine-cn-codingplan", f"glm-5.3"),
        (f"volcengine-cn-codingplan", f"glm-5.4"),
        (f"volcengine-cn-codingplan", f"ark-code-latest"),
        (f"volcengine-cn", f"glm-5-3-flash-260828"),
        (f"deepseek", f"deepseek-v4-pro"),
        (f"deepseek", f"deepseek-flash"),
        (f"anthropic", f"claude-fable-5-2"),
        (f"gemini", f"gemini-4-neon"),
        (f"gemini", f"gemini-3.8-flash"),
        (f"gemini", f"gemini-3.5-flash-lite"),
        (f"gemini", f"gemini-3.6-flash"),
        (f"gemini", f"gemini-3.1-flash-lite"),
        (f"minimax", f"MiniMax-M3"),
        (f"minimax-cn", f"MiniMax-M3"),
        (f"zhipu-cn", f"glm-5-turbo"),
        (f"zhipu-cn", f"glm-5v-turbo"),
        (f"zhipu-intl", f"glm-5v-turbo"),
        (f"zhipu-cn", f"glm-4.6v-flash"),
        (f"zhipu-intl", f"glm-4.6v-flash"),
        (f"zhipu-intl", f"glm-4.5-flash"),
    )

    def collect_snapshots() -> dict[tuple[str, str], tuple]:
        mgr = ProviderManager()
        snaps: dict[tuple[str, str], tuple] = {}
        for provider_id, model_id in targets:
            provider = mgr.get_provider(provider_id)
            assert provider is not None
            resolved = (
                provider.resolve_model_info(model_id)
                if provider.has_model(model_id)
                else resolve_model_info(
                    provider,
                    ModelInfo(id=model_id, name=model_id),
                )
            )
            snaps[(provider_id, model_id)] = _capability_snapshot(resolved)
        return snaps

    before = collect_snapshots()
    assert before[(f"opencode", f"mimo-v2.6-flash-free")] == (
        200_000,
        None,
        200_000,
        32_000,
        True,
        True,
        True,
        True,
    )
    assert before[(f"opencode", f"nemotron-3.5-super-vl-free")][1] == 1_048_576
    assert before[(f"dashscope", f"glm-5.4")][1] == 1_048_576
    assert before[(f"volcengine-cn", f"glm-5-3-flash-260828")][1] == 1_048_576
    assert before[(f"gemini", f"gemini-3.8-flash")][1] == 1_048_576
    assert before[(f"siliconflow-cn", deepseek_id)][2] == 1_048_576
    # Sanity-check key official Token Plan and OpenAI baseline expectations.
    assert before[(f"aliyun-tokenplan", f"glm-5.4")] == (
        1_048_576,
        None,
        1_048_576,
        131_072,
        True,
        True,
        False,
        True,
    )
    assert (
        before[(f"aliyun-tokenplan-intl", f"glm-5.4")]
        == before[(f"aliyun-tokenplan", f"glm-5.4")]
    )
    assert before[(f"aliyun-tokenplan", f"kimi-k3.1-pro")][5] is False
    assert before[(f"aliyun-codingplan", f"qwen3.5-plus")][5] is True
    assert before[(f"aliyun-codingplan", f"kimi-k2.5")][5] is True
    assert before[(f"dashscope", f"MiniMax/MiniMax-M3")][3] is None
    for model_id in (f"qwen3.8-max", f"qwen3.7-max", f"qwen3.7-plus"):
        assert before[(f"dashscope", model_id)][:4] == (
            1_000_000,
            983_616,
            983_616,
            131_072,
        )
    assert before[(f"dashscope", f"kimi-k3.1-pro")][5] is False
    for model_id in (f"kimi/kimi-k3.1-pro", f"kimi/kimi-k3.1-pro-highspeed"):
        snapshot = before[(f"dashscope", model_id)]
        assert snapshot[3] == 1_048_576
        assert snapshot[5] is True
    assert before[(f"openai-response", f"gpt-6.3-astra-healthcare")][7] is True
    for key in (f"openai", f"openai-response"):
        assert before[(key, f"gpt-5.4")][:4] == (
            1_050_000,
            None,
            1_050_000,
            128_000,
        )
        snapshot = before[(key, f"gpt-6-sol")]
        assert snapshot[:4] == (1_050_000, None, 1_050_000, 128_000)
        assert snapshot[7] is (key == f"openai-response")
    for key in (f"minimax", f"minimax-cn"):
        assert before[(key, f"MiniMax-M3")][3] == 524_288
    for key in (f"zhipu-cn", f"zhipu-intl"):
        assert before[(key, f"glm-5v-turbo")][5] is True
    assert before[(f"zhipu-cn", f"glm-5-turbo")][6:] == (False, True)
    assert before[(f"zhipu-intl", f"glm-4.5-flash")][2] == 131_072

    corrupt_row = {
        f"tool_call": False,
        f"modalities": {f"input": [f"text"]},
        f"limit": {f"context": 200_000, f"output": 16_384},
    }
    corrupt_row_with_input = {
        f"tool_call": False,
        f"modalities": {f"input": [f"text"]},
        f"limit": {f"context": 200_000, f"input": 77_777, f"output": 16_384},
    }
    text_only = {
        f"tool_call": False,
        f"modalities": {f"input": [f"text"]},
    }
    sim_remote = {
        f"opencode": {
            f"models": {
                f"mimo-v2.6-flash-free": corrupt_row_with_input,
                f"nemotron-3.5-super-vl-free": corrupt_row_with_input,
            },
        },
        f"siliconflow-cn": {
            f"models": {
                deepseek_id: {**text_only, f"limit": {f"context": 1_000_000}},
            },
        },
        f"siliconflow": {
            f"models": {
                f"moonshotai/Kimi-K3": corrupt_row_with_input,
            },
        },
        f"alibaba-token-plan-cn": {
            f"models": {
                f"glm-5.4": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text", f"image"]},
                    f"limit": {
                        f"context": 1_000_000,
                        f"input": 900_000,
                        f"output": 65_536,
                    },
                },
                f"qwen4-max": corrupt_row_with_input,
                f"qwen3.8-flash": corrupt_row_with_input,
                f"deepseek-v4.1-flash-1214": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text"]},
                    f"limit": {
                        f"context": 1_000_000,
                        f"input": 900_000,
                        f"output": 384_000,
                    },
                },
                f"kimi-k3.1-pro": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text", f"video"]},
                    f"limit": {
                        f"context": 262_144,
                        f"input": 200_000,
                        f"output": 32_768,
                    },
                },
                f"auto": corrupt_row_with_input,
            },
        },
        f"alibaba-token-plan": {
            f"models": {
                f"glm-5.4": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text", f"image"]},
                    f"limit": {
                        f"context": 1_000_000,
                        f"input": 900_000,
                        f"output": 65_536,
                    },
                },
                f"qwen4-max": corrupt_row_with_input,
                f"deepseek-v4.1-flash-1214": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text"]},
                    f"limit": {
                        f"context": 1_000_000,
                        f"input": 900_000,
                        f"output": 384_000,
                    },
                },
                f"kimi-k3.1-pro": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text", f"video"]},
                    f"limit": {
                        f"context": 262_144,
                        f"input": 200_000,
                        f"output": 32_768,
                    },
                },
            },
        },
        f"alibaba-coding-plan-cn": {
            f"models": {
                f"qwen3.5-plus": corrupt_row_with_input,
                f"kimi-k2.5": corrupt_row_with_input,
            },
        },
        f"alibaba-coding-plan": {
            f"models": {
                f"qwen3.5-plus": corrupt_row_with_input,
                f"kimi-k2.5": corrupt_row_with_input,
            },
        },
        f"alibaba-cn": {
            f"models": {
                f"qwen4-max": corrupt_row_with_input,
                f"qwen4-35b-a3b": corrupt_row_with_input,
                f"qwen3.8-max": corrupt_row_with_input,
                f"qwen3.7-max": corrupt_row_with_input,
                f"qwen3.7-plus": corrupt_row_with_input,
                f"qwen3.8-flash": corrupt_row_with_input,
                f"qwen3.8-omni-flash": corrupt_row_with_input,
                f"deepseek-v4-pro": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text", f"video"]},
                    f"limit": {f"context": 1_000_000, f"output": 384_000},
                },
                f"glm-5.4": corrupt_row_with_input,
                f"kimi-k3.1-pro": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text", f"video"]},
                    f"limit": {f"context": 262_144, f"output": 32_768},
                },
                f"kimi-k3.1-pro-prime": corrupt_row_with_input,
                f"kimi/kimi-k3.1-pro-highspeed": corrupt_row,
                f"kimi/kimi-k3.1-pro": corrupt_row,
                f"MiniMax/MiniMax-M3": corrupt_row,
                f"ZHIPU/GLM-5.4": corrupt_row,
                f"vanchin/deepseek-v4.1-flash-1214": corrupt_row,
                f"stepfun/step-5": corrupt_row,
                f"antdigital/ling-3.2-air": corrupt_row,
            },
        },
        f"openai": {
            f"models": {
                f"gpt-5.4": corrupt_row_with_input,
                f"gpt-5.4-mini": corrupt_row_with_input,
                f"gpt-5.6": corrupt_row_with_input,
                f"gpt-5.6-luna": corrupt_row_with_input,
                f"gpt-5.6-terra": corrupt_row_with_input,
                f"gpt-6-sol": corrupt_row_with_input,
                f"gpt-6.3-astra-healthcare": corrupt_row_with_input,
            },
        },
        f"volcengine-coding-plan": {
            f"models": {
                f"glm-5.3": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text", f"video"]},
                    f"limit": {
                        f"context": 1_000_000,
                        f"input": 900_000,
                        f"output": 32_768,
                    },
                },
                f"glm-5.4": corrupt_row_with_input,
                f"ark-code-latest": corrupt_row_with_input,
            },
        },
        f"volcengine": {
            f"models": {f"glm-5-3-flash-260828": corrupt_row_with_input},
        },
        f"deepseek": {
            f"models": {
                f"deepseek-v4-pro": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text", f"audio", f"video"]},
                    f"limit": {f"context": 128_000, f"output": 8_192},
                },
                f"deepseek-flash": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text", f"audio", f"video"]},
                    f"limit": {f"context": 128_000, f"output": 8_192},
                },
            },
        },
        f"anthropic": {f"models": {f"claude-fable-5-2": corrupt_row}},
        f"google": {
            f"models": {
                f"gemini-4-neon": corrupt_row_with_input,
                f"gemini-3.8-flash": corrupt_row_with_input,
                f"gemini-3.5-flash-lite": corrupt_row_with_input,
                f"gemini-3.6-flash": corrupt_row,
                f"gemini-3.1-flash-lite": corrupt_row,
            },
        },
        f"minimax": {f"models": {f"MiniMax-M3": corrupt_row_with_input}},
        f"minimax-cn": {f"models": {f"MiniMax-M3": corrupt_row_with_input}},
        f"zhipuai": {
            f"models": {
                f"glm-4.6v-flash": corrupt_row,
                f"glm-5v-turbo": corrupt_row_with_input,
                f"glm-5-turbo": {
                    f"tool_call": False,
                    f"modalities": {f"input": [f"text", f"audio"]},
                },
            },
        },
        f"zai": {
            f"models": {
                f"glm-4.5-flash": {f"limit": {f"context": 131_072}},
                f"glm-4.6v-flash": corrupt_row,
                f"glm-5v-turbo": corrupt_row_with_input,
            },
        },
    }
    monkeypatch.setattr(
        model_catalog,
        f"_download_bytes",
        lambda *args: json.dumps(sim_remote).encode(),
    )
    model_catalog.update_model_metadata()

    after = collect_snapshots()
    expected = before.copy()
    legacy = (f"volcengine-cn-codingplan", f"glm-5.3")
    assert before[legacy][-1] is True
    expected[legacy] = (*before[legacy][:-1], False)
    assert before[(f"volcengine-cn-codingplan", f"glm-5.4")][-1] is None
    assert after == expected
