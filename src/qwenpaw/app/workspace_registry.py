# -*- coding: utf-8 -*-
"""WorkspaceRegistry — creates bootstrapped ``Workspace`` instances.

Extends ``MultiAgentManager`` with:
- ``app_services`` reference (cross-workspace shared)
- ``bootstrap_plugins_kwargs`` — the 5 built-in class lists discovered
  once at lifespan startup, injected into each new Workspace

The parent's ``Workspace`` creation is overridden to produce fully
bootstrapped instances.  All other behaviour (lazy loading, hot reload,
parallel startup) is inherited unchanged.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .multi_agent_manager import MultiAgentManager

logger = logging.getLogger(__name__)


class WorkspaceRegistry(MultiAgentManager):
    """MultiAgentManager that creates bootstrapped ``Workspace`` instances."""

    def __init__(
        self,
        *,
        app_services: Any = None,
        bootstrap_plugins_kwargs: dict[str, Any] | None = None,
        startup_plugins_ready: asyncio.Future[None] | None = None,
    ) -> None:
        super().__init__()
        self.app_services = app_services
        self._bootstrap_kwargs = bootstrap_plugins_kwargs or {}
        self._startup_plugins_ready = startup_plugins_ready

    async def _get_agent(self, agent_id: str) -> Any:
        """Wait for plugins inside the manager's tracked startup operation."""
        if self._startup_plugins_ready is not None:
            # A disconnected request must not cancel registration for others.
            await asyncio.shield(self._startup_plugins_ready)
        return await super()._get_agent(agent_id)

    def _create_workspace(self, agent_id: str, workspace_dir: str) -> Any:
        """Override to run bootstrap_plugins after creation."""
        from .workspace import Workspace

        from .automation import providers

        workspace = Workspace(
            agent_id=agent_id,
            workspace_dir=workspace_dir,
            automation=providers(self.app_services),
        )
        if self._bootstrap_kwargs:
            workspace.bootstrap_plugins(**self._bootstrap_kwargs)
        if self.app_services is not None:
            workspace.set_app_services(self.app_services)
        return workspace


__all__ = ["WorkspaceRegistry"]
