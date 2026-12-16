# -*- coding: utf-8 -*-
"""IteraCompute OpenAI-compatible multi-vendor provider."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar, List

from .model_billing import classify_pricing
from .model_info import ModelInfo, release_date
from .openai_provider import OpenAIProvider

_ONE_MILLION = Decimal("1000000")
_CHAT_ENDPOINT_MARKERS = (
    "/chat/completions",
    "/responses",
    "/messages",
)
_PER_1M_TO_PER_TOKEN_KEYS = (
    ("input", "prompt"),
    ("output", "completion"),
    ("cached_input", "input_cache_read"),
    ("cache_write", "input_cache_write"),
)


def _per_1m_to_per_token(value: Any) -> str | None:
    """Convert a USD-per-1M-tokens price into a normalized per-token string."""
    if value is None or value == "":
        return None
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not dec.is_finite() or dec < 0:
        return None
    scaled = dec / _ONE_MILLION
    if scaled == 0:
        return "0"
    text = format(scaled.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _extract_model_disclosure(row: Any) -> dict[str, Any]:
    """Read optional IteraCompute model_disclosure metadata from a model row."""
    disclosure = (
        row.get("model_disclosure")
        if isinstance(row, dict)
        else getattr(row, "model_disclosure", None)
    )
    return disclosure if isinstance(disclosure, dict) else {}


def _is_non_chat_disclosure(disclosure: dict[str, Any]) -> bool:
    """Return True when request_contract declares only non-chat endpoints."""
    contract = disclosure.get("request_contract")
    if not isinstance(contract, dict):
        return False
    endpoints = contract.get("gateway_endpoints")
    if not isinstance(endpoints, list) or not endpoints:
        return False
    normalized = [str(ep).lower() for ep in endpoints if ep]
    if not normalized:
        return False
    return not any(
        marker in ep for ep in normalized for marker in _CHAT_ENDPOINT_MARKERS
    )


class IteraComputeProvider(OpenAIProvider):
    """IteraCompute gateway provider with per-1M pricing and chat filtering."""

    cache_modes: ClassVar[frozenset[str]] = frozenset({"implicit"})
    cache_documentation: ClassVar[
        str | None
    ] = "https://iteracompute.com/docs.html"

    @classmethod
    def parse_model_pricing(cls, row: Any) -> dict[str, Any]:
        """Convert IteraCompute per-1M pricing to QwenPaw per-token pricing."""
        raw_pricing = (
            row.get("pricing")
            if isinstance(row, dict)
            else getattr(row, "pricing", None)
        )
        if isinstance(raw_pricing, dict) and not (
            "prompt" in raw_pricing or "completion" in raw_pricing
        ):
            if (
                raw_pricing.get("unit") == "per_1m_tokens"
                or "input" in raw_pricing
                or "output" in raw_pricing
            ):
                pricing: dict[str, str] = {}
                for src_key, dst_key in _PER_1M_TO_PER_TOKEN_KEYS:
                    converted = _per_1m_to_per_token(raw_pricing.get(src_key))
                    if converted is not None:
                        pricing[dst_key] = converted
                flag = getattr(row, "isFree", getattr(row, "is_free", None))
                billing = classify_pricing(pricing, flag)
                return {
                    "pricing": pricing,
                    "billing": billing,
                    "is_free": billing == "free",
                    "billing_source": "api",
                }
        return super().parse_model_pricing(row)

    @classmethod
    def _normalize_models_payload(cls, payload: Any) -> List[ModelInfo]:
        """Normalize /v1/models rows while filtering non-chat media routes."""
        models: List[ModelInfo] = []
        seen: set[str] = set()
        rows = getattr(payload, "data", [])
        for row in rows or []:
            model_id = str(getattr(row, "id", "") or "").strip()
            if not model_id or model_id in seen:
                continue
            disclosure = _extract_model_disclosure(row)
            if _is_non_chat_disclosure(disclosure):
                continue
            seen.add(model_id)

            model_name = (
                str(getattr(row, "name", "") or model_id).strip() or model_id
            )
            metadata: dict[str, Any] = {
                **cls.parse_model_pricing(row),
                "released_at": release_date(getattr(row, "created", None)),
            }

            params = disclosure.get("model_parameters")
            raw_limits = (
                params.get("limits") if isinstance(params, dict) else None
            )
            limits: dict[str, Any] = (
                raw_limits if isinstance(raw_limits, dict) else {}
            )
            raw_features = (
                params.get("features") if isinstance(params, dict) else None
            )
            features: dict[str, Any] = (
                raw_features if isinstance(raw_features, dict) else {}
            )

            ctx_val = None
            for field in (
                "context_length",
                "max_model_len",
                "max_context_length",
                "context_window",
            ):
                candidate = getattr(row, field, None)
                if isinstance(candidate, (int, float)) and candidate >= 1000:
                    ctx_val = int(candidate)
                    break
            if ctx_val is None:
                limit_ctx = limits.get("context_tokens")
                if isinstance(limit_ctx, (int, float)) and limit_ctx >= 1000:
                    ctx_val = int(limit_ctx)
            if ctx_val is not None:
                metadata["max_input_length_auto_detected"] = ctx_val

            output_limit = getattr(row, "max_output_tokens", None)
            if not (
                isinstance(output_limit, (int, float)) and output_limit > 0
            ):
                output_limit = limits.get("max_output_tokens")
            if isinstance(output_limit, (int, float)) and output_limit > 0:
                metadata["max_output_length"] = int(output_limit)
                metadata["max_output_length_source"] = "api"

            if isinstance(features.get("vision"), bool):
                metadata["supports_image"] = features["vision"]
            if isinstance(features.get("tools"), bool):
                metadata["supports_tool_calling"] = features["tools"]

            models.append(
                ModelInfo(id=model_id, name=model_name, **metadata),
            )
        return models
