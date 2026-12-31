# -*- coding: utf-8 -*-
"""Shared tool and approval services for all workspaces."""

from __future__ import annotations

import json
import logging

from ..automation import DEFAULT, Automation
from .approval_coordinator import ApprovalCoordinator
from ...tool_calls import ToolCoordinator

logger = logging.getLogger(__name__)


class AppServiceManager:
    """Own cross-workspace coordinators. Each workspace owns its sessions."""

    __slots__ = (
        "tool_coordinator",
        "approval_coordinator",
        "events",
        "automation",
        "_workers",
    )

    def __init__(self, automation: Automation = DEFAULT) -> None:
        from ...constant import WORKING_DIR
        from ..subscriptions import EventService

        self.events = EventService(WORKING_DIR / "subscriptions.sqlite3")
        self.automation = automation
        self._workers = ()
        automation.install(self.events)
        self.tool_coordinator = ToolCoordinator(
            offload_on_deadline=self._load_offload_policy(),
        )
        self.approval_coordinator = ApprovalCoordinator()

    @staticmethod
    def _load_offload_policy() -> bool:
        """Read offload_policy from settings.json at startup."""
        try:
            from ...constant import WORKING_DIR

            settings_file = WORKING_DIR / "settings.json"
            if settings_file.is_file():
                data = json.loads(settings_file.read_text("utf-8"))
                return data.get("offload_policy") == "offload"
        except Exception:
            logger.debug("Could not load offload_policy, using default")
        return False

    async def chats_changed(self, agent_id, deleted):
        """Retire grants only on deletion. Archiving just suspends delivery."""
        from .. import task_store

        try:
            await self.events.chats_changed(agent_id, deleted)
        finally:
            if deleted:
                await task_store.revoke_caller(agent_id, set(deleted))

    async def agent_deleted(self, agent_id):
        """Revoke subscriptions and outstanding continuations on removal."""
        from .. import task_store

        try:
            await self.events.agent_deleted(agent_id)
        finally:
            await task_store.revoke_caller(agent_id)

    async def start(self, manager):
        self.events.start(manager)
        if not self._workers:
            try:
                self._workers = await self.automation.start(
                    manager,
                    self.events,
                )
            except BaseException:
                await self.events.close()
                raise

    async def stop_workers(self):
        await self.automation.stop_workers(self._workers)
        self._workers = ()
        await self.events.close()

    async def stop(self) -> None:
        """Release tool resources when the host shuts down."""
        await self.stop_workers()
        await self.tool_coordinator.shutdown()


__all__ = ["AppServiceManager"]
