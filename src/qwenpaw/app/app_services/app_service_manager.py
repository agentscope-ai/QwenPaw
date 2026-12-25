# -*- coding: utf-8 -*-
"""Shared tool and approval services for all workspaces."""

from __future__ import annotations

import json
import logging

from .approval_coordinator import ApprovalCoordinator
from ...tool_calls import ToolCoordinator

logger = logging.getLogger(__name__)


class AppServiceManager:
    """Own cross-workspace coordinators. Each workspace owns its sessions."""

    __slots__ = ("tool_coordinator", "approval_coordinator")

    def __init__(self) -> None:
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

    async def stop(self) -> None:
        """Release tool resources when the host shuts down."""
        await self.tool_coordinator.shutdown()


__all__ = ["AppServiceManager"]
