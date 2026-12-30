# -*- coding: utf-8 -*-
"""Plugin provider registry operations for ProviderManager."""

from __future__ import annotations

import logging
from typing import Any

from .model_cooldown import clear_provider_cooldowns
from .provider import Provider, ProviderInfo

logger = logging.getLogger(__name__)


class PluginProviderRegistry:
    """Manage plugin provider instances and in-memory registrations."""

    def __init__(self, manager: Any) -> None:
        self._manager = manager

    def get_provider(self, provider_id: str) -> Provider | None:
        """Materialize one registered plugin provider."""
        normalize_id = getattr(self._manager, "_normalize_provider_id")
        provider_key = normalize_id(provider_id)
        registration = self._manager.plugin_providers.get(provider_key)
        if registration is None:
            return None
        provider_info = registration["info"]
        provider_class = registration["class"]
        provider = provider_class(**provider_info.model_dump())
        epoch = getattr(provider_info, f"_cooldown_epoch", None)
        if epoch is not None:
            # Preserve the snapshot epoch that this materialized instance uses.
            # pylint: disable-next=protected-access
            provider._cooldown_epoch = epoch
        return provider

    def list_provider_infos(self) -> list[ProviderInfo]:
        """Return plugin provider snapshots without materializing clients."""
        return [
            registration["info"]
            for registration in self._manager.plugin_providers.values()
        ]

    def unregister(self, provider_id: str) -> bool:
        """Remove a plugin registration while retaining persisted config."""
        normalize_id = getattr(self._manager, "_normalize_provider_id")
        provider_key = normalize_id(provider_id)
        if provider_key not in self._manager.plugin_providers:
            logger.debug(
                "Plugin provider '%s' is not registered in memory",
                provider_id,
            )
            return False
        registration = self._manager.plugin_providers.pop(provider_key)
        bump_revision = getattr(self._manager, "_bump_provider_revision")
        bump_revision(provider_key)
        clear_provider_cooldowns(registration[f"info"].id)
        logger.info(
            f"Unregistered plugin provider '{provider_id}' from memory",
        )
        return True
