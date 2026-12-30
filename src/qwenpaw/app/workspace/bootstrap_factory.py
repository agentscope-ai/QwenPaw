# -*- coding: utf-8 -*-
"""Unified Workspace bootstrap factory.

Shared by the web app lifespan and ACP server to eliminate duplicated
bootstrap logic that previously drifted independently.
"""
from __future__ import annotations

import logging
from typing import Any

from ...tool_calls import ToolCoordinator

logger = logging.getLogger(__name__)


class WorkspaceBootstrapFactory:
    """Build the kwargs dict consumed by ``Workspace.bootstrap_plugins()``.

    Components are split into two tiers:

    * **Required** – missing triggers a warning log (not silent).
    * **Optional** – missing is silently skipped (debug log only).
    """

    @staticmethod
    def build_bootstrap_kwargs(
        tool_coordinator: ToolCoordinator,
        extra_command_specs: list[Any] | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}

        # --- Required components (warn on failure) -----------------------

        try:
            from ...agents.tools import discover_builtin_tool_funcs

            kwargs["builtin_tool_funcs"] = discover_builtin_tool_funcs()
        except Exception:
            logger.warning(
                "Bootstrap: builtin_tool_funcs unavailable",
                exc_info=True,
            )

        try:
            from ...runtime.builtin_commands import (
                collect_builtin_command_specs,
                get_skill_fallback_handler,
            )

            kwargs["builtin_command_specs"] = collect_builtin_command_specs()
            kwargs["builtin_fallback_handler"] = get_skill_fallback_handler()
        except Exception:
            logger.warning(
                "Bootstrap: builtin_command_specs unavailable",
                exc_info=True,
            )

        try:
            from ...hooks.bootstrap.bootstrap_hook import BootstrapHook
            from ...hooks.cron.cron_hook import (
                CronContextHook,
                CronMemoryIsolateHook,
                CronMemoryRestoreHook,
            )
            from ...hooks.error.error_hook import (
                CancelCleanupHook,
                ErrorNormalizeHook,
            )
            from ...hooks.request_setup.agent_context_hook import (
                AgentContextVarsSetupHook,
            )
            from ...hooks.request_setup.contextvars_hook import (
                ContextVarsSetupHook,
                MailF1CleanupHook,
            )
            from ...hooks.request_setup.media_hook import MediaProcessHook
            from ...hooks.session.session_hook import (
                SessionLoadHook,
                SessionSaveHook,
            )
            from ...hooks.skill_env.skill_env_hook import (
                SkillEnvCleanupHook,
                SkillEnvHook,
            )
            from ...checkpoints.hooks import (
                CheckpointAutoSnapshotHook,
                CheckpointQueryGateHook,
            )

            kwargs["builtin_hook_clses"] = [
                CronContextHook,
                CronMemoryIsolateHook,
                CronMemoryRestoreHook,
                SessionLoadHook,
                SessionSaveHook,
                BootstrapHook,
                SkillEnvHook,
                SkillEnvCleanupHook,
                ContextVarsSetupHook,
                AgentContextVarsSetupHook,
                MediaProcessHook,
                ErrorNormalizeHook,
                CancelCleanupHook,
                CheckpointQueryGateHook,
                CheckpointAutoSnapshotHook,
                MailF1CleanupHook,
            ]
        except Exception:
            logger.warning(
                "Bootstrap: builtin_hook_clses unavailable",
                exc_info=True,
            )

        # --- Optional components (silent skip) ---------------------------

        try:
            from ...hooks.observability.langfuse_hook import (
                LangfuseTraceCleanupHook,
                LangfuseTraceHook,
            )

            kwargs.setdefault("builtin_hook_clses", []).extend(
                [LangfuseTraceHook, LangfuseTraceCleanupHook],
            )
        except Exception:
            logger.debug("Langfuse hooks not available", exc_info=True)

        try:
            from ...runtime.prompt_contributors import _ALL_CONTRIBUTORS

            kwargs["builtin_contributor_clses"] = _ALL_CONTRIBUTORS
        except Exception:
            logger.debug("Prompt contributors not available", exc_info=True)

        try:
            from ...modes.advisor import AdvisorMode
            from ...modes.coding import CodingMode
            from ...modes.default import DefaultMode
            from ...modes.goal import GoalMode
            from ...modes.mission import MissionMode

            kwargs["builtin_mode_clses"] = [
                DefaultMode,
                CodingMode,
                MissionMode,
                GoalMode,
                AdvisorMode,
            ]
        except Exception:
            logger.debug("Modes not available", exc_info=True)

        if extra_command_specs:
            kwargs.setdefault("builtin_command_specs", []).extend(
                extra_command_specs,
            )

        try:
            from ..app_services._builtin_tool_commands import (
                build_tool_command_specs,
            )

            kwargs.setdefault("builtin_command_specs", []).extend(
                build_tool_command_specs(tool_coordinator),
            )
        except Exception:
            logger.debug("HITL tool commands unavailable", exc_info=True)

        return kwargs
