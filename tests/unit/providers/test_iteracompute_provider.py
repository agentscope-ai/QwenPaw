# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Unit tests for the built-in IteraCompute provider."""

from __future__ import annotations

from types import SimpleNamespace

from qwenpaw.providers.iteracompute_provider import IteraComputeProvider
from qwenpaw.providers.model_catalog import load_model_catalog
from qwenpaw.providers.provider_catalog import (
    BUILTIN_PROVIDERS,
    PROVIDER_ITERACOMPUTE,
)
from qwenpaw.providers.provider_discovery_policy import (
    BUILTIN_DISCOVERY_POLICIES,
)


def test_iteracompute_registered_in_builtin_catalog_and_policy() -> None:
    assert PROVIDER_ITERACOMPUTE in BUILTIN_PROVIDERS
    assert PROVIDER_ITERACOMPUTE.id == "iteracompute"
    assert PROVIDER_ITERACOMPUTE.base_url == "https://api.iteracompute.com/v1"
    assert PROVIDER_ITERACOMPUTE.support_model_discovery is True
    assert PROVIDER_ITERACOMPUTE.discovery_strategy == "openai_models"
    assert PROVIDER_ITERACOMPUTE.discovery_requires_auth is False
    assert "iteracompute" in BUILTIN_DISCOVERY_POLICIES
    assert PROVIDER_ITERACOMPUTE.cache_capabilities("z-ai/glm-5.3") == {
        "implicit",
    }
    assert PROVIDER_ITERACOMPUTE.meta.get("api_key_url") == (
        "https://iteracompute.com/api-keys"
    )


def test_iteracompute_converts_per_1m_pricing_to_per_token() -> None:
    row = SimpleNamespace(
        id="z-ai/glm-5.3",
        is_free=False,
        pricing={
            "currency": "USD",
            "unit": "per_1m_tokens",
            "input": "0.82",
            "cached_input": "0.2",
            "cache_write": None,
            "output": "2.88",
        },
    )
    parsed = IteraComputeProvider.parse_model_pricing(row)
    assert parsed["billing"] == "paid"
    assert parsed["is_free"] is False
    assert parsed["billing_source"] == "api"
    assert parsed["pricing"] == {
        "prompt": "0.00000082",
        "completion": "0.00000288",
        "input_cache_read": "0.0000002",
    }


def test_iteracompute_preserves_standard_per_token_pricing() -> None:
    row = SimpleNamespace(
        id="qwen-chat",
        pricing={"prompt": "0", "completion": "0"},
    )
    parsed = IteraComputeProvider.parse_model_pricing(row)
    assert parsed["billing"] == "free"
    assert parsed["is_free"] is True
    assert parsed["pricing"] == {"prompt": "0", "completion": "0"}


def test_iteracompute_filters_non_chat_routes_and_reads_disclosure() -> None:
    payload = SimpleNamespace(
        data=[
            SimpleNamespace(
                id="deepseek/deepseek-v4.1-flash",
                created=0,
                context_window=1048576,
                max_output_tokens=390000,
                is_free=False,
                pricing={
                    "unit": "per_1m_tokens",
                    "input": "0.25",
                    "cached_input": "0.025",
                    "output": "0.4",
                },
                model_disclosure={
                    "request_contract": {
                        "gateway_endpoints": [
                            "/v1/chat/completions",
                            "/v1/responses",
                        ],
                    },
                    "model_parameters": {
                        "features": {"vision": True, "tools": True},
                    },
                },
            ),
            SimpleNamespace(
                id="minimax/MiniMax-H3-Max",
                created=0,
                model_disclosure={
                    "request_contract": {
                        "gateway_endpoints": [
                            "/v1/videos",
                            "/v1/videos/{video_id}",
                        ],
                    },
                },
            ),
            SimpleNamespace(
                id="Auto",
                created=0,
                is_free=False,
                model_disclosure={
                    "model_parameters": {
                        "limits": {
                            "context_tokens": 1000000,
                            "max_output_tokens": 128000,
                        },
                        "features": {"vision": True, "tools": True},
                    },
                },
            ),
        ],
    )
    models = IteraComputeProvider._normalize_models_payload(payload)
    assert [m.id for m in models] == [
        "deepseek/deepseek-v4.1-flash",
        "Auto",
    ]
    ds = models[0]
    assert ds.max_input_length_auto_detected == 1048576
    assert ds.max_output_length == 390000
    assert ds.max_output_length_source == "api"
    assert ds.supports_image is True
    assert ds.supports_tool_calling is True
    assert ds.pricing["prompt"] == "0.00000025"

    auto = models[1]
    assert auto.max_input_length_auto_detected == 1000000
    assert auto.max_output_length == 128000
    assert auto.billing == "paid"


def test_iteracompute_packaged_catalog_loads_defaults() -> None:
    catalog = load_model_catalog()
    assert "iteracompute" in catalog
    ids = [m.id for m in catalog["iteracompute"]]
    assert "Auto" in ids
    assert "deepseek/deepseek-v4.1-flash" in ids
    assert "z-ai/glm-5.3" in ids
    assert all(m.billing == "paid" for m in catalog["iteracompute"])
