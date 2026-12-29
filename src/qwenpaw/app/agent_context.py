# -*- coding: utf-8 -*-
"""Agent context utilities for multi-agent support.

Provides utilities to get the correct agent instance for each request.
"""
import asyncio
from contextvars import ContextVar
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from typing import Optional, TYPE_CHECKING
from fastapi import Request
from .multi_agent_manager import AgentRestoringError, MultiAgentManager
from ..config.utils import load_config
from ..utils.io_utils import run_sync_io

if TYPE_CHECKING:
    from .workspace import Workspace
    from ..services.project_directory import ResolvedProjectDirs

# Context variable to store current agent ID across async calls
_current_agent_id: ContextVar[Optional[str]] = ContextVar(
    "current_agent_id",
    default=None,
)

# Context variable to store current session id across async calls
_current_session_id: ContextVar[Optional[str]] = ContextVar(
    "current_session_id",
    default=None,
)

# Context variable to store current root session id for cross-session approval
_current_root_session_id: ContextVar[Optional[str]] = ContextVar(
    "current_root_session_id",
    default=None,
)

_current_user_id: ContextVar[Optional[str]] = ContextVar(
    "current_user_id",
    default=None,
)

_current_channel: ContextVar[Optional[str]] = ContextVar(
    "current_channel",
    default=None,
)

_current_approval_route: ContextVar[Optional[dict]] = ContextVar(
    "current_approval_route",
    default=None,
)

# Background task id owning the current turn. Tools use it as
# ``parent_task_id`` when they submit nested tasks, so lineage is derived
# from the running process instead of trusting the model.
_current_task_id: ContextVar[Optional[str]] = ContextVar(
    "current_task_id",
    default=None,
)

# Whether the current turn is running for a subagent rather than directly
# for a user. Inter-agent submissions inherit this marker so tasks they
# create are not mistaken for top-level user submissions.
_current_is_subagent: ContextVar[bool] = ContextVar(
    "current_is_subagent",
    default=False,
)

# Whether the current turn is running inside a background task chain.
# Inter-agent requests inherit this marker for notification policy without
# reusing the ancestor task id as task ownership across sessions.
_current_in_background_task: ContextVar[bool] = ContextVar(
    "current_in_background_task",
    default=False,
)


async def get_agent_for_request(
    request: Request,
    agent_id: Optional[str] = None,
) -> "Workspace":
    """Get agent workspace for current request.

    Priority:
    1. agent_id parameter (explicit override)
    2. request.state.agent_id (from agent-scoped router)
    3. X-Agent-Id header (from frontend)
    4. Active agent from config

    Args:
        request: FastAPI request object
        agent_id: Agent ID override (highest priority)

    Returns:
        Workspace for the specified or active agent

    Raises:
        HTTPException: If agent not found
    """
    from fastapi import HTTPException

    # Determine which agent to use
    target_agent_id = agent_id

    # Check request.state.agent_id (set by agent-scoped router)
    if not target_agent_id and hasattr(request.state, "agent_id"):
        target_agent_id = request.state.agent_id

    # Check X-Agent-Id header
    if not target_agent_id:
        target_agent_id = request.headers.get("X-Agent-Id")

    # Load config once for fallback and validation
    config = await run_sync_io(load_config)
    if not target_agent_id:
        # Fallback to active agent from config
        target_agent_id = config.agents.active_agent or "default"

    # Check if agent exists and is enabled
    if target_agent_id not in config.agents.profiles:
        raise HTTPException(
            status_code=404,
            detail=f"Agent '{target_agent_id}' not found",
        )

    agent_ref = config.agents.profiles[target_agent_id]
    if not getattr(agent_ref, "enabled", True):
        raise HTTPException(
            status_code=403,
            detail=f"Agent '{target_agent_id}' is disabled",
        )

    # Get MultiAgentManager
    if not hasattr(request.app.state, "multi_agent_manager"):
        raise HTTPException(
            status_code=500,
            detail="MultiAgentManager not initialized",
        )

    manager: MultiAgentManager = request.app.state.multi_agent_manager

    try:
        workspace = await manager.get_agent(target_agent_id)
        if not workspace:
            raise HTTPException(
                status_code=404,
                detail=f"Agent '{target_agent_id}' not found",
            )
        return workspace
    except ValueError as e:
        raise HTTPException(
            status_code=404,
            detail=str(e),
        ) from e
    except AgentRestoringError as e:
        raise HTTPException(
            status_code=503,
            detail=f"{e}",
        ) from e
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to get agent: {str(e)}",
        ) from e


def get_agent_project_dir(workspace: "Workspace") -> Path:
    """Return the agent's default project directory.

    The Coding tools switch does not participate in directory resolution.
    """
    from ..config.config import load_agent_config
    from ..services.project_directory import (
        agent_project_dirs_from_config,
        resolve_effective_project_dirs,
    )

    try:
        config = load_agent_config(workspace.agent_id)
        project_dirs = agent_project_dirs_from_config(config)
    except Exception:
        project_dirs = []

    return resolve_effective_project_dirs(
        workspace.workspace_dir,
        agent_project_dirs=project_dirs,
    ).primary_path


async def get_project_dir_for_request(
    request: Request,
    workspace: "Workspace",
) -> Path:
    """Resolve the effective project directory for a Files API request."""
    from ..config.config import load_agent_config
    from ..services.project_directory import (
        agent_project_dirs_from_config,
        resolve_effective_project_dirs,
        session_project_dirs_raw_from_meta,
    )

    chat_meta = None
    pending_override = None
    chat_id = request.headers.get("X-Chat-Id")
    if chat_id:
        chat = await workspace.chat_manager.get_chat(chat_id)
        if chat is None:
            from fastapi import HTTPException

            raise HTTPException(status_code=404, detail="Chat not found")
        chat_meta = chat.meta
    else:
        pending_override = request.headers.get("X-Session-Project-Dir")

    def _resolve() -> Path:
        try:
            config = load_agent_config(workspace.agent_id)
            agent_project_dirs = agent_project_dirs_from_config(config)
        except Exception:
            agent_project_dirs = []
        # Reading the override normalizes (and therefore resolve()-s)
        # every stored path, so it belongs in here with the rest of the
        # filesystem work rather than on the event loop.
        resolved_session = session_project_dirs_raw_from_meta(chat_meta)
        if not chat_id and pending_override:
            pending_path = Path(pending_override).expanduser().resolve()
            if not pending_path.is_dir():
                raise NotADirectoryError(str(pending_path))
            resolved_session = [{"path": str(pending_path), "label": None}]
        # The plural resolver, then the primary: this used to normalize the
        # list once to pull out the primary and once more inside the
        # resolver. Handing the stored value straight over resolves each
        # directory once, and keeps this answer identical to
        # ``get_project_dirs_for_request``'s.
        return resolve_effective_project_dirs(
            workspace.workspace_dir,
            agent_project_dirs=agent_project_dirs,
            session_project_dirs=resolved_session,
        ).primary_path

    try:
        return await asyncio.to_thread(_resolve)
    except NotADirectoryError as exc:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=400,
            detail=f"Project directory is unavailable: {exc}",
        ) from exc


async def get_project_dirs_for_request(
    request: Request,
    workspace: "Workspace",
) -> "ResolvedProjectDirs":
    """Resolve the effective project-directory LIST for a Files API request.

    Plural counterpart of :func:`get_project_dir_for_request`. The Files API
    needs the whole bound list, not just the primary, to decide whether a
    requested root is one the user actually bound — that check is what keeps
    an arbitrary ``root=project:<path>`` from reading outside the grant.

    The singular function is deliberately left as-is: ``routers/git`` resolves
    a single working directory from it and must keep seeing the primary.

    A chat that has not been sent yet has nothing persisted to read, and its
    pending selection travels as the single ``X-Session-Project-Dir`` primary,
    so only that one directory is bound until the first message lands.
    """
    from ..config.config import load_agent_config
    from ..services.project_directory import (
        agent_project_dirs_from_config,
        resolve_effective_project_dirs,
        session_project_dirs_raw_from_meta,
    )

    chat_meta = None
    pending_override = None
    chat_id = request.headers.get("X-Chat-Id")
    if chat_id:
        chat = await workspace.chat_manager.get_chat(chat_id)
        if chat is None:
            from fastapi import HTTPException

            raise HTTPException(status_code=404, detail="Chat not found")
        chat_meta = chat.meta
    else:
        pending_override = request.headers.get("X-Session-Project-Dir")

    def _resolve() -> "ResolvedProjectDirs":
        try:
            config = load_agent_config(workspace.agent_id)
            agent_project_dirs = agent_project_dirs_from_config(config)
        except Exception:
            agent_project_dirs = []
        # Read inside the thread: the metadata reader resolve()-s every
        # stored path, which is exactly the blocking work this to_thread
        # exists to contain.
        resolved_session = session_project_dirs_raw_from_meta(chat_meta)
        if not chat_id and pending_override:
            # Client-supplied, so it is checked here — same contract as the
            # singular resolver, which 400s rather than silently substituting.
            pending_path = Path(pending_override).expanduser().resolve()
            if not pending_path.is_dir():
                raise NotADirectoryError(str(pending_path))
            resolved_session = [{"path": str(pending_path), "label": None}]
        return resolve_effective_project_dirs(
            workspace.workspace_dir,
            agent_project_dirs=agent_project_dirs,
            session_project_dirs=resolved_session,
        )

    try:
        return await asyncio.to_thread(_resolve)
    except NotADirectoryError as exc:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=400,
            detail=f"Project directory is unavailable: {exc}",
        ) from exc


def get_active_agent_id() -> str:
    """Get current active agent ID from config.

    Returns:
        Active agent ID, defaults to "default"
    """
    try:
        config = load_config()
        return config.agents.active_agent or "default"
    except Exception:
        return "default"


def set_current_agent_id(agent_id: str) -> None:
    """Set current agent ID in context.

    Args:
        agent_id: Agent ID to set
    """
    _current_agent_id.set(agent_id)


def get_current_agent_id() -> str:
    """Get current agent ID from context or config fallback.

    Returns:
        Current agent ID, defaults to active agent or "default"
    """
    agent_id = _current_agent_id.get()
    if agent_id:
        return agent_id
    return get_active_agent_id()


def peek_current_agent_id() -> str:
    """ContextVar only; empty when unset. No config fallback."""
    return _current_agent_id.get() or ""


def set_current_session_id(session_id: str) -> None:
    _current_session_id.set(session_id)


@contextmanager
def scoped_session_id(session_id: str) -> Iterator[None]:
    """Temporarily expose one session through the request context."""
    token = _current_session_id.set(session_id)
    try:
        yield
    finally:
        _current_session_id.reset(token)


def get_current_session_id() -> Optional[str]:
    return _current_session_id.get()


def set_current_root_session_id(root_session_id: Optional[str]) -> None:
    """Set current root session ID in context.

    Args:
        root_session_id: Root session ID to set
    """
    _current_root_session_id.set(root_session_id)


def get_current_root_session_id() -> Optional[str]:
    """Get current root session ID from context.

    Returns:
        Root session ID or None
    """
    return _current_root_session_id.get()


def set_current_user_id(user_id: Optional[str]) -> None:
    """Set current user ID in context."""
    _current_user_id.set(user_id)


def get_current_user_id() -> Optional[str]:
    """Get current user ID from context."""
    return _current_user_id.get()


def set_current_channel(channel: Optional[str]) -> None:
    """Set current channel in context."""
    _current_channel.set(channel)


def get_current_channel() -> Optional[str]:
    """Get current channel from context."""
    return _current_channel.get()


def set_current_approval_route(route: Optional[dict]) -> None:
    """Set routing metadata used only for spawned-child approvals."""
    _current_approval_route.set(route)


def get_current_approval_route() -> Optional[dict]:
    """Return routing metadata used only for spawned-child approvals."""
    return _current_approval_route.get()


def set_current_task_id(task_id: Optional[str]) -> None:
    """Set the background task id that owns the current turn."""
    _current_task_id.set(task_id or None)


def get_current_task_id() -> Optional[str]:
    """Return the background task id owning the current turn, if any."""
    return _current_task_id.get()


def set_current_is_subagent(value: bool) -> None:
    """Set whether the current turn is running for a subagent."""
    _current_is_subagent.set(bool(value))


def is_current_subagent() -> bool:
    """Return whether the current turn is running for a subagent."""
    return _current_is_subagent.get()


def set_current_in_background_task(value: bool) -> None:
    """Set whether the current turn is running in a background task chain."""
    _current_in_background_task.set(bool(value))


def is_current_in_background_task() -> bool:
    """Return whether the current turn is running in a background chain."""
    return _current_in_background_task.get()
