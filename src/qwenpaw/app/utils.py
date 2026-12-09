# -*- coding: utf-8 -*-
"""Utility functions for app routers."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from collections.abc import Collection
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import HTTPException

from ..utils.logging import sanitize_log_value
from ..utils.io_utils import run_async_to_completion

if TYPE_CHECKING:
    from fastapi import Request
    from .multi_agent_manager import MultiAgentManager

logger = logging.getLogger(__name__)


def safe_join(root: Path, user_path: str) -> Path:
    """Resolve *user_path* under *root* and reject path-traversal attempts.

    Uses :py:meth:`Path.is_relative_to` instead of string-prefix
    matching, which is vulnerable to sibling-directory bypasses
    (``/foo/bar2/...`` would prefix-match ``/foo/bar``).

    Args:
        root: Trusted base directory (assumed already resolved).
        user_path: Untrusted relative path provided by the caller.

    Returns:
        The resolved absolute target path.

    Raises:
        HTTPException(400): When the resolved target falls outside
            *root*.
    """
    root_resolved = root.resolve()
    target = (root_resolved / user_path).resolve()
    try:
        target.relative_to(root_resolved)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="Path traversal not allowed",
        ) from exc
    return target


def safe_project_dest(base: Path, name: str) -> Path:
    """Build a project destination directory under *base* from *name*.

    Validates that *name* is a single path component (no separators,
    not ``.``/``..``, no NUL) and that the resolved destination stays
    inside *base*. Permissive on character set so user folders with
    spaces or non-ASCII names still work.

    Args:
        base: Parent directory where projects live (e.g.
            ``coding_projects/``).
        name: Untrusted folder name.

    Returns:
        Resolved destination path inside *base*.

    Raises:
        HTTPException(400): When *name* is empty, contains a path
            separator, equals ``.``/``..``, or escapes *base*.
    """
    cleaned = (name or "").strip()
    if (
        not cleaned
        or cleaned in (".", "..")
        or "/" in cleaned
        or "\\" in cleaned
        or "\x00" in cleaned
    ):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid project name: {name!r}",
        )
    base_resolved = base.resolve()
    dest = (base_resolved / cleaned).resolve()
    try:
        dest.relative_to(base_resolved)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="Project name escapes coding_projects/",
        ) from exc
    return dest


def schedule_agent_reload(
    request: "Request",
    agent_id: str,
    *,
    on_complete: Callable[[bool], Awaitable[None]] | None = None,
    target_channels: Collection[str] | None = None,
    prefer_channel_apply: bool = False,
) -> bool:
    """Schedule an agent reload or scoped channel apply in background.

    This is a common pattern used across multiple endpoints to reload
    agent configuration after making changes. The reload happens
    asynchronously without blocking the API response.

    IMPORTANT: This function extracts manager and agent_id from the
    request context before creating the background task, to avoid
    accessing request/workspace objects after their lifecycle ends.

    Args:
        request: FastAPI request object (must have multi_agent_manager)
        agent_id: Agent ID to reload
        on_complete: Optional async callback receiving whether reload
            committed successfully.
        target_channels: Optional channel keys updated by the caller.
        prefer_channel_apply: When True and the manager exposes
            ``apply_agent_config_change``, dispatch through unified diffing
            so pure channel edits avoid full workspace reloads.

    Returns:
        ``True`` when the task was scheduled, otherwise ``False``.

    Example:
        >>> from qwenpaw.app.utils import schedule_agent_reload
        >>> save_agent_config(workspace.agent_id, agent_config)
        >>> schedule_agent_reload(request, workspace.agent_id)
    """
    # Extract manager before creating background task (defensive)
    manager: "MultiAgentManager" = getattr(
        request.app.state,
        "multi_agent_manager",
        None,
    )

    if manager is None:
        logger.warning(
            "Cannot schedule agent reload for "
            f"'{sanitize_log_value(agent_id)}': "
            "MultiAgentManager not initialized in app state",
        )
        return False

    if prefer_channel_apply and callable(
        getattr(manager, "apply_agent_config_change", None),
    ):
        targets = (
            tuple(dict.fromkeys(target_channels))
            if target_channels is not None
            else None
        )

        async def apply_in_background() -> None:
            succeeded = False
            try:
                outcome = await manager.apply_agent_config_change(
                    agent_id,
                    reason="api",
                    target_channels=targets,
                )
                succeeded = outcome != "failed"
            except Exception as exc:
                logger.warning(
                    "Background config apply failed for agent "
                    f"'{sanitize_log_value(agent_id)}': {exc}",
                    exc_info=True,
                )
            finally:
                if on_complete is not None:
                    try:
                        await run_async_to_completion(on_complete(succeeded))
                    except Exception:
                        logger.exception(
                            "Agent config apply completion failed for '%s'",
                            sanitize_log_value(agent_id),
                        )

        asyncio.create_task(apply_in_background())
        return True

    async def reload_in_background():
        reloaded = False
        try:
            reloaded = await manager.reload_agent(agent_id)
        except Exception as e:
            logger.warning(
                "Background reload failed for agent "
                f"'{sanitize_log_value(agent_id)}': {e}",
                exc_info=True,
            )
        finally:
            if on_complete is not None:
                try:
                    await run_async_to_completion(on_complete(reloaded))
                except Exception:
                    logger.exception(
                        "Agent reload completion failed for '%s'",
                        sanitize_log_value(agent_id),
                    )

    # The caller just persisted a config change: bump the generation so
    # any reload already mid-build aborts its (now stale) swap and this
    # reload delivers the fresh state.
    manager.note_agent_config_changed(agent_id)
    asyncio.create_task(reload_in_background())
    return True


def schedule_agent_config_apply(
    request: "Request",
    agent_id: str,
    *,
    target_channels: Collection[str] | None = None,
    on_complete: Callable[[bool], Awaitable[None]] | None = None,
) -> bool:
    """Convenience alias scheduling unified single-channel or full reload."""
    return schedule_agent_reload(
        request,
        agent_id,
        on_complete=on_complete,
        target_channels=target_channels,
        prefer_channel_apply=True,
    )


def check_upload_size(data: bytes) -> None:
    """Raise HTTP 400 if *data* exceeds the configured upload size limit.

    Reads ``UPLOAD_MAX_SIZE_MB`` from ``constant.py``; when ``None``
    (the default), no check is performed.
    """
    from ..constant import UPLOAD_MAX_SIZE_MB

    if UPLOAD_MAX_SIZE_MB is None:
        return
    max_bytes = UPLOAD_MAX_SIZE_MB * 1024 * 1024
    if len(data) > max_bytes:
        raise HTTPException(
            status_code=400,
            detail=(
                f"File too large ({len(data) // (1024 * 1024)} MB). "
                f"Maximum is {UPLOAD_MAX_SIZE_MB} MB."
            ),
        )
