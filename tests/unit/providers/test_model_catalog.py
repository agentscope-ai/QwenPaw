# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Tests for packaged and remotely updated model catalogs."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from qwenpaw.providers import model_catalog, model_resolution
from qwenpaw.providers.model_metadata import (
    list_model_templates,
    model_metadata,
    provider_catalog_models,
)
from qwenpaw.providers.provider import ModelInfo
from qwenpaw.providers.provider_manager import ProviderManager


def _write_catalog(
    path: Path,
    providers: dict[str, list[dict[str, object]]],
    *,
    schema_version: int = 2,
    catalog_version: str = "2026.08.27",
    published_at: str | None = "2026-08-27T00:00:00Z",
) -> bytes:
    payload = {
        "schema_version": schema_version,
        "catalog_version": catalog_version,
        "published_at": published_at,
        "providers": {
            key: {"models": value} for key, value in providers.items()
        },
    }
    content = json.dumps(payload).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return content


def test_aliyun_live_verified_thinking_controls() -> None:
    """Controls declared from the 2026-12-25 live probe of the Token Plan gateway."""
    catalog = model_catalog.load_model_catalog()
    full_ladder = [f"minimal", f"low", f"medium", f"high", f"xhigh", f"max"]
    for key in (f"dashscope", f"aliyun-tokenplan"):
        models = {model.id: model for model in catalog[key]}
        q4 = models[f"qwen4-max"]
        assert q4.thinking_enabled is True
        assert q4.thinking_control.kind == f"effort"
        assert q4.thinking_control.efforts == full_ladder
        assert q4.thinking_control.supports_off is True
        assert q4.thinking_control.wire == f"native"
        for model_id in (f"qwen3.8-max", f"qwen4-35b-a3b"):
            card = models[model_id]
            control = card.thinking_control
            assert control is not None
            assert card.thinking_enabled is True
            assert control.kind == f"budget"
            assert control.budget_min == 1
            assert control.budget_max == 262_144
            assert control.budget_default == 131_072
            assert control.supports_off is True
            assert control.wire == f"compat_budget"
            origin = card.capability_provenance[f"thinking_control"]
            assert origin[f"source"] == f"documentation"
            if not (key == f"dashscope" and model_id == f"qwen3.8-max"):
                assert origin[f"updated_at"] == f"2026-12-25"


def test_packaged_catalog_snapshot() -> None:
    catalog = model_catalog.load_model_catalog()

    assert len(catalog) == 31
    assert sum(len(models) for models in catalog.values()) == 245
    restricted = {f"glm-5.3", f"kimi-k2.8-preview", f"deepseek-v4-flash"}
    for provider_id, path in (
        (f"volcengine-cn-agentplan", f"plan"),
        (f"volcengine-cn-codingplan", f"coding"),
    ):
        assert restricted.isdisjoint(
            model.id for model in catalog[provider_id]
        )
        url = f"https://ark.cn-beijing.volces.com/api/{path}/v3"
        assert restricted <= {
            model.id for model in provider_catalog_models(provider_id, url)
        }
    assert catalog[f"dashscope"][0].id == f"qwen4-max"
    assert catalog[f"dashscope"][0].supports_image is True
    assert catalog[f"dashscope"][0].supports_video is True
    assert catalog[f"dashscope"][0].thinking_enabled is True
    assert catalog[f"dashscope"][0].thinking_control is not None
    assert catalog[f"dashscope"][0].thinking_control.efforts == [
        f"minimal",
        f"low",
        f"medium",
        f"high",
        f"xhigh",
        f"max",
    ]
    assert catalog[f"dashscope"][0].thinking_control.supports_off is True
    assert [model.id for model in catalog[f"deepseek"]] == [
        f"deepseek-v4-pro",
        f"deepseek-flash",
    ]
    assert catalog[f"gemini"][0].id == f"gemini-4-neon"
    assert [model.id for model in catalog[f"minimax-cn"]] == [
        f"MiniMax-M4",
        f"MiniMax-M4-Highspeed",
        f"DeepSeek-Flash",
        f"MiniMax-M3.1-Flash",
        f"MiniMax-M3",
    ]
    assert catalog[f"minimax-cn"][0].supports_image is True
    assert catalog[f"minimax-cn"][0].supports_video is True
    for key in (f"aliyun-tokenplan", f"aliyun-tokenplan-intl"):
        tokenplan_ids = [model.id for model in catalog[key]]
        assert len(tokenplan_ids) == 17
        assert tokenplan_ids[0] == f"qwen4-max"
        assert {
            f"qwen4-max",
            f"qwen4-35b-a3b",
            f"auto",
            f"glm-5.4",
            f"deepseek-v4.1-flash-1214",
        } <= set(tokenplan_ids)
        assert f"kimi-k3.1-pro" not in tokenplan_ids
        assert f"qwen-image-2.0" not in tokenplan_ids
        assert f"qwen3.8-max-preview" not in tokenplan_ids
    recommended = {
        (provider_id, model.id)
        for provider_id, models in catalog.items()
        for model in models
        if model.is_recommended
    }
    assert recommended == {
        (f"aliyun-tokenplan", f"qwen4-max"),
        (f"aliyun-tokenplan-intl", f"qwen4-max"),
        (f"dashscope", f"qwen4-max"),
        (f"openai", f"gpt-5.6-sol"),
        (f"openai-response", f"gpt-6.2-sol"),
        (f"minimax", f"MiniMax-M4"),
        (f"kimi-intl", f"kimi-k3.1-pro"),
        (f"minimax-cn", f"MiniMax-M4"),
        (f"kimi-cn", f"kimi-k3.1-pro"),
        (f"gemini", f"gemini-4-neon"),
    }
    chat = {model.id: model for model in catalog[f"openai"]}
    responses = {model.id: model for model in catalog[f"openai-response"]}
    for channel in (chat, responses):
        for model_id in (f"gpt-5.6-sol", f"gpt-5.6"):
            assert channel[model_id].pricing == {
                f"prompt": f"0.000005",
                f"completion": f"0.00003",
                f"input_cache_read": f"0.0000005",
            }
    sol = responses[f"gpt-6.2-sol"]
    assert sol.max_input_length == 1_050_000
    assert sol.input_token_limit == 922_000
    assert sol.max_output_length == 128_000
    assert sol.supports_image is True
    assert sol.supports_video is False
    assert sol.supports_tool_calling is True
    assert chat[f"gpt-6.2-sol"].supports_tool_calling is False
    astra_chat = chat[f"gpt-6.3-astra"]
    astra_responses = responses[f"gpt-6.3-astra"]
    assert astra_chat.supports_audio is False
    assert astra_responses.supports_audio is True
    chat_efforts = [f"low", f"medium", f"high", f"xhigh"]
    assert astra_chat.thinking_control.efforts == chat_efforts
    assert astra_responses.thinking_control.efforts == [*chat_efforts, f"max"]
    origin = astra_chat.capability_provenance[f"thinking_control"]
    assert origin[f"source"] == f"documentation"
    assert origin[f"reference"] == (
        f"https://developers.openai.com/api/docs/guides/reasoning"
    )
    assert responses[f"gpt-6.1-terra"].thinking_control.supports_off is True
    for provider_id, expected in (
        (f"openai", False),
        (f"openai-response", True),
    ):
        endpoint = f"https://api.openai.com/v1"
        matches = model_metadata(provider_id, endpoint, sol.id)
        assert matches[0].model.supports_tool_calling is expected
        pool = provider_catalog_models(provider_id, endpoint)
        candidate = next(model for model in pool if model.id == sol.id)
        assert candidate.supports_tool_calling is expected
    assert sol.pricing == {
        f"prompt": f"0.000002",
        f"completion": f"0.00001",
        f"input_cache_read": f"0.0000001",
    }
    assert (
        sol.capability_provenance[f"pricing"][f"context_threshold"] == 272000
    )
    assert sol.thinking_control.supports_off is False
    assert responses[f"gpt-6-luna"].thinking_control.supports_off is True
    assert {
        model.id: model.max_input_length
        for model in catalog[f"dashscope"]
        if model.id
        in {
            f"qwen4-max",
            f"qwen4-35b-a3b",
            f"qwen3.8-max",
            f"qwen3.8-flash",
            f"deepseek-v4.1-flash-1214",
            f"glm-5.4",
            f"kimi-k3.1-pro",
        }
    } == {
        f"qwen4-max": 1_000_000,
        f"qwen4-35b-a3b": 1_000_000,
        f"qwen3.8-max": 1_000_000,
        f"qwen3.8-flash": 1_000_000,
        f"deepseek-v4.1-flash-1214": 1_000_000,
        f"glm-5.4": 1_048_576,
        f"kimi-k3.1-pro": 1_048_576,
    }
    assert all(
        model.max_input_length == 1_048_576 for model in catalog[f"gemini"]
    )
    assert {
        model.id: model.max_input_length
        for model in catalog[f"openai"]
        if model.id in {f"gpt-6.3-astra", f"gpt-5.2", f"gpt-4.1"}
    } == {
        f"gpt-6.3-astra": 1_050_000,
        f"gpt-5.2": 400_000,
        f"gpt-4.1": 1_047_576,
    }
    assert {
        model.id: model.max_input_length
        for model in catalog[f"volcengine-cn-codingplan"]
        if model.id
        in {f"deepseek-v4.1-flash-1214", f"glm-5.4", f"kimi-k3.1-pro"}
    } == {
        f"deepseek-v4.1-flash-1214": 1_048_576,
        f"glm-5.4": 1_048_576,
        f"kimi-k3.1-pro": 1_048_576,
    }
    assert {
        model.id: model.max_input_length
        for model in catalog[f"volcengine-cn-agentplan"]
        if model.id
        in {
            f"doubao-seed-evolving",
            f"kimi-k3.1-pro",
            f"minimax-m4",
        }
    } == {
        f"doubao-seed-evolving": 1_048_576,
        f"kimi-k3.1-pro": 1_048_576,
        f"minimax-m4": 1_048_576,
    }
    assert {
        model.id: model.max_input_length for model in catalog[f"mimo"]
    } == {
        f"mimo-v2.6-pro": 1_048_576,
        f"mimo-v2.6-flash": 1_048_576,
        f"mimo-v2.6-pro-ultraspeed": 1_048_576,
    }
    anth_pool = provider_catalog_models(
        f"anthropic",
        f"https://api.anthropic.com",
    )
    assert f"claude-fable-5-2" in {model.id for model in anth_pool}
    assert f"claude-sonnet-4-5" not in {model.id for model in anth_pool}


def test_catalog_overlays_merge_fields_in_priority_order(
    tmp_path: Path,
) -> None:
    packaged = tmp_path / "packaged.json"
    ota = tmp_path / "ota.json"
    local = tmp_path / "local.json"
    _write_catalog(
        packaged,
        {
            "MODELS": [
                {
                    "id": "model-a",
                    "name": "Packaged",
                    "max_output_length": 100,
                    "supports_image": False,
                    "is_free": True,
                },
            ],
        },
    )
    _write_catalog(
        ota,
        {
            "MODELS": [
                {
                    "id": "model-a",
                    "name": "OTA",
                    "max_output_length": 200,
                },
                {"id": "model-b", "name": "Remote"},
            ],
        },
    )
    _write_catalog(
        local,
        {
            "MODELS": [
                {
                    "id": "model-a",
                    "name": "Local",
                    "supports_image": True,
                    "is_free": False,
                },
            ],
        },
    )

    models = model_catalog.load_model_catalog(packaged, ota, local)["MODELS"]

    assert [model.id for model in models] == ["model-a", "model-b"]
    assert models[0].name == "Local"
    assert models[0].max_output_length == 200
    assert models[0].max_output_length_source == "catalog"
    assert "max_tokens" not in models[0].generate_kwargs
    assert models[0].supports_image is True
    assert models[0].is_free is False
    assert models[1].max_output_length is None


def test_catalog_rejects_legacy_output_limit() -> None:
    with pytest.raises(ValueError, match="ModelInfo.max_tokens"):
        model_catalog.CatalogDocument.model_validate(
            {
                "catalog_version": "2026.08.27",
                "providers": {
                    "MODELS": {
                        "models": [
                            {
                                "id": "legacy-model",
                                "name": "Legacy Model",
                                "max_tokens": 8192,
                            },
                        ],
                    },
                },
            },
        )


def test_packaged_catalog_uses_explicit_output_capabilities() -> None:
    payload = json.loads(
        model_catalog.PACKAGED_CATALOG_PATH.read_text(encoding="utf-8"),
    )
    catalog = model_catalog.load_model_catalog()

    assert all(
        "max_tokens" not in model
        for models in payload["providers"].values()
        for model in json.loads(
            (
                model_catalog.PACKAGED_CATALOG_PATH.parent / models[f"path"]
            ).read_text(encoding=f"utf-8"),
        )[f"models"]
    )
    assert all(
        model.max_output_length_source == "catalog"
        for models in catalog.values()
        for model in models
        if model.max_output_length is not None
    )


@pytest.mark.parametrize(
    "version,published_at",
    [
        ("2026.10.26.1", "2026-10-26T00:00:00Z"),
        ("2026.10.27.1", "2026-10-27T00:00:00Z"),
    ],
)
def test_packaged_refresh_ignores_previous_release_ota(
    tmp_path: Path,
    version: str,
    published_at: str,
) -> None:
    """The refreshed catalog must supersede previous release caches."""
    ota = tmp_path / "ota.json"
    missing = tmp_path / "missing.json"
    _write_catalog(
        ota,
        {
            "mimo-tokenplan": [
                {"id": "mimo-v2.5-pro", "name": "Previous default"},
            ],
        },
        catalog_version=version,
        published_at=published_at,
    )
    expected = model_catalog.load_model_catalog(
        ota_path=missing,
        local_path=missing,
    )
    actual = model_catalog.load_model_catalog(
        ota_path=ota,
        local_path=missing,
    )
    assert actual == expected


def test_stale_ota_is_ignored_but_local_override_still_applies(
    tmp_path: Path,
) -> None:
    packaged = tmp_path / "packaged.json"
    ota = tmp_path / "ota.json"
    local = tmp_path / "local.json"
    _write_catalog(
        packaged,
        {"MODELS": [{"id": "model-a", "name": "Packaged"}]},
        catalog_version="2026.08.27",
    )
    _write_catalog(
        ota,
        {"MODELS": [{"id": "model-a", "name": "Stale OTA"}]},
        catalog_version="2026.08.26",
    )
    _write_catalog(
        local,
        {
            "MODELS": [
                {
                    "id": "model-a",
                    "name": "Local",
                    "max_output_length": 8192,
                },
            ],
        },
        catalog_version="2026.08.01",
    )

    model = model_catalog.load_model_catalog(
        packaged,
        ota,
        local,
    )[
        "MODELS"
    ][0]

    assert model.name == "Local"
    assert model.max_output_length == 8192
    assert model.max_output_length_source == "user"


def test_pep440_ota_version_is_compared(tmp_path: Path) -> None:
    packaged = tmp_path / "packaged.json"
    ota = tmp_path / "ota.json"
    local = tmp_path / "missing.json"
    _write_catalog(
        packaged,
        {"MODELS": [{"id": "model-a", "name": "Packaged"}]},
        catalog_version="v1.2.2",
        published_at=None,
    )
    _write_catalog(
        ota,
        {"MODELS": [{"id": "model-a", "name": "OTA"}]},
        catalog_version="v1.2.3",
        published_at=None,
    )

    model = model_catalog.load_model_catalog(packaged, ota, local)["MODELS"][0]

    assert model.name == "OTA"


def test_opaque_ota_version_uses_published_at(tmp_path: Path) -> None:
    packaged = tmp_path / "packaged.json"
    ota = tmp_path / "ota.json"
    local = tmp_path / "missing.json"
    _write_catalog(
        packaged,
        {"MODELS": [{"id": "model-a", "name": "Packaged"}]},
        catalog_version="release-2026-08-27",
        published_at="2026-08-27T00:00:00Z",
    )
    _write_catalog(
        ota,
        {"MODELS": [{"id": "model-a", "name": "OTA"}]},
        catalog_version="release-2026-08-28",
        published_at="2026-08-28T00:00:00Z",
    )

    model = model_catalog.load_model_catalog(packaged, ota, local)["MODELS"][0]

    assert model.name == "OTA"


def test_incomparable_ota_is_ignored_with_warning(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    packaged = tmp_path / "packaged.json"
    ota = tmp_path / "ota.json"
    local = tmp_path / "missing.json"
    _write_catalog(
        packaged,
        {"MODELS": [{"id": "model-a", "name": "Packaged"}]},
        catalog_version="packaged-release",
        published_at=None,
    )
    _write_catalog(
        ota,
        {"MODELS": [{"id": "model-a", "name": "OTA"}]},
        catalog_version="remote-release",
        published_at=None,
    )

    model = model_catalog.load_model_catalog(packaged, ota, local)["MODELS"][0]

    assert model.name == "Packaged"
    assert "cannot be compared" in caplog.text


@pytest.mark.parametrize(
    "content",
    [b"not-json", b'{"schema_version": 2}'],
)
def test_invalid_optional_overlay_is_ignored(
    tmp_path: Path,
    content: bytes,
) -> None:
    packaged = tmp_path / "packaged.json"
    ota = tmp_path / "ota.json"
    local = tmp_path / "missing.json"
    _write_catalog(
        packaged,
        {"MODELS": [{"id": "model-a", "name": "Packaged"}]},
    )
    ota.write_bytes(content)

    models = model_catalog.load_model_catalog(packaged, ota, local)["MODELS"]

    assert [model.name for model in models] == ["Packaged"]


def test_models_for_catalog_key_returns_independent_copies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = ModelInfo(id="model-a", name="Original")
    monkeypatch.setattr(
        model_catalog,
        "load_model_catalog",
        lambda **kwargs: {"MODELS": [source]},
    )

    first = model_catalog.models_for_catalog_key("MODELS")
    second = model_catalog.models_for_catalog_key("MODELS")
    first[0].name = "Changed"

    assert source.name == "Original"
    assert second[0].name == "Original"


def test_catalog_update_validates_hash_and_replaces_atomically(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.json"
    packaged = tmp_path / "packaged.json"
    destination = tmp_path / "cache" / "catalog.json"
    payload = _write_catalog(
        source,
        {"MODELS": [{"id": "model-a", "name": "Remote"}]},
    )
    _write_catalog(
        packaged,
        {"MODELS": [{"id": "model-a", "name": "Packaged"}]},
        catalog_version="2026.08.26",
    )
    monkeypatch.setattr(
        model_catalog,
        "_download_bytes",
        lambda _url, _timeout: payload,
    )

    document = model_catalog.update_model_catalog(
        url="https://example.invalid/catalog.json",
        expected_sha256=hashlib.sha256(payload).hexdigest(),
        destination=destination,
        packaged_path=packaged,
    )

    assert document.catalog_version == "2026.08.27"
    assert model_catalog._read_document(destination) == document
    assert not list(destination.parent.glob("*.tmp"))


def test_catalog_update_rejects_version_older_than_packaged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.json"
    packaged = tmp_path / "packaged.json"
    destination = tmp_path / "catalog.json"
    payload = _write_catalog(
        source,
        {"MODELS": [{"id": "model-a", "name": "Stale"}]},
        catalog_version="2026.08.26",
    )
    _write_catalog(
        packaged,
        {"MODELS": [{"id": "model-a", "name": "Packaged"}]},
        catalog_version="2026.08.27",
    )
    monkeypatch.setattr(
        model_catalog,
        "_download_bytes",
        lambda _url, _timeout: payload,
    )

    with pytest.raises(ValueError, match="older than the packaged"):
        model_catalog.update_model_catalog(
            url="https://example.invalid/catalog.json",
            destination=destination,
            packaged_path=packaged,
        )

    assert not destination.exists()


def test_catalog_update_rejects_incomparable_versions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.json"
    packaged = tmp_path / "packaged.json"
    destination = tmp_path / "catalog.json"
    payload = _write_catalog(
        source,
        {"MODELS": [{"id": "model-a", "name": "Remote"}]},
        catalog_version="remote-release",
        published_at=None,
    )
    _write_catalog(
        packaged,
        {"MODELS": [{"id": "model-a", "name": "Packaged"}]},
        catalog_version="packaged-release",
        published_at=None,
    )
    monkeypatch.setattr(
        model_catalog,
        "_download_bytes",
        lambda _url, _timeout: payload,
    )

    with pytest.raises(ValueError, match="versions cannot be compared"):
        model_catalog.update_model_catalog(
            url="https://example.invalid/catalog.json",
            destination=destination,
            packaged_path=packaged,
        )

    assert not destination.exists()


def test_catalog_update_hash_mismatch_preserves_destination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    destination = tmp_path / "catalog.json"
    destination.write_bytes(b"previous")
    monkeypatch.setattr(
        model_catalog,
        "_download_bytes",
        lambda _url, _timeout: b"replacement",
    )

    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        model_catalog.update_model_catalog(
            url="https://example.invalid/catalog.json",
            expected_sha256="0" * 64,
            destination=destination,
        )

    assert destination.read_bytes() == b"previous"


def test_replace_retries_transient_windows_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    source.write_text("new", encoding="utf-8")
    destination.write_text("old", encoding="utf-8")
    original_replace = model_catalog.os.replace
    attempts = 0

    def flaky_replace(source_path: Path, destination_path: Path) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise PermissionError("locked")
        original_replace(source_path, destination_path)

    monkeypatch.setattr(model_catalog.os, "replace", flaky_replace)
    monkeypatch.setattr(model_catalog.time, "sleep", lambda _delay: None)

    model_catalog._replace_with_retry(source, destination)

    assert attempts == 2
    assert destination.read_text(encoding="utf-8") == "new"


def test_packaged_zhipu_shards_have_glm_windows_and_thinking() -> None:
    """Zhipu shards expose GLM-5.4 1M + thinking and no 128k placeholders."""
    shards_dir = model_catalog.PACKAGED_CATALOG_PATH.parent / f"providers"
    zhipu_ids = (
        f"zhipu-cn",
        f"zhipu-cn-codingplan",
        f"zhipu-intl",
        f"zhipu-intl-codingplan",
    )
    for pid in zhipu_ids:
        shard_path = shards_dir / f"{pid}.json"
        payload = json.loads(shard_path.read_text(encoding=f"utf-8"))
        for model in payload.get(f"models", []):
            assert not (
                model.get(f"max_input_length") == 131072
                and model.get(f"max_input_length_configured") is False
            ), f"Legacy placeholder remained in {shard_path.name}:{model}"

    catalog = model_catalog.load_model_catalog()
    for pid in zhipu_ids:
        by_id = {model.id: model for model in catalog[pid]}
        glm_54 = by_id[f"glm-5.4"]
        assert glm_54.max_input_length == 1_000_000
        assert glm_54.max_output_length == 131_072
        assert glm_54.supports_image is True
        assert glm_54.supports_video is True
        assert glm_54.supports_tool_calling is True
        assert glm_54.thinking_control is not None
        assert glm_54.thinking_control.efforts == [f"low", f"high", f"max"]
        assert glm_54.thinking_control.supports_off is False
        assert by_id[f"glm-5.3"].max_input_length == 1_000_000
        if pid.endswith(f"-codingplan"):
            assert list(by_id) == [f"glm-5.4", f"glm-5.3", f"glm-5.3-flash"]
        else:
            assert by_id[f"glm-5.2"].max_input_length == 1_000_000


def test_builtin_providers_resolve_glm_and_preserve_azure_bounds() -> None:
    """Resolve GLM windows safely without overstating Azure bounds."""
    manager = ProviderManager()
    codingplan = manager.get_provider(f"zhipu-cn-codingplan")
    assert codingplan is not None
    assert codingplan.get_context_size(f"glm-5.4") == 1_000_000
    assert codingplan.get_context_size(f"glm-5.3") == 1_000_000
    assert codingplan.get_context_size(f"glm-5.2") == 1_000_000
    assert codingplan.get_context_size(f"glm-5") == 204_800
    assert codingplan.get_context_size(f"glm-4.6v") == 128_000

    tokenplan = manager.get_provider(f"aliyun-tokenplan")
    assert tokenplan is not None
    assert tokenplan.get_context_size(f"glm-5.4") == 1_048_576
    assert tokenplan.get_context_size(f"glm-5.3") == 1_048_576
    assert tokenplan.get_context_size(f"tokenplan/glm-5.3") == 1_000_000

    azure = manager.get_provider(f"azure-openai")
    assert azure is not None
    assert azure.get_context_size(f"gpt-4.1") == 131_072


def test_stale_ota_cache_does_not_override_upgraded_zhipu_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stale 2026.10.28.1 OTA caches must not revert GLM-5.2 back to 128k."""
    ota_path = tmp_path / f"model_catalog.json"
    local_path = tmp_path / f"model_catalog.local.json"
    ota_payload = {
        f"schema_version": 2,
        f"catalog_version": f"2026.10.28.1",
        f"published_at": f"2026-10-28T00:00:00Z",
        f"providers": {
            f"zhipu-cn-codingplan": {
                f"api_urls": [f"https://open.bigmodel.cn/api/coding/paas/v4"],
                f"models": [
                    {
                        f"id": f"glm-5.2",
                        f"name": f"glm-5.2",
                        f"max_input_length": 131072,
                        f"max_input_length_configured": False,
                    },
                ],
            },
        },
    }
    ota_path.write_text(json.dumps(ota_payload), encoding=f"utf-8")
    monkeypatch.setattr(model_catalog, f"OTA_CATALOG_PATH", ota_path)
    monkeypatch.setattr(model_catalog, f"LOCAL_CATALOG_PATH", local_path)
    model_catalog._read_json.cache_clear()
    model_catalog.read_catalog_cached.cache_clear()

    manager = ProviderManager()
    codingplan = manager.get_provider(f"zhipu-cn-codingplan")
    assert codingplan is not None
    assert codingplan.get_context_size(f"glm-5.2") == 1_000_000

    # Local user catalog override must still take precedence.
    local_payload = {
        f"schema_version": 2,
        f"catalog_version": f"2026.10.28.1",
        f"published_at": f"2026-10-28T00:00:00Z",
        f"providers": {
            f"zhipu-cn-codingplan": {
                f"api_urls": [f"https://open.bigmodel.cn/api/coding/paas/v4"],
                f"models": [
                    {
                        f"id": f"glm-5.2",
                        f"name": f"glm-5.2",
                        f"max_input_length": 131072,
                    },
                ],
            },
        },
    }
    local_path.write_text(json.dumps(local_payload), encoding=f"utf-8")
    model_catalog._read_json.cache_clear()
    model_catalog.read_catalog_cached.cache_clear()
    assert codingplan.get_context_size(f"glm-5.2") == 131_072


def test_update_model_metadata_ignores_non_field_documentation_provenance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-field documentation provenance like model_card must not crash."""
    cache_path = tmp_path / f"model_info.remote.json"
    monkeypatch.setattr(model_catalog, f"METADATA_CACHE_PATH", cache_path)
    payload = json.dumps(
        {
            f"anthropic": {
                f"models": {
                    f"claude-opus-5-5": {
                        f"limit": {f"context": 1_000_000, f"output": 128_000},
                    },
                },
            },
            f"zhipuai": {
                f"models": {
                    f"glm-5.3-flashx": {
                        f"limit": {f"context": 1_000_000, f"output": 131_072},
                    },
                    f"glm-5.9-preview": {
                        f"limit": {f"context": 1_500_000, f"output": 131_072},
                        f"modalities": {f"input": [f"text", f"image"]},
                    },
                },
            },
        },
    ).encode(f"utf-8")
    monkeypatch.setattr(
        model_catalog,
        f"_download_bytes",
        lambda _url, _timeout: payload,
    )

    model_catalog.update_model_metadata()

    refreshed = model_catalog._read_document(cache_path)
    anthropic_models = {
        model.id: model for model in refreshed.providers[f"anthropic"].models
    }
    opus = anthropic_models[f"claude-opus-5-5"]
    assert opus.max_input_length == 1_000_000
    assert opus.thinking_control is not None
    assert f"model_card" in opus.capability_provenance
    assert f"thinking_control" in opus.capability_provenance

    zhipu_models = {
        model.id: model for model in refreshed.providers[f"zhipu-cn"].models
    }
    flashx = zhipu_models[f"glm-5.3-flashx"]
    assert f"model_card" in flashx.capability_provenance
    preview = zhipu_models[f"glm-5.9-preview"]
    assert preview.supports_image is True
    assert preview.supports_audio is False
    assert preview.supports_video is False

    codingplan = ProviderManager().get_provider(f"zhipu-cn-codingplan")
    assert codingplan is not None
    assert codingplan.get_context_size(f"glm-5.9-preview") == 1_500_000

    # Non-field and reserved provenance keys must not be copied into fields.
    card_only = ModelInfo(
        id=f"doc-only",
        name=f"doc-only",
        capability_provenance={
            f"model_card": {f"source": f"documentation"},
            f"id": {f"source": f"documentation"},
        },
    )
    copied_fields: dict[str, object] = {}
    provenance = model_catalog._apply_documented_provenance(
        card_only,
        copied_fields,
    )
    assert copied_fields == {}
    assert set(provenance) == {f"model_card", f"id"}


def test_update_model_metadata_skips_invalid_remote_model_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One invalid remote model entry must not abort the entire refresh."""
    cache_path = tmp_path / f"model_info.remote.json"
    monkeypatch.setattr(model_catalog, f"METADATA_CACHE_PATH", cache_path)
    payload = json.dumps(
        {
            f"alibaba-cn": {
                f"models": {
                    f"qwen-bad": {
                        f"family": f"qwen",
                        f"limit": {f"context": 256_000, f"output": 32_768},
                    },
                    f"qwen-good": {
                        f"family": f"qwen",
                        f"limit": {f"context": 1_000_000, f"output": 65_536},
                    },
                },
            },
        },
    ).encode(f"utf-8")
    monkeypatch.setattr(
        model_catalog,
        f"_download_bytes",
        lambda _url, _timeout: payload,
    )

    real_model_info = model_catalog.ModelInfo

    def guarded_model_info(**kwargs: object) -> ModelInfo:
        if kwargs.get(f"id") == f"qwen-bad":
            return real_model_info(
                id=f"qwen-bad",
                name=f"qwen-bad",
                max_input_length=1,
            )
        return real_model_info(**kwargs)

    monkeypatch.setattr(model_catalog, f"ModelInfo", guarded_model_info)

    model_catalog.update_model_metadata()

    refreshed = model_catalog._read_document(cache_path)
    dashscope = refreshed.providers[f"dashscope"]
    model_ids = [model.id for model in dashscope.models]
    assert model_ids == [f"qwen-good"]
    assert dashscope.template_model_ids == [f"qwen-good"]


def test_update_model_metadata_preserves_cache_when_all_remote_fields_invalid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invalid remote rows must not overwrite the previous good cache."""
    cache_path = tmp_path / f"model_info.remote.json"
    monkeypatch.setattr(model_catalog, f"METADATA_CACHE_PATH", cache_path)

    good_payload = json.dumps(
        {
            f"zhipuai": {
                f"models": {
                    f"glm-5.9-preview": {
                        f"limit": {f"context": 1_500_000, f"output": 131_072},
                        f"modalities": {f"input": [f"text", f"image"]},
                    },
                },
            },
        },
    ).encode(f"utf-8")
    monkeypatch.setattr(
        model_catalog,
        f"_download_bytes",
        lambda _url, _timeout: good_payload,
    )
    model_catalog.update_model_metadata()

    before_bytes = cache_path.read_bytes()
    codingplan = ProviderManager().get_provider(f"zhipu-cn-codingplan")
    assert codingplan is not None
    assert codingplan.get_context_size(f"glm-5.9-preview") == 1_500_000

    # Expire the cache so the next call fetches the broken remote payload.
    expired = time.time() - (model_catalog.METADATA_REFRESH_INTERVAL + 60)
    os.utime(cache_path, (expired, expired))

    # No usable fields remain after validation and documentation filtering.
    bad_payload = json.dumps(
        {
            f"volcengine-coding-plan": {
                f"models": {
                    f"ark-code-latest": {
                        f"limit": {f"context": 100_000, f"output": 4_000},
                        f"tool_call": True,
                    },
                },
            },
            f"anthropic": {
                f"models": {
                    f"claude-opus-5-5": {
                        f"limit": {f"context": f"bad", f"output": 0},
                        f"tool_call": f"yes",
                        f"modalities": {f"input": []},
                        f"release_date": f"not-a-date",
                    },
                },
            },
            f"zhipuai": {
                f"models": {
                    f"glm-5.3": {
                        f"limit": {f"context": 500, f"output": -1},
                        f"modalities": {f"input": [f"unknown", 123]},
                    },
                    f"glm-5.4": {
                        f"limit": {},
                        f"modalities": {f"input": [f"bogus"]},
                    },
                },
            },
        },
    ).encode(f"utf-8")
    monkeypatch.setattr(
        model_catalog,
        f"_download_bytes",
        lambda _url, _timeout: bad_payload,
    )

    with pytest.raises(
        ValueError,
        match=f"Remote catalog contains no model limits",
    ):
        model_catalog.update_model_metadata()

    assert cache_path.read_bytes() == before_bytes
    assert codingplan.get_context_size(f"glm-5.9-preview") == 1_500_000


def test_update_model_metadata_skips_blank_and_surrogate_model_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blank or unpaired-surrogate model IDs are skipped safely."""
    cache_path = tmp_path / f"model_info.remote.json"
    monkeypatch.setattr(model_catalog, f"METADATA_CACHE_PATH", cache_path)
    # Build raw JSON bytes so \ud800 is decoded as an unpaired surrogate.
    mixed_payload = (
        f'{{"zhipuai": {{"models": {{'
        f'"": {{"limit": {{"context": 200000}}}}, '
        f'"   ": {{"limit": {{"context": 200000}}}}, '
        f'"bad-\\ud800-id": {{"limit": {{"context": 200000}}}}, '
        f'"glm-5.9-preview": {{"limit": {{"context": 1500000}}}}'
        f"}}}}}}"
    ).encode(f"utf-8")
    monkeypatch.setattr(
        model_catalog,
        f"_download_bytes",
        lambda _url, _timeout: mixed_payload,
    )

    model_catalog.update_model_metadata()

    refreshed = model_catalog._read_document(cache_path)
    zhipu_ids = [model.id for model in refreshed.providers[f"zhipu-cn"].models]
    assert zhipu_ids == [f"glm-5.9-preview"]

    template_ids = {item[f"id"] for item in list_model_templates()}
    assert f"zhipu-cn/glm-5.9-preview" in template_ids
    assert f"zhipu-cn/" not in template_ids
    assert f"zhipu-cn/   " not in template_ids
    assert not any(f"bad-" in tid for tid in template_ids)

    # A payload containing only invalid IDs fails and preserves the cache.
    before_bytes = cache_path.read_bytes()
    expired = time.time() - (model_catalog.METADATA_REFRESH_INTERVAL + 60)
    os.utime(cache_path, (expired, expired))
    invalid_only = (
        f'{{"zhipuai": {{"models": {{'
        f'"": {{"limit": {{"context": 200000}}}}, '
        f'"   ": {{"limit": {{"context": 200000}}}}, '
        f'"bad-\\ud800-id": {{"limit": {{"context": 200000}}}}'
        f"}}}}}}"
    ).encode(f"utf-8")
    monkeypatch.setattr(
        model_catalog,
        f"_download_bytes",
        lambda _url, _timeout: invalid_only,
    )

    with pytest.raises(
        ValueError,
        match=f"Remote catalog contains no model limits",
    ):
        model_catalog.update_model_metadata()

    assert cache_path.read_bytes() == before_bytes


def test_official_plan_specs_and_unknown_defaults() -> None:
    """Catalog specs must match official declarations and keep unknown."""
    manager = ProviderManager()

    tokenplan = manager.get_provider(f"aliyun-tokenplan")
    assert tokenplan is not None
    tp_pool = {
        m.id: m
        for m in provider_catalog_models(
            f"aliyun-tokenplan",
            tokenplan.base_url,
        )
    }
    assert len(tp_pool) == 25
    assert f"kimi-k3.1-pro" in tp_pool
    assert f"qwen4-35b-a3b" in tp_pool
    assert f"deepseek-v4-flash" not in tp_pool
    q4 = tokenplan.resolve_model_info(f"qwen4-max")
    assert q4.input_token_limit == 983_616
    assert q4.max_output_length == 262_144
    tp_kimi = model_resolution.resolve_model_info(
        tokenplan,
        ModelInfo(id=f"kimi-k3.1-pro", name=f"Kimi K3.1 Pro (Team)"),
    )
    assert tp_kimi.max_output_length is None
    assert tp_kimi.supports_video is False
    tp_glm54 = tokenplan.resolve_model_info(f"glm-5.4")
    assert tp_glm54.max_input_length == 1_048_576
    assert tp_glm54.supports_video is True
    tp_intl = manager.get_provider(f"aliyun-tokenplan-intl")
    assert tp_intl is not None
    tp_intl_glm54 = tp_intl.resolve_model_info(f"glm-5.4")
    assert tp_intl_glm54.max_input_length == 1_048_576
    assert tp_intl_glm54.supports_video is True
    for plan in (tokenplan, tp_intl):
        model = plan.resolve_model_info(f"qwen4-35b-a3b")
        assert model.max_input_length == 1_000_000
        assert model.input_token_limit is None
        assert model.max_output_length is None
    auto = tokenplan.resolve_model_info(f"auto")
    assert auto.supports_image is False
    assert auto.supports_video is False
    assert auto.max_output_length is None
    assert auto.context_length_source == f"default"

    for key in (f"zhipu-cn-codingplan", f"zhipu-intl-codingplan"):
        plan = manager.get_provider(key)
        assert plan is not None
        assert {m.id for m in provider_catalog_models(key, plan.base_url)} == {
            f"glm-5.4",
            f"glm-5.3",
            f"glm-5.3-flash",
        }

    mimo_plan = manager.get_provider(f"mimo-tokenplan")
    assert mimo_plan is not None
    speed = f"mimo-v2.6-pro-ultraspeed"
    assert not mimo_plan.has_model(speed)
    mimo_pool = provider_catalog_models(mimo_plan.id, mimo_plan.base_url)
    assert next(m for m in mimo_pool if m.id == speed).name.endswith(
        f" (Pro/Max)",
    )

    # DashScope: qwen4-max thinking defaults; qwen4-35b-a3b unknown bounds;
    # kimi-k3.1-pro official limits; deepseek-v4-pro-0813 official 1M window.
    dashscope = manager.get_provider(f"dashscope")
    assert dashscope is not None
    ds_q4 = dashscope.resolve_model_info(f"qwen4-max")
    assert ds_q4.input_token_limit == 983_616
    assert ds_q4.max_output_length == 262_144
    ds_q38f = dashscope.resolve_model_info(f"qwen3.8-flash")
    assert ds_q38f.max_input_length == 1_000_000
    assert ds_q38f.input_token_limit == 983_616
    assert ds_q38f.effective_max_input_length == 983_616
    ds_q38o = dashscope.resolve_model_info(f"qwen3.8-omni-flash")
    assert ds_q38o.max_input_length == 1_000_000
    assert ds_q38o.input_token_limit == 983_616
    assert ds_q38o.effective_max_input_length == 983_616
    q35 = dashscope.resolve_model_info(f"qwen4-35b-a3b")
    assert q35.effective_max_input_length == 1_000_000
    assert q35.input_token_limit is None
    assert q35.max_output_length is None
    ds_kimi = dashscope.resolve_model_info(f"kimi-k3.1-pro")
    assert ds_kimi.max_output_length == 1_048_576
    assert ds_kimi.supports_video is False
    assert ds_kimi.thinking_control is not None
    assert ds_kimi.thinking_control.supports_off is True
    ds_glm54 = dashscope.resolve_model_info(f"glm-5.4")
    assert ds_glm54.max_input_length == 1_048_576
    assert ds_glm54.supports_video is True
    assert (
        dashscope.resolve_model_info(f"MiniMax/MiniMax-M4").max_output_length
        is None
    )
    assert (
        dashscope.resolve_model_info(
            f"MiniMax/MiniMax-M3.1-Flash",
        ).max_output_length
        is None
    )
    ds_0813 = model_resolution.resolve_model_info(
        dashscope,
        ModelInfo(id=f"deepseek-v4-pro-0813", name=f"deepseek-v4-pro-0813"),
    )
    assert ds_0813.effective_max_input_length == 1_000_000
    assert ds_0813.max_output_length == 393_216

    # Azure OpenAI: official limits and Chat Completions GPT-6 tool support.
    azure = manager.get_provider(f"azure-openai")
    assert azure is not None
    sol = azure.resolve_model_info(f"gpt-6.2-sol")
    assert sol.max_input_length == 1_050_000
    assert sol.input_token_limit == 922_000
    assert sol.max_output_length == 128_000
    assert sol.supports_tool_calling is False
    mini = azure.resolve_model_info(f"gpt-5.4-mini")
    assert mini.max_input_length == 400_000
    assert mini.input_token_limit == 272_000
    assert mini.max_output_length == 128_000
    assert mini.supports_tool_calling is True

    # Kilo: slimmed to the verified free defaults; dynamic API discovers
    # all other gateway models at runtime (matching openrouter.json).
    kilo = manager.get_provider(f"kilo")
    assert kilo is not None
    assert len(kilo.models) == 10
    kilo_pool = provider_catalog_models(f"kilo", kilo.base_url)
    assert len(kilo_pool) == 10
    assert f"scaledown/toolcall-fast:free" not in {m.id for m in kilo_pool}
    assert all(m.is_free and m.billing == f"free" for m in kilo_pool)
    assert not kilo.has_model(f"google/lyria-4")
    lightning = kilo.resolve_model_info(f"nvidia/nemotron-3.5-lightning:free")
    assert lightning.max_output_length == 65_000
    or_free = kilo.resolve_model_info(f"openrouter/free")
    assert or_free.effective_max_input_length == 200_000
    assert or_free.input_token_limit is None
    assert or_free.max_output_length is None

    # Keep Go-only and retired IDs out of the Zen catalog.
    opencode = manager.get_provider(f"opencode")
    assert opencode is not None
    excluded = {
        f"beam-contributor",
        f"iceman-contributor-free",
        f"glm-5.4",
        f"hy4-flash",
        f"longcat-2.5",
        f"mimo-v2.6-flash",
        f"mimo-v2.6-pro",
        f"minimax-m4",
        f"qwen3.7-plus",
        f"qwen4-max",
        f"step-5",
        f"subq-savant-1.4-free",
    }
    zen = provider_catalog_models(f"opencode", opencode.base_url)
    free = model_catalog.packaged_free_model_ids(
        f"opencode",
        opencode.base_url,
    )
    assert excluded.isdisjoint(m.id for m in zen)
    assert excluded.isdisjoint(free)
    assert f"iceman-free" in free
    assert f"mimo-v2.6-flash-free" in free
    spark = next(m for m in zen if m.id == f"gpt-5.3-codex-spark")
    assert spark.input_token_limit == 128_000

    # Legacy/superseded models removed from defaults.
    kimi_cn = manager.get_provider(f"kimi-cn")
    assert kimi_cn is not None
    assert not kimi_cn.has_model(f"kimi-k3")
    gemini = manager.get_provider(f"gemini")
    assert gemini is not None
    assert not gemini.has_model(f"gemini-2.5-flash-lite")

    kimi_cp = manager.get_provider(f"kimi-codingplan")
    assert kimi_cp is not None
    for model in kimi_cp.models:
        assert kimi_cp.resolve_model_info(model.id).max_output_length is None

    for key, limit in ((f"zhipu-cn", 32_768), (f"zhipu-intl", None)):
        zhipu = manager.get_provider(key)
        assert zhipu is not None
        glm46v = model_resolution.resolve_model_info(
            zhipu,
            ModelInfo(id=f"glm-4.6v-flash", name=f"GLM-4.6V-Flash"),
        )
        assert glm46v.max_output_length == limit
        assert glm46v.is_free is True

    # ModelScope: daily free quota keeps billing unknown.
    modelscope = manager.get_provider(f"modelscope")
    assert modelscope is not None
    qwen4 = modelscope.resolve_model_info(f"Qwen/Qwen4-35B-A3B")
    assert qwen4.effective_max_input_length == 1_048_576
    for model in modelscope.models:
        resolved = modelscope.resolve_model_info(model.id)
        assert resolved.billing == f"unknown"
        assert resolved.is_free is False
