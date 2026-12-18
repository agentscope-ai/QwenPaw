# -*- coding: utf-8 -*-
"""Shared parsing and precedence for per-request model selection."""

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from ..utils.logging import sanitize_log_value

logger = logging.getLogger(__name__)

_runtime_model: ContextVar[Any] = ContextVar("runtime_model", default=None)


@contextmanager
def runtime_model_context(model):
    """Expose the executing model to tools without changing agent defaults."""
    token = _runtime_model.set(model)
    try:
        yield
    finally:
        _runtime_model.reset(token)


def current_model_slot():
    """Resolve the executing wrapper's model, including active fallbacks."""
    key = getattr(_runtime_model.get(), "model_key", None)
    if isinstance(key, str) and ":" in key:
        return resolve_model_slot_override(key)
    return None


def is_complete_model_slot(slot: Any) -> bool:
    """Return whether a model slot specifies both provider and model IDs."""
    return bool(slot and slot.provider_id and slot.model)


def global_default_model_slot(manager: Any, *, is_hub: bool) -> Any:
    """Read the global default slot without double-fetching the Hub catalog."""
    if is_hub and hasattr(manager, f"active_model"):
        return manager.active_model
    return manager.get_active_model()


def resolve_disabled_provider_fallback(
    manager: Any,
    *,
    is_hub: bool,
    hub_provider_id: str,
) -> tuple[Any, Any]:
    """Resolve an enabled global default slot when an agent provider is off.

    Returns ``(fallback_slot, None)`` when Hub-managed routing should use the
    Hub-specific catalog path, ``(fallback_slot, fallback_provider)`` for an
    enabled personal global default, or ``(None, None)`` when no usable global
    default exists.
    """
    fallback_slot = global_default_model_slot(manager, is_hub=is_hub)
    if not is_complete_model_slot(fallback_slot):
        return None, None
    if is_hub and fallback_slot.provider_id == hub_provider_id:
        return fallback_slot, None
    fallback_provider = manager.get_provider(fallback_slot.provider_id)
    if fallback_provider is None or not fallback_provider.enabled:
        return None, None
    return fallback_slot, fallback_provider


def select_primary_model(agent_model, default_model=None, request_model=None):
    """Select a parsed request override, agent setting or global default.

    An incomplete saved slot remains selected so consumers can report the
    invalid configuration rather than silently switching providers.
    """
    if (
        request_model is not None
        and request_model.provider_id
        and request_model.model
    ):
        return request_model
    return agent_model or default_model


def request_model_override(request: Any) -> Any:
    """Prefer the direct request override to its request-context fallback."""
    if isinstance(request, dict):
        override = request.get("model_slot_override")
        context = (
            request.get("request_context")
            or (request.get("meta") or {}).get("request_context")
            or {}
        )
    else:
        override = getattr(request, "model_slot_override", None)
        context = getattr(request, "request_context", None) or {}
    if override is None:
        override = context.get("model_slot_override")
    return override


def resolve_model_slot_override(model_slot_override: Any):
    """Parse an optional model slot using the model factory's input forms."""
    from ..config.config import ModelSlotConfig

    if model_slot_override is None:
        return None
    if isinstance(model_slot_override, ModelSlotConfig):
        return model_slot_override
    if isinstance(model_slot_override, dict):
        try:
            return ModelSlotConfig.model_validate(model_slot_override)
        except (ValueError, TypeError):
            logger.warning(
                "Ignoring invalid model_slot_override dict: %s",
                sanitize_log_value(model_slot_override),
            )
    elif isinstance(model_slot_override, str):
        # Model names may themselves contain colons (e.g. version tags).
        provider_id, sep, model_name = model_slot_override.partition(":")
        if sep and provider_id.strip() and model_name.strip():
            return ModelSlotConfig(
                provider_id=provider_id.strip(),
                model=model_name.strip(),
            )
        logger.warning(
            "Ignoring invalid model_slot_override string: %s",
            sanitize_log_value(model_slot_override),
        )
    else:
        logger.warning(
            "Unsupported model_slot_override type: %s",
            sanitize_log_value(type(model_slot_override).__name__),
        )
    return None
