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


@dataclass
class _CooldownState:
    """State of one ``provider_id:model_id`` pair."""

    expires_at: float
    consecutive_failures: int = 0


_states: dict[str, _CooldownState] = {}


def _now() -> float:
    """Return the monotonic clock every deadline is measured against."""
    return time.monotonic()


def model_cooldown_key(provider_id: str, model_id: str) -> str:
    """Return the registry key for one provider/model pair."""
    return f"{provider_id}:{model_id}"


def is_cooldown_eligible(error: Exception | ModelErrorDecision) -> bool:
    """Return whether *error* marks the candidate unusable.

    Covers all fallback-eligible availability errors plus ``authentication``;
    request-level and unclassified errors leave the candidate usable.
    """
    decision = (
        error
        if isinstance(error, ModelErrorDecision)
        else classify_model_error(error)
    )
    return decision.fallback_eligible or decision.kind == f"authentication"


def is_on_cooldown(key: str) -> bool:
    """Return whether *key* is cooling down (expired entries stay for backoff)."""
    state = _states.get(key)
    return state is not None and _now() < state.expires_at


def cooldown_remaining(key: str) -> float:
    """Return the seconds left on *key*, or 0.0 when it is not cooling."""
    state = _states.get(key)
    if state is None:
        return 0.0
    return max(0.0, state.expires_at - _now())


def record_model_failure(
    key: str,
    error: Exception | ModelErrorDecision,
    policy: CooldownPolicy,
) -> float:
    """Record one failure of *key* and return the cooldown duration."""
    if not policy.enabled:
        return 0.0
    decision = (
        error
        if isinstance(error, ModelErrorDecision)
        else classify_model_error(error)
    )
    if not is_cooldown_eligible(decision):
        return 0.0
    state = _states.get(key)
    failures = (state.consecutive_failures if state is not None else 0) + 1
    cooldown = _cooldown_seconds(failures, policy)
    _states[key] = _CooldownState(
        expires_at=_now() + cooldown,
        consecutive_failures=failures,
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


def record_model_success(key: str) -> None:
    """Clear the cooldown and the failure counter for *key*."""
    if _states.pop(key, None) is not None:
        logger.debug(
            f"Model %s is serving again; cooldown cleared",
            sanitize_log_value(key),
        )


def clear_provider_cooldowns(provider_id: str) -> int:
    """Drop every tracked candidate belonging to *provider_id*."""
    if not provider_id:
        return 0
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
    _states.clear()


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
