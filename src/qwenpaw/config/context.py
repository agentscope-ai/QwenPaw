# -*- coding: utf-8 -*-
"""Context variable for agent workspace directory.

This module provides a context variable to pass the agent's workspace
directory to tool functions, allowing them to resolve relative paths
correctly in a multi-agent environment.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentscope.state import AgentState
    from agentscope.tool import Toolkit

    from ..services.project_directory import ResolvedProjectDir

# Keep the configured identity separate from a possibly renamed directory.
current_workspace_id: ContextVar[str | None] = ContextVar(
    "current_workspace_id",
    default=None,
)
current_workspace_dir: ContextVar[Path | None] = ContextVar(
    "current_workspace_dir",
    default=None,
)

current_project_dir: ContextVar[Path | None] = ContextVar(
    "current_project_dir",
    default=None,
)


def get_current_workspace_dir() -> Path | None:
    """Get the current agent's workspace directory from context.

    Returns:
        Path to the current agent's workspace directory, or None if not set.
    """
    return current_workspace_dir.get()


def set_current_workspace_dir(workspace_dir: Path | None) -> None:
    """Set the current agent's workspace directory in context.

    Args:
        workspace_dir: Path to the agent's workspace directory.
    """
    current_workspace_dir.set(workspace_dir)


def get_current_project_dir() -> Path | None:
    """Get the effective project directory for the current turn."""
    return current_project_dir.get()


def set_current_project_dir(project_dir: Path | None) -> None:
    """Set the immutable effective project directory for the current turn."""
    current_project_dir.set(project_dir)


# Provenance of the effective project dir, for audit + UI ("session",
# "agent", "fork", "active_mode", "request", "inherited",
# "workspace_fallback").
current_project_dir_source: ContextVar[str | None] = ContextVar(
    "current_project_dir_source",
    default=None,
)


def get_current_project_dir_source() -> str | None:
    """Return where the effective project directory came from."""
    return current_project_dir_source.get()


def set_current_project_dir_source(source: str | None) -> None:
    """Record where the effective project directory came from."""
    current_project_dir_source.set(source)


# The full effective project-directory list for this turn, in order.
# Index 0 mirrors ``current_project_dir``. Empty when nothing is
# configured (tools then fall back to the workspace via
# ``get_tool_base_dir``).
current_project_dirs: ContextVar[
    tuple["ResolvedProjectDir", ...] | None
] = ContextVar(
    "current_project_dirs",
    default=None,
)


def get_current_project_dirs() -> tuple["ResolvedProjectDir", ...] | None:
    """Return the effective project-directory list for the current turn.

    ``None`` means the hook never ran (no workspace context); an empty
    tuple means "configured nowhere" — both fall back to the workspace
    for tool resolution.
    """
    return current_project_dirs.get()


def set_current_project_dirs(
    dirs: tuple["ResolvedProjectDir", ...] | None,
) -> None:
    """Pin the effective project-directory list for the current turn."""
    current_project_dirs.set(dirs)


def get_all_project_dir_paths() -> list[Path]:
    """Return every effective project-directory path, primary first.

    Convenience for consumers that need the whole granted set
    (governance, containment checks). Empty when nothing is configured.
    """
    dirs = current_project_dirs.get()
    if not dirs:
        return []
    return [entry.path for entry in dirs]


def get_tool_base_dir() -> Path:
    """Return the base directory user-facing file/shell tools resolve from.

    Priority: effective project dir → workspace dir → global WORKING_DIR.

    Internal subsystems (memory, skills, sessions, cache, credentials)
    must NOT use this; they read ``get_current_workspace_dir()`` so that
    agent state never lands inside a user's project.
    """
    project_dir = current_project_dir.get()
    if project_dir is not None:
        return project_dir
    workspace_dir = current_workspace_dir.get()
    if workspace_dir is not None:
        return workspace_dir
    from ..constant import WORKING_DIR

    return WORKING_DIR


# Preserve raw native results until Python selects model-visible output.
current_script_tool_call: ContextVar[bool] = ContextVar(
    "current_script_tool_call",
    default=False,
)

# Context variable to store the recent_max_bytes limit
current_recent_max_bytes: ContextVar[int | None] = ContextVar(
    "current_recent_max_bytes",
    default=None,
)


def get_current_recent_max_bytes() -> int | None:
    """Get the current agent's recent_max_bytes limit from context.

    Returns:
        Byte limit for recent tool output truncation, or None if not set.
    """
    return current_recent_max_bytes.get()


def set_current_recent_max_bytes(max_bytes: int | None) -> None:
    """Set the current agent's recent_max_bytes limit in context.

    Args:
        max_bytes: Byte limit for recent tool output truncation.
    """
    current_recent_max_bytes.set(max_bytes)


# Context variable to store the configured shell command timeout
current_shell_command_timeout: ContextVar[float | None] = ContextVar(
    "current_shell_command_timeout",
    default=None,
)


def get_current_shell_command_timeout() -> float | None:
    """Get the configured default timeout for execute_shell_command.

    Returns:
        Timeout in seconds, or None if not configured.
    """
    return current_shell_command_timeout.get()


def set_current_shell_command_timeout(timeout: float | None) -> None:
    """Set the configured default timeout for execute_shell_command.

    Args:
        timeout: Timeout in seconds.
    """
    current_shell_command_timeout.set(timeout)


current_shell_command_executable: ContextVar[str | None] = ContextVar(
    "current_shell_command_executable",
    default=None,
)


def get_current_shell_command_executable() -> str | None:
    """Get the configured shell executable for execute_shell_command.

    Returns:
        Path to the shell executable, or None if not configured.
    """
    return current_shell_command_executable.get()


def set_current_shell_command_executable(executable: str | None) -> None:
    """Set the configured shell executable for execute_shell_command.

    Args:
        executable: Path to the shell executable (e.g. "/bin/bash").
    """
    current_shell_command_executable.set(executable)


# Context variable to store the current session ID for tool functions
current_session_id: ContextVar[str | None] = ContextVar(
    "current_session_id",
    default=None,
)


def get_current_session_id() -> str | None:
    """Get the current session ID from context.

    Returns:
        Current session ID, or None if not set.
    """
    return current_session_id.get()


def set_current_session_id(session_id: str | None) -> None:
    """Set the current session ID in context.

    Args:
        session_id: Session ID to store in context.
    """
    current_session_id.set(session_id)


# Context variable to store the current agent's Toolkit instance
current_toolkit: ContextVar[Toolkit | None] = ContextVar(
    "current_toolkit",
    default=None,
)


def get_current_toolkit() -> Toolkit | None:
    """Get the current agent's Toolkit instance from context.

    Returns:
        The current Toolkit instance, or None if not set.
    """
    return current_toolkit.get()


def set_current_toolkit(toolkit: Toolkit | None) -> None:
    """Set the current agent's Toolkit instance in context.

    Args:
        toolkit: Toolkit instance to store in context.
    """
    current_toolkit.set(toolkit)


# Context variable to store the current agent's AgentState instance.
# Set per-request by ContextVarsSetupHook so that sub-tool calls
# (e.g. run_tool_batch) can invoke toolkit.call_tool() with the
# correct state for permission checking and state injection.
current_agent_state: ContextVar[AgentState | None] = ContextVar(
    "current_agent_state",
    default=None,
)


def get_current_agent_state() -> AgentState | None:
    """Get the current agent's AgentState from context.

    Returns:
        The current AgentState instance, or None if not set.
    """
    return current_agent_state.get()


def set_current_agent_state(state: AgentState | None) -> None:
    """Set the current agent's AgentState in context.

    Args:
        state: AgentState instance to store in context.
    """
    current_agent_state.set(state)


@dataclass
class _MailWake:
    session_id: str | None
    # None until activated. An empty string means active without a reason.
    reasoning: str | None = None


# Create the object in the parent before spawning any tool tasks. A child
# inherits a copy of the context but shares the same mutable wake object.
# Separate wakes can use the same session_id (usually "main").
_mail_wake: ContextVar[_MailWake | None] = ContextVar(
    "mail_wake",
    default=None,
)
_F1_REASONING_MAX_CHARS = 200


@contextmanager
def mail_wake_scope(session_id: str) -> Iterator[None]:
    """Allow F1 only while the mail monitor processes this message."""
    wake = _MailWake(session_id)
    token = _mail_wake.set(wake)
    try:
        yield
    finally:
        # Revoke access for any child tasks that outlive the wake, too.
        wake.session_id = None
        wake.reasoning = None
        _mail_wake.reset(token)


def _wake_for_session(session_id: str | None) -> _MailWake | None:
    wake = _mail_wake.get()
    if session_id and wake is not None and wake.session_id == session_id:
        return wake
    return None


def is_mail_wake(session_id: str | None) -> bool:
    """Whether this session is processing an incoming mail notification."""
    return _wake_for_session(session_id) is not None


def activate_f1_for_session(session_id: str) -> bool:
    """Activate per-tool approval only inside an incoming mail wake."""
    wake = _wake_for_session(session_id)
    if wake is None:
        return False
    if wake.reasoning is None:
        wake.reasoning = ""
    return True


def is_f1_active_for_session(session_id: str | None) -> bool:
    """Return whether the current mail wake is in F1 mode."""
    wake = _wake_for_session(session_id)
    return wake is not None and wake.reasoning is not None


def deactivate_f1_for_session(session_id: str | None) -> None:
    """Clear the F1 flag and last approval reason for this request."""
    wake = _wake_for_session(session_id)
    if wake is not None:
        wake.reasoning = None


def set_f1_reasoning(session_id: str | None, text: str) -> None:
    """Record the latest step reason only for an active F1 request."""
    wake = _wake_for_session(session_id)
    if wake is not None and wake.reasoning is not None:
        wake.reasoning = text.strip()[:_F1_REASONING_MAX_CHARS]


def get_f1_reasoning(session_id: str | None) -> str:
    """Return the current step reason, or an empty string if inactive."""
    wake = _wake_for_session(session_id)
    return (wake.reasoning or "") if wake is not None else ""
