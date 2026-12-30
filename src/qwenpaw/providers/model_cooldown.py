# -*- coding: utf-8 -*-
"""Process-wide cooldown registry for model fallback candidates.

Keyed by ``provider_id:model_id`` and shared across chains on a single
asyncio event loop (no ``await`` between reads and writes).  Durations
grow exponentially per consecutive failure up to ``max_seconds`` and
reset only on success or explicit clearing.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from ..utils.logging import sanitize_log_value
from .model_error_policy import ModelErrorDecision, classify_model_error

logger = logging.getLogger(__name__)

_MAX_TRACKED = 256
_MAX_EXPONENT = 32


@dataclass(frozen=True)
class CooldownPolicy:
    """Durations applied when a candidate fails a fallback hop."""

    enabled: bool = True
    base_seconds: float = 60.0
    max_seconds: float = 3600.0

    @property
    def is_active(self) -> bool:
        """Return whether this policy participates in cooldown tracking."""
        return self.enabled and self.base_seconds > 0.0


@dataclass
class _CooldownState:
    """State of one ``provider_id:model_id`` pair."""

    last_failure_at: float
    expires_at: float
    consecutive_failures: int = 0
    failure_seq: int = 0


_states: dict[str, _CooldownState] = {}
_provider_epochs: dict[str, int] = {}
_failure_seq: int = 0
_reset_generation: int = 0


def _now() -> float:
    """Return the monotonic clock every deadline is measured against."""
    return time.monotonic()


def resolve_cooldown_policy(fallback_policy: Any) -> CooldownPolicy:
    """Build a ``CooldownPolicy`` from config or a legacy duck-type."""
    if fallback_policy is None:
        return CooldownPolicy()
    return CooldownPolicy(
        enabled=bool(
            getattr(fallback_policy, f"cooldown_enabled", True),
        ),
        base_seconds=float(
            getattr(fallback_policy, f"cooldown_base_seconds", 60.0),
        ),
        max_seconds=float(
            getattr(fallback_policy, f"cooldown_max_seconds", 3600.0),
        ),
    )


def model_cooldown_key(provider_id: str, model_id: str) -> str:
    """Return the registry key for one provider/model pair."""
    return f"{provider_id}:{model_id}"


def _provider_epoch(key: str) -> int:
    return _provider_epochs.get(key.partition(f":")[0], 0)


def provider_cooldown_stamp(provider_id: str) -> tuple[int, int]:
    """Capture the reset generation and epoch for one provider instance."""
    return (_reset_generation, _provider_epochs.get(provider_id, 0))


def resolve_provider_cooldown_epoch(key: str, stamp: Any) -> int:
    """Resolve a bound provider stamp against the active epoch table.

    Stamps created before ``reset_model_cooldowns()`` map to epoch ``0`` in
    the current reset generation so reused provider instances stay aligned
    with fresh state while still losing to later updates.
    """
    if (
        isinstance(stamp, tuple)
        and len(stamp) == 2
        and isinstance(stamp[0], int)
        and not isinstance(stamp[0], bool)
        and isinstance(stamp[1], int)
        and not isinstance(stamp[1], bool)
    ):
        generation, epoch = stamp
        return epoch if generation == _reset_generation else 0
    return _provider_epoch(key)


def cooldown_snapshot(keys: tuple[str | None, ...]) -> dict[str, int]:
    """Capture the provider version of each leaf in a fallback chain."""
    return {key: _provider_epoch(key) for key in keys if key is not None}


def cooldown_failure_seq() -> int:
    """Return the monotonic failure counter for staleness checks."""
    return _failure_seq


def is_on_cooldown(key: str, policy: CooldownPolicy | None = None) -> bool:
    """Return whether *key* is cooling down under the given policy."""
    return cooldown_remaining(key, policy) > 0.0


def cooldown_remaining(
    key: str,
    policy: CooldownPolicy | None = None,
) -> float:
    """Use the caller's policy, or the recorded deadline if omitted."""
    state = _states.get(key)
    if state is None or (policy is not None and not policy.is_active):
        return 0.0
    expires_at = state.expires_at
    if policy is not None:
        expires_at = state.last_failure_at + _cooldown_seconds(
            state.consecutive_failures,
            policy,
        )
    return max(0.0, expires_at - _now())


def record_model_failure(
    key: str,
    error: Exception | ModelErrorDecision,
    policy: CooldownPolicy,
    *,
    snapshot: dict[str, int] | None = None,
) -> float:
    """Record one failure of *key* and return the cooldown duration."""
    if not policy.is_active:
        return 0.0
    if snapshot is not None and snapshot.get(key) != _provider_epoch(key):
        return 0.0
    decision = (
        error
        if isinstance(error, ModelErrorDecision)
        else classify_model_error(error)
    )
    if not decision.fallback_eligible:
        return 0.0
    global _failure_seq
    state = _states.get(key)
    failures = (state.consecutive_failures if state is not None else 0) + 1
    cooldown = _cooldown_seconds(failures, policy)
    now = _now()
    _failure_seq += 1
    _states[key] = _CooldownState(
        last_failure_at=now,
        expires_at=now + cooldown,
        consecutive_failures=failures,
        failure_seq=_failure_seq,
    )
    _prune()
    logger.warning(
        f"Model %s cooling down for %.1fs after %d consecutive failure(s) "
        f"(%s)",
        sanitize_log_value(key),
        cooldown,
        failures,
        decision.kind,
    )
    return cooldown


def record_model_success(
    key: str,
    *,
    snapshot: dict[str, int] | None = None,
    max_failure_seq: int | None = None,
) -> None:
    """Clear the cooldown and the failure counter for *key*.

    When *max_failure_seq* is supplied, failures recorded after that point
    stay intact so an earlier in-flight call cannot wipe a fresher cooldown.
    """
    if snapshot is not None and snapshot.get(key) != _provider_epoch(key):
        return
    state = _states.get(key)
    if state is None:
        return
    if max_failure_seq is not None and state.failure_seq > max_failure_seq:
        return
    _states.pop(key, None)
    logger.debug(
        f"Model %s is serving again; cooldown cleared",
        sanitize_log_value(key),
    )


def clear_provider_cooldowns(provider_id: str) -> int:
    """Drop every tracked candidate belonging to *provider_id*."""
    if not provider_id:
        return 0
    # Invalidate old connections even if no failures have been recorded.
    _provider_epochs[provider_id] = _provider_epochs.get(provider_id, 0) + 1
    prefix = f"{provider_id}:"
    stale = [key for key in _states if key.startswith(prefix)]
    for key in stale:
        _states.pop(key, None)
    if stale:
        logger.info(
            f"Cleared %d model cooldown(s) for provider %s",
            len(stale),
            sanitize_log_value(provider_id),
        )
    return len(stale)


def reset_model_cooldowns() -> None:
    """Drop every tracked candidate (test and diagnostics helper)."""
    global _failure_seq, _reset_generation
    _states.clear()
    _provider_epochs.clear()
    _failure_seq = 0
    _reset_generation += 1


def _cooldown_seconds(failures: int, policy: CooldownPolicy) -> float:
    """Return exponential backoff ``min(max_seconds, base * 2**(n-1))``."""
    base = max(0.0, policy.base_seconds)
    if base <= 0.0:
        return 0.0
    ceiling = max(base, policy.max_seconds)
    exponent = min(max(0, failures - 1), _MAX_EXPONENT)
    return min(ceiling, base * (2**exponent))


def _prune() -> None:
    """Evict the earliest-expiring entries once the registry exceeds its cap.

    Dropping earliest expiries avoids putting a still-broken candidate back
    ahead of healthy ones.
    """
    overflow = len(_states) - _MAX_TRACKED
    if overflow <= 0:
        return
    ordered = sorted(
        _states.items(),
        key=lambda item: item[1].expires_at,
    )
    for key, _state in ordered[:overflow]:
        _states.pop(key, None)
