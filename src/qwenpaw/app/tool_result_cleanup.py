# -*- coding: utf-8 -*-
"""Periodic cleanup for tool-result caches left by long-running agents.

Runs from the web server lifespan: once at startup and then on an interval.
ACP sessions still rely on ``QwenPawAgent.close()`` for their final cleanup.

Retention follows ``ToolResultPruningConfig.offload_retention_days`` and each
artifact's mtime (latest publication or deduplicated archive reuse). As
documented on that setting, this lifetime is independent of Scroll history
retention: after expiry, recoverable history may still contain the bounded
preview but not the full artifact. This task intentionally does not scan
active session contexts or history databases for extra reference protection;
expired active-session references follow the same contract as the existing
agent-close cleanup.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from ..agents.offloader import cleanup_expired_tool_results
from ..config.config import load_agent_config
from ..config.utils import get_config_path, load_config
from ..utils.io_utils import run_sync_io
from ..utils.logging import sanitize_log_value

logger = logging.getLogger(__name__)

DEFAULT_TOOL_RESULT_CLEANUP_INTERVAL_SECONDS = 24 * 60 * 60


def _cleanup_targets(
    workspace_registry: Any = None,
) -> tuple[list[tuple[str, str, int]], int, int]:
    """Return ``(targets, skipped, failed)`` for configured agent profiles.

    Disabled profiles are included because they never close an agent and
    would otherwise retain their cache forever; this mirrors disk-maintenance
    traversals such as ``get_agent_dirs()`` without starting any agent.
    """
    config = load_config(get_config_path())
    targets: list[tuple[str, str, int]] = []
    skipped = failed = 0
    for agent_id, profile in config.agents.profiles.items():
        if _is_agent_restoring(workspace_registry, agent_id):
            skipped += 1
            continue
        workspace_dir = Path(profile.workspace_dir).expanduser()
        if not (workspace_dir / "agent.json").exists():
            skipped += 1
            continue
        try:
            agent_config = load_agent_config(agent_id)
        except Exception:
            failed += 1
            logger.warning(
                "Skipping tool-result cleanup for agent %s: "
                "failed to load agent config",
                sanitize_log_value(agent_id),
                exc_info=True,
            )
            continue

        light_context = agent_config.running.light_context_config
        pruning = light_context.tool_result_pruning_config
        retention_days = pruning.offload_retention_days
        if retention_days <= 0:
            skipped += 1
            continue
        cache_name = str(pruning.tool_results_cache).strip()
        if not cache_name:
            skipped += 1
            continue
        cache_path = Path(cache_name)
        if cache_path.is_absolute() or bool(cache_path.anchor):
            skipped += 1
            logger.warning(
                "Skipping tool-result cleanup for agent %s: "
                "tool_results_cache must be relative to the workspace",
                sanitize_log_value(agent_id),
            )
            continue
        if ".." in cache_path.parts:
            skipped += 1
            logger.warning(
                "Skipping tool-result cleanup for agent %s: "
                "tool_results_cache must not traverse parent directories",
                sanitize_log_value(agent_id),
            )
            continue
        raw_cache = workspace_dir / cache_path
        symlink_path = workspace_dir
        has_symlink = False
        for part in cache_path.parts:
            symlink_path = symlink_path / part
            if symlink_path.is_symlink():
                has_symlink = True
                break
        if has_symlink:
            skipped += 1
            logger.warning(
                "Skipping tool-result cleanup for agent %s: "
                "tool_results_cache must not contain symlinks",
                sanitize_log_value(agent_id),
            )
            continue
        resolved_workspace = workspace_dir.resolve()
        resolved_cache = raw_cache.resolve()
        if (
            resolved_cache == resolved_workspace
            or not resolved_cache.is_relative_to(resolved_workspace)
        ):
            skipped += 1
            logger.warning(
                "Skipping tool-result cleanup for agent %s: "
                "tool_results_cache escapes the workspace",
                sanitize_log_value(agent_id),
            )
            continue
        targets.append((agent_id, str(raw_cache), retention_days))
    return targets, skipped, failed


def _is_agent_restoring(workspace_registry: Any, agent_id: str) -> bool:
    if workspace_registry is None:
        return False
    checker = getattr(workspace_registry, "is_agent_restoring", None)
    if not callable(checker):
        return False
    try:
        return bool(checker(agent_id))
    except Exception:
        logger.warning(
            "Skipping tool-result cleanup for agent %s: "
            "failed to read restore state",
            sanitize_log_value(agent_id),
            exc_info=True,
        )
        return True


async def cleanup_tool_result_caches(
    workspace_registry: Any = None,
) -> int:
    """Remove expired tool-result files for every configured agent workspace.

    Returns the total number of files deleted.
    """
    try:
        targets, skipped, failed = await run_sync_io(
            _cleanup_targets,
            workspace_registry,
        )
    except Exception:
        logger.warning(
            "Tool-result cache cleanup skipped: failed to load config",
            exc_info=True,
        )
        logger.info(
            "Tool-result cache cleanup finished: "
            "deleted=0, agents=0, skipped=0, failed=1",
        )
        return 0

    deleted = 0
    agents = 0
    for agent_id, tool_results_dir, retention_days in targets:
        # Re-check after target discovery to narrow the restore race.
        if _is_agent_restoring(workspace_registry, agent_id):
            skipped += 1
            continue
        try:
            count = await run_sync_io(
                cleanup_expired_tool_results,
                tool_results_dir,
                retention_days=retention_days,
            )
        except Exception:
            failed += 1
            logger.warning(
                "Tool-result cache cleanup failed for agent %s",
                sanitize_log_value(agent_id),
                exc_info=True,
            )
            continue
        deleted += count
        agents += 1

    logger.info(
        "Tool-result cache cleanup finished: "
        "deleted=%d, agents=%d, skipped=%d, failed=%d",
        deleted,
        agents,
        skipped,
        failed,
    )
    return deleted


async def run_tool_result_cleanup_loop(
    interval_seconds: float = DEFAULT_TOOL_RESULT_CLEANUP_INTERVAL_SECONDS,
    workspace_registry: Any = None,
) -> None:
    """Run cleanup once at startup, then once per interval."""
    while True:
        try:
            await cleanup_tool_result_caches(
                workspace_registry=workspace_registry,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning(
                "Tool-result cache cleanup failed",
                exc_info=True,
            )
        await asyncio.sleep(interval_seconds)
