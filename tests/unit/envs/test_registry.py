# -*- coding: utf-8 -*-
"""Tests for environment setting validation."""

from __future__ import annotations

import pytest

from qwenpaw.envs.registry import validate_env_key, validate_env_value


def test_active_mount_is_managed_by_the_server() -> None:
    with pytest.raises(ValueError, match="managed internally"):
        validate_env_key("QWENPAW_INTERNAL_HOST_API_BASE_PATH")


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_stream_timeout_rejects_non_finite_values(value: str) -> None:
    """Async timeout settings must be finite."""
    with pytest.raises(ValueError, match="Invalid float value"):
        validate_env_value("QWENPAW_LLM_STREAM_IDLE_TIMEOUT", value)
