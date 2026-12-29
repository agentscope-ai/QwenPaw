# -*- coding: utf-8 -*-
"""Explicit provider evidence preserved across tool history conversions."""

from typing import Any


def tool_timing(data: dict[str, Any]) -> dict[str, Any]:
    """Keep only provider timings representable exactly in JavaScript."""
    provider = data.get("provider_type")
    duration = data.get("duration_ms")
    if (
        isinstance(provider, str)
        and provider.strip()
        and type(duration) is int
        and 0 <= duration < 2**53
    ):
        return {"provider_type": provider, "duration_ms": duration}
    return {}


def tool_evidence(data: dict[str, Any]) -> dict[str, Any]:
    """Never infer an outcome from the envelope or the output text."""
    fields: dict[str, Any] = {}
    timing = tool_timing(data)
    if timing:
        fields["metadata"] = timing
    status = data.get("status")
    error = data.get("is_error")
    denied = data.get("permission_denied") is True
    if status in ("interrupted", "cancelled", "canceled"):
        fields["state"] = "interrupted"
    elif status in ("declined", "denied") or denied:
        fields["state"] = "denied"
    elif status in ("failed", "error") or error is True:
        fields["state"] = "error"
    elif status in ("completed", "success") or error is False:
        fields["state"] = "success"
    return fields
