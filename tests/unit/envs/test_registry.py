# -*- coding: utf-8 -*-
"""Tests for environment setting validation."""

from __future__ import annotations

import pytest

from qwenpaw.envs.registry import validate_env_key, validate_env_value
from qwenpaw.utils.runtime_environment import user_environment_key_allowed


def test_active_mount_is_managed_by_the_server() -> None:
    with pytest.raises(ValueError, match="managed internally"):
        validate_env_key("QWENPAW_INTERNAL_HOST_API_BASE_PATH")


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_stream_timeout_rejects_non_finite_values(value: str) -> None:
    """Async timeout settings must be finite."""
    with pytest.raises(ValueError, match="Invalid float value"):
        validate_env_value("QWENPAW_LLM_STREAM_IDLE_TIMEOUT", value)


@pytest.mark.parametrize(
    "key",
    [
        "GIT_SSH_COMMAND",
        "GIT_CONFIG_COUNT",
        "GIT_EXTERNAL_DIFF",
        "GIT_EXEC_PATH",
        "NODE_OPTIONS",
    ],
)
def test_managed_runtime_blocks_git_and_node_control_keys(
    key: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QWENPAW_RUNTIME_ID", "runtime-test")
    assert user_environment_key_allowed(key) is False
    with pytest.raises(ValueError, match="managed internally"):
        validate_env_key(key)


def test_managed_runtime_keeps_regular_user_keys_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QWENPAW_RUNTIME_ID", "runtime-test")
    assert user_environment_key_allowed("MY_CUSTOM_API_KEY") is True
    validate_env_key("MY_CUSTOM_API_KEY")
