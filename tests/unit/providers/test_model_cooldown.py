# -*- coding: utf-8 -*-
"""Tests for the model fallback cooldown registry."""

# pylint: disable=protected-access

from __future__ import annotations

import logging

from pydantic import ValidationError
import pytest

from qwenpaw.config.config import FallbackPolicyConfig
from qwenpaw.providers import model_cooldown
from qwenpaw.providers.model_cooldown import (
    CooldownPolicy,
    clear_provider_cooldowns,
    cooldown_failure_seq,
    cooldown_remaining,
    is_on_cooldown,
    model_cooldown_key,
    provider_cooldown_epoch,
    record_model_failure,
    record_model_success,
    reset_model_cooldowns,
    resolve_cooldown_policy,
)


class _HttpError(Exception):
    """Exception carrying an HTTP status."""

    def __init__(
        self,
        status_code: int,
        message: str | None = None,
    ) -> None:
        super().__init__(message or f"HTTP {status_code}")
        self.status_code = status_code


_KEY = f"provider:model"
_POLICY = CooldownPolicy()
_ELIGIBLE_ERRORS = (
    _HttpError(429),
    _HttpError(503),
    _HttpError(404),
    _HttpError(402, f"quota exceeded"),
)
_INELIGIBLE_ERRORS = (
    _HttpError(401),
    _HttpError(403),
    _HttpError(400),
    _HttpError(413, f"request entity too large"),
    ValueError(f"context length exceeded"),
    ValueError(f"content policy violation"),
    RuntimeError(f"unclassified provider failure"),
)


def test_untracked_key_defaults_and_harmless_success() -> None:
    assert is_on_cooldown(_KEY) is False
    assert cooldown_remaining(_KEY) == 0.0
    record_model_success(_KEY)
    assert is_on_cooldown(_KEY) is False


def test_backoff_doubles_to_cap_and_persists_across_expiry(
    cooldown_clock,
) -> None:
    policy = CooldownPolicy(base_seconds=60.0, max_seconds=200.0)
    assert record_model_failure(_KEY, _HttpError(429), policy) == 60.0
    assert is_on_cooldown(_KEY) is True
    assert cooldown_remaining(_KEY) == 60.0

    # Expiry stops skipping, but a repeat failure still escalates.
    cooldown_clock.value += 61.0
    assert is_on_cooldown(_KEY) is False
    assert cooldown_remaining(_KEY) == 0.0
    lengths = [
        record_model_failure(_KEY, _HttpError(503), policy) for _ in range(3)
    ]
    assert lengths == [120.0, 200.0, 200.0]

    # Success clears both the window and the failure counter.
    record_model_success(_KEY)
    assert is_on_cooldown(_KEY) is False
    assert record_model_failure(_KEY, _HttpError(503), policy) == 60.0


@pytest.mark.parametrize(f"exc", _ELIGIBLE_ERRORS)
def test_availability_errors_are_eligible(exc) -> None:
    assert record_model_failure(_KEY, exc, _POLICY) > 0.0
    assert is_on_cooldown(_KEY) is True


@pytest.mark.parametrize(f"exc", _INELIGIBLE_ERRORS)
def test_request_level_errors_do_not_cool_down(exc) -> None:
    assert record_model_failure(_KEY, exc, _POLICY) == 0.0
    assert is_on_cooldown(_KEY) is False


@pytest.mark.parametrize(
    f"policy",
    [CooldownPolicy(enabled=False), CooldownPolicy(base_seconds=0.0)],
)
def test_disabled_or_zero_base_policy_never_skips(policy) -> None:
    assert policy.is_active is False
    assert record_model_failure(_KEY, _HttpError(503), policy) == 0.0
    assert is_on_cooldown(_KEY) is False
    assert is_on_cooldown(_KEY, _POLICY) is False
    assert _KEY not in model_cooldown._states


def test_keys_isolation_format_and_reset() -> None:
    assert model_cooldown_key(f"", f"model") == f":model"
    assert model_cooldown_key(f"a", f"m") == f"a:m"
    record_model_failure(f"provider:one", _HttpError(503), _POLICY)
    assert is_on_cooldown(f"provider:one") is True
    assert is_on_cooldown(f"provider:two") is False

    reset_model_cooldowns()
    assert is_on_cooldown(f"provider:one") is False


def test_reset_preserves_failure_order_for_inflight_requests() -> None:
    record_model_failure(_KEY, _HttpError(503), _POLICY)
    attempt_seq = cooldown_failure_seq()

    reset_model_cooldowns()
    record_model_failure(_KEY, _HttpError(503), _POLICY)
    record_model_success(_KEY, max_failure_seq=attempt_seq)

    assert is_on_cooldown(_KEY)


def test_registry_evicts_earliest_expiry_at_cap(cooldown_clock) -> None:
    newest = model_cooldown._MAX_TRACKED + 9
    for index in range(newest + 1):
        cooldown_clock.value += 1.0
        record_model_failure(f"provider:m{index}", _HttpError(503), _POLICY)

    assert len(model_cooldown._states) == model_cooldown._MAX_TRACKED
    assert f"provider:m0" not in model_cooldown._states
    assert is_on_cooldown(f"provider:m{newest}") is True


def test_clear_provider_cooldowns_exact_prefix_and_empty_noop() -> None:
    for key in (
        f"openai:gpt-4o",
        f"openai:gpt-4o-mini",
        f"openai-compatible:gpt-4o",
        f"anthropic:claude",
        f":primary",
    ):
        record_model_failure(key, _HttpError(503), _POLICY)

    assert clear_provider_cooldowns(f"") == 0
    assert clear_provider_cooldowns(f"openai") == 2
    assert is_on_cooldown(f"openai:gpt-4o") is False
    assert is_on_cooldown(f"openai:gpt-4o-mini") is False
    assert is_on_cooldown(f"openai-compatible:gpt-4o") is True
    assert is_on_cooldown(f"anthropic:claude") is True
    assert is_on_cooldown(f":primary") is True


def test_clear_invalidates_only_inflight_writes_for_that_provider() -> None:
    other = f"other:model"
    before = {
        _KEY: provider_cooldown_epoch(f"provider"),
        other: provider_cooldown_epoch(f"other"),
    }
    assert clear_provider_cooldowns(f"provider") == 0

    error = _HttpError(503)
    assert record_model_failure(_KEY, error, _POLICY, snapshot=before) == 0
    record_model_failure(other, error, _POLICY, snapshot=before)
    assert is_on_cooldown(other) is True

    after = {_KEY: provider_cooldown_epoch(f"provider")}
    record_model_failure(_KEY, error, _POLICY, snapshot=after)
    record_model_success(_KEY, snapshot=before)
    assert is_on_cooldown(_KEY) is True
    record_model_success(_KEY, snapshot=after)
    assert is_on_cooldown(_KEY) is False


def test_success_ignores_failure_recorded_after_attempt_started(
    cooldown_clock,
) -> None:
    """An older attempt must not clear a fresher failure, even in one tick."""
    _ = cooldown_clock
    other = f"other:model"
    before_failure = cooldown_failure_seq()

    assert record_model_failure(_KEY, _HttpError(429), _POLICY) == 60.0
    record_model_success(_KEY, max_failure_seq=before_failure)
    assert is_on_cooldown(_KEY) is True
    assert cooldown_remaining(_KEY) == 60.0

    # Unrelated failures on another model do not block clearing _KEY's older
    # cooldown once a post-failure attempt succeeds.
    after_first = cooldown_failure_seq()
    record_model_failure(other, _HttpError(503), _POLICY)
    record_model_success(_KEY, max_failure_seq=after_first)
    assert is_on_cooldown(_KEY) is False
    assert is_on_cooldown(other) is True

    # A second failure on _KEY is still protected against an earlier attempt.
    record_model_failure(_KEY, _HttpError(429), _POLICY)
    after_retry = cooldown_failure_seq()
    assert record_model_failure(_KEY, _HttpError(429), _POLICY) == 120.0
    record_model_success(_KEY, max_failure_seq=after_retry)
    assert cooldown_remaining(_KEY) == 120.0


def test_clear_provider_cooldowns_sanitizes_logged_provider_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    unsafe_id = f"bad\r\nforged"
    record_model_failure(f"{unsafe_id}:m1", _HttpError(503), _POLICY)

    with caplog.at_level(logging.INFO, logger=model_cooldown.__name__):
        assert clear_provider_cooldowns(unsafe_id) == 1

    messages = [record.getMessage() for record in caplog.records]
    assert any(f"bad\\r\\nforged" in message for message in messages)
    assert all(f"\n" not in message for message in messages)


def test_fallback_policy_config_rejects_max_below_base() -> None:
    with pytest.raises(ValidationError, match=f"cooldown_max_seconds"):
        FallbackPolicyConfig(
            cooldown_base_seconds=120.0,
            cooldown_max_seconds=60.0,
        )

    equal = FallbackPolicyConfig(
        cooldown_base_seconds=0.0,
        cooldown_max_seconds=0.0,
    )
    assert (equal.cooldown_base_seconds, equal.cooldown_max_seconds) == (
        0.0,
        0.0,
    )


def test_resolve_cooldown_policy_handles_config_legacy_and_none() -> None:
    assert resolve_cooldown_policy(None) == CooldownPolicy()
    cfg = FallbackPolicyConfig(
        cooldown_enabled=False,
        cooldown_base_seconds=15.0,
        cooldown_max_seconds=120.0,
    )
    assert resolve_cooldown_policy(cfg) == CooldownPolicy(
        enabled=False,
        base_seconds=15.0,
        max_seconds=120.0,
    )
    assert resolve_cooldown_policy(object()) == CooldownPolicy()
