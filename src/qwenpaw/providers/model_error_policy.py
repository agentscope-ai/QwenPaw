# -*- coding: utf-8 -*-
"""Shared error classification for retries, checks, and model fallback."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import anthropic
import httpx
import openai

from .error_utils import extract_status_code, is_request_body_too_large

RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504, 529})

ModelErrorKind = Literal[
    "authentication",
    "bad_request",
    "context_overflow",
    "request_body_overflow",
    "content_safety",
    "model_not_found",
    "quota_exceeded",
    "rate_limited",
    "transient",
    "unknown",
]

_SDK_RATE_LIMIT_ERRORS = (
    openai.RateLimitError,
    anthropic.RateLimitError,
)
_SDK_TRANSIENT_ERRORS = (
    httpx.NetworkError,
    httpx.TimeoutException,
    httpx.RemoteProtocolError,
    openai.APIConnectionError,
    openai.APITimeoutError,
    openai.InternalServerError,
    anthropic.APIConnectionError,
    anthropic.APITimeoutError,
    anthropic.InternalServerError,
)


def _provider_error_codes(exc: Exception) -> set[str]:
    """Return normalized structured error codes from provider payloads."""
    codes: set[str] = set()
    for payload in (
        getattr(exc, "body", None),
        getattr(exc, "details", None),
    ):
        if not isinstance(payload, dict):
            continue
        for container in (payload, payload.get("error")):
            if not isinstance(container, dict):
                continue
            for key in ("code", "type"):
                value = container.get(key)
                if isinstance(value, str):
                    normalized = value.strip().lower().replace("-", "_")
                    codes.add(normalized.replace(" ", "_"))
    return codes


def _is_sdk_rate_limit(exc: Exception) -> bool:
    """Return whether an installed SDK identifies a rate-limit error."""
    return isinstance(exc, _SDK_RATE_LIMIT_ERRORS)


def _is_sdk_transient(exc: Exception) -> bool:
    """Return whether an installed SDK identifies a transient failure."""
    return isinstance(exc, _SDK_TRANSIENT_ERRORS)


@dataclass(frozen=True, slots=True)
class ModelErrorDecision:
    """Stable model error policy result."""

    kind: ModelErrorKind
    status_code: int | None
    retryable: bool
    fallback_eligible: bool


def classify_model_error(exc: Exception) -> ModelErrorDecision:
    """Classify whether a model error may retry or cross-model fallback."""
    status = extract_status_code(exc)
    message = str(exc).lower()
    provider_codes = _provider_error_codes(exc)
    memory_guard_rejection = (
        "memory guard" in message and "rejected" in message
    )
    if status in {401, 403}:
        kind: ModelErrorKind = "authentication"
    elif status == 404 or "model not found" in message:
        kind = "model_not_found"
    elif status == 429 or _is_sdk_rate_limit(exc):
        kind = "rate_limited"
    elif is_request_body_too_large(exc):
        kind = "request_body_overflow"
    elif (
        status in RETRYABLE_STATUS_CODES
        or isinstance(
            exc,
            (ConnectionError, TimeoutError),
        )
        or _is_sdk_transient(exc)
    ):
        kind = "transient"
    elif any(
        marker in message
        for marker in (
            "context_length",
            "maximum context",
            "too many tokens",
        )
    ) or ("context length" in message and not memory_guard_rejection):
        kind = "context_overflow"
    elif provider_codes & {
        f"content_filter",
        f"data_inspection_failed",
        f"datainspectionfailed",
    } or any(
        marker in message
        for marker in (
            f"content policy",
            f"content_policy",
            f"content safety",
            f"content_safety",
            f"content_filter",
            f"safety_filter",
            f"moderation",
            f"inappropriate content",
            f"sensitive content",
            f"(1026)",
            f"data_inspection_failed",
            f"datainspectionfailed",
        )
    ):
        kind = f"content_safety"
    elif (
        status is not None
        and 400 <= status < 500
        and (
            provider_codes & {"insufficient_quota", "quota_exceeded"}
            or any(
                marker in message
                for marker in (
                    "quota exceeded",
                    "quota_exceeded",
                    "insufficient quota",
                    "insufficient_quota",
                )
            )
        )
    ):
        kind = "quota_exceeded"
    elif (
        status is not None
        and 400 <= status < 500
        and (
            provider_codes & {"rate_limit_exceeded", "too_many_requests"}
            or any(
                marker in message
                for marker in (
                    "rate limit exceeded",
                    "rate_limit_exceeded",
                    "too many requests",
                    "too_many_requests",
                )
            )
        )
    ):
        kind = "rate_limited"
    elif (
        "too many input tokens" in message
        or (
            # Gateways such as Strata phrase it as "prompt (N tokens) + max
            # tokens (M) exceeds the context (C); requests are never
            # truncated".
            "max tokens" in message
            and "exceeds the context" in message
        )
        # Strata also rejects a prompt-only overflow with "request exceeds
        # the context window: prompt (N tokens) leaves no room to answer in
        # the context (M); requests are never truncated".
        or (
            "exceeds the context window" in message
            and "leaves no room to answer" in message
        )
    ):
        kind = "context_overflow"
    elif memory_guard_rejection:
        # Local servers such as oMLX reject a prompt during a momentary
        # memory dip and append remediation advice mentioning context
        # length. The rejection is resource pressure, not a token limit.
        # This sits below all specific classifiers so a rejection that
        # also names a concrete cause keeps that classification.
        kind = "transient"
    elif status is not None and 400 <= status < 500:
        kind = "bad_request"
    else:
        kind = "unknown"
    retryable = kind in {"rate_limited", "transient"}
    fallback_eligible = retryable or kind in {
        "model_not_found",
        "quota_exceeded",
    }
    return ModelErrorDecision(
        kind=kind,
        status_code=status,
        retryable=retryable,
        fallback_eligible=fallback_eligible,
    )


def is_retryable_same_model(exc: Exception) -> bool:
    """Return whether the same model may be retried."""
    return classify_model_error(exc).retryable


def is_fallback_eligible(exc: Exception) -> bool:
    """Return whether the next configured model may be attempted."""
    return classify_model_error(exc).fallback_eligible
