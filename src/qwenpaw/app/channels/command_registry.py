# -*- coding: utf-8 -*-
"""Route channel commands to the session host or the runtime dispatcher.

This module provides a centralized command registration system that maps
commands to priority levels. It supports flexible priority assignment
with 0/10/20/30 intervals for extensibility.

Example:
    >>> registry = CommandRegistry()
    >>> registry.register_command("/stop", priority="critical")
    >>> level = registry.get_priority_level("/stop")
    >>> assert level == 0
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import Dict, Callable

from ...runtime.slash_command_registry import (
    SESSION_COMMAND_INTENTS,
    split_slash_command,
)

logger = logging.getLogger(__name__)


def session_command(query: str) -> tuple[str, str] | None:
    command = split_slash_command(query)
    if command and command[0] in SESSION_COMMAND_INTENTS:
        return command
    return None


def queue_control(command):
    """Distinguish operations on waiting work from content sent to the model."""
    if not command:
        return None
    name, body = command
    arg = body.strip()
    if name == "queue" and not arg:
        return "list", None
    if name == "stop" and arg == "all":
        return "stop_all", None
    if name == "cancel" and arg == "all":
        return "cancel", None
    if name == "cancel" or (name == "sendnow" and arg.startswith("#")):
        value = arg.removeprefix("#")
        if (
            arg.startswith("#")
            and value.isascii()
            and value.isdigit()
            and len(value) <= 18
        ):
            return ("cancel" if name == "cancel" else "promote"), int(value)
        return "invalid", None
    return None


def queue_preview(work, private):
    """Only show authored text in private; never expand media into previews."""
    parts = [
        part for msg in work.envelope.payload.messages for part in msg.content
    ]
    media = Counter(part.type for part in parts if part.type != "text")
    preview = ""
    if private:
        text = next(
            (part.text for part in parts if part.type == "text" and part.text),
            "",
        )
        preview = " ".join(text[:64].split()) + ("…" if len(text) > 64 else "")
    attachments = ", ".join(f"{n} {kind}" for kind, n in media.items())
    return f"#{work.receipt.queue_number} " + " · ".join(
        filter(None, (preview, attachments)),
    )


def queue_feedback(action, receipt, items, private):
    if action == "list":
        if not items:
            return "No messages waiting."
        lines = [f"Waiting: {len(items)}"]
        lines.extend(queue_preview(item, private) for item in items)
        lines.append(
            "/sendnow #N · /cancel #N · /cancel all · /stop · /stop all",
        )
        return "\n".join(lines)
    if action == "promote":
        return f"Sending #{items[0].receipt.queue_number} now."
    result = f"Cancelled {len(items)} waiting."
    if receipt.disposition == "stopped":
        return "Stopping current task. " + result
    if receipt.reason:
        return result + " " + session_command_error(None, receipt.reason)
    return result


def session_command_request(request, command):
    """Strip the prefix from its text block, preserving authored content and IDs."""
    name, body = command
    stop_session = None
    if name == "stop" and body:
        key, _, value = body.strip().partition("=")
        if (
            key != "session"
            or len(value.split()) != 1
            or value != value.strip()
        ):
            return request, None, "unexpected_stop_arguments"
        stop_session, body = value, ""
    first, *rest = request.input
    parts = list(first.content)
    for index, part in enumerate(parts):
        if getattr(part, "type", None) == "text" and part.text.strip():
            if body:
                parts[index] = part.model_copy(update={"text": body})
            else:
                del parts[index]
            break
    messages = [first.model_copy(update={"content": parts}), *rest]
    has_body = any(
        getattr(part, "type", None) != "text" or part.text.strip()
        for message in messages
        for part in message.content
    )
    if name == "stop" and has_body:
        return request, None, "unexpected_stop_arguments"
    if name != "stop" and not has_body:
        return request, None, "missing_command_body"
    request = request.model_copy(update={"input": messages})
    request._channel_command_parsed = True
    return request, stop_session, None


def session_command_error(command, reason):
    if reason == "steer_not_applied":
        return "The task could not use this addition. You can send it as a new message."
    if reason == "previous_stop_failed":
        return (
            "The previous task could not stop. This message was not started."
        )
    if command and reason == "missing_command_body":
        return f"Usage: /{command[0]} <message>"
    return {
        "unexpected_stop_arguments": "Usage: /stop [all | session=<session_id>]",
        "invalid_queue_command": "Use /queue, /cancel #N, /cancel all or /sendnow #N.",
        "unknown_input": "That message is no longer waiting. Use /queue.",
        "queue_unavailable": "Message not queued. Please try again later.",
        "no_active_run": "There is no active task for this command.",
        "stale_run": "The targeted task has already ended.",
        "run_not_accepting_steering": "This task cannot accept the requested input.",
        "unauthorized_source": "You cannot control this task from this conversation.",
        "run_control_denied": "You cannot control this task from this conversation.",
        "stop_failed": "The task did not finish stopping.",
        "busy": "The current task is stopping.",
        "run_already_stopping": "The current task is already stopping.",
        "capacity": "The agent is at capacity. Please try again later.",
        "upload_full": "Attachment not accepted. Send a caption for earlier files first.",
        "input_too_large": "Message too large. Send a smaller message or a file link.",
        "inbox_full": "Queue full. Message not accepted. Use /queue or /cancel #N.",
    }.get(reason, reason)


class CommandRegistry:
    """Command registry with priority levels.

    Features:
    - Priority levels: 0, 10, 20, 30 (interval=10 for extensibility)
    - Dual registration: by name ("critical") or by number (5)
    - Fast lookup: O(1) command → priority_level
    - Extensible: insert new levels between existing ones

    Priority levels:
        - 0 (critical): Urgent control commands (/stop, /kill)
        - 10 (high): High priority queries (/status, /pause)
        - 20 (normal): Regular messages (default)
        - 30 (low): Batch tasks (future)

    Extension examples:
        - Level 5: Insert between critical and high
        - Level 15: Insert between high and normal
    """

    def __init__(
        self,
        *,
        control_resolver: Callable[[str], bool] | None = None,
    ):
        """Initialize command registry with default priorities."""
        # Predefined priority names → level numbers
        self._priority_names: Dict[str, int] = {
            "critical": 0,
            "high": 10,
            "normal": 20,
            "low": 30,
        }

        # Command prefix → priority level (fast lookup)
        self._command_to_level: Dict[str, int] = {}
        self._command_owners: Dict[str, str] = {}

        # Default priority level for unknown commands
        self._default_level = 20  # normal
        self._control_resolver = control_resolver

        # Register default control commands
        self._register_defaults()

        logger.info("CommandRegistry initialized")

    def _register_defaults(self) -> None:
        """Register default control commands."""
        # Critical (0): Control commands requiring immediate response
        self.register_command("/stop", priority_level=0)
        self.register_command("/shell-local", priority_level=0)

        # High (10): Daemon commands (/daemon <sub> and short aliases)
        # Full daemon commands
        self.register_command("/daemon status", priority_level=10)
        self.register_command("/daemon restart", priority_level=10)
        self.register_command("/daemon reload-config", priority_level=10)
        self.register_command("/daemon version", priority_level=10)
        self.register_command("/daemon logs", priority_level=10)
        self.register_command("/daemon approve", priority_level=10)

        # Daemon short aliases
        self.register_command("/status", priority_level=10)
        self.register_command("/restart", priority_level=10)
        self.register_command("/reload-config", priority_level=10)
        self.register_command("/reload_config", priority_level=10)
        self.register_command("/version", priority_level=10)
        self.register_command("/logs", priority_level=10)
        self.register_command("/approve", priority_level=10)
        self.register_command("/deny", priority_level=10)

        # Approval commands (control commands, not daemon commands)
        self.register_command("/approval", priority_level=10)

        # Note: Conversation commands (/compact, /new) remain at
        # default level (20) and do not need explicit registration

    def register_command(
        self,
        command_prefix: str,
        priority: str | None = None,
        priority_level: int | None = None,
        *,
        owner: str | None = None,
    ) -> None:
        """Register command to priority level.

        Args:
            command_prefix: Command prefix (e.g. "/stop")
            priority: Priority name ("critical", "high", "normal", "low")
            priority_level: Direct priority number (0-100, flexible)

        Raises:
            ValueError: If neither priority nor priority_level is specified
            ValueError: If unknown priority name is used

        Examples:
            # Method 1: Use predefined name
            registry.register_command("/stop", priority="critical")
            # → level = 0

            # Method 2: Direct number (flexible extension)
            registry.register_command("/emergency", priority_level=5)
            # → level = 5 (between critical and high)
        """
        # Determine priority level
        if priority_level is not None:
            level = priority_level
        elif priority is not None:
            level = self._priority_names.get(priority)
            if level is None:
                raise ValueError(f"Unknown priority name: {priority}")
        else:
            raise ValueError(
                "Must specify either priority or priority_level",
            )

        # Register to lookup table
        prefix_lower = command_prefix.lower()
        if owner and prefix_lower.lstrip("/") in SESSION_COMMAND_INTENTS:
            raise ValueError(f"{prefix_lower} is a built-in session command")
        if owner is not None and prefix_lower in self._command_to_level:
            existing = self._command_owners.get(prefix_lower)
            occupant = existing or "core"
            if occupant != owner:
                from ...runtime.occupancy import occupancy_conflict

                raise ValueError(
                    occupancy_conflict(
                        "control_command",
                        prefix_lower.lstrip("/"),
                        occupant,
                    ),
                )
        self._command_to_level[prefix_lower] = level
        if owner is not None:
            self._command_owners[prefix_lower] = owner

        logger.info(
            f"Registered command: {command_prefix} → level={level}",
        )

    def is_control_command(self, query: str) -> bool:
        """Check if query is a registered control command.

        Args:
            query: User query (e.g. "/stop" or "normal question")

        Returns:
            True if query matches any registered command prefix

        Examples:
            is_control_command("/stop") → True
            is_control_command("/daemon status") → True
            is_control_command("/stopx") → False (no match)
            is_control_command("hello") → False
        """
        if not query or not isinstance(query, str):
            return False

        query_lower = query.strip().lower()

        if not query_lower.startswith("/"):
            return False

        if self._control_resolver and self._control_resolver(query):
            return True

        if queue_control(session_command(query)):
            return True

        sorted_prefixes = sorted(
            self._command_to_level.keys(),
            key=len,
            reverse=True,
        )
        for prefix in sorted_prefixes:
            if query_lower.startswith(prefix):
                next_char_idx = len(prefix)
                if next_char_idx >= len(query_lower):
                    return True
                next_char = query_lower[next_char_idx]
                if next_char in (" ", "\t", "\n"):
                    return True

        return False

    def get_priority_level(self, query: str) -> int:
        """Get priority level for a query.

        Args:
            query: User query (e.g. "/stop" or "normal question")

        Returns:
            Priority level (0-100, lower = higher priority)

        Examples:
            get_priority_level("/stop") → 0 (critical)
            get_priority_level("/status") → 10 (high)
            get_priority_level("/statusx") → 20 (no match, default)
            get_priority_level("hello") → 20 (normal, default)
        """
        if not query or not isinstance(query, str):
            return self._default_level

        query_lower = query.strip().lower()

        if not query_lower.startswith("/"):
            return self._default_level

        if queue_control(session_command(query)):
            return 10

        sorted_prefixes = sorted(
            self._command_to_level.items(),
            key=lambda x: len(x[0]),
            reverse=True,
        )
        for prefix, level in sorted_prefixes:
            if query_lower.startswith(prefix):
                next_char_idx = len(prefix)
                if next_char_idx >= len(query_lower):
                    logger.debug(
                        f"Command {prefix}: priority_level={level}",
                    )
                    return level
                next_char = query_lower[next_char_idx]
                if next_char in (" ", "\t", "\n"):
                    logger.debug(
                        f"Command {prefix}: priority_level={level}",
                    )
                    return level

        if self._control_resolver and self._control_resolver(query):
            return 10
        return self._default_level

    def get_priority_name(self, level: int) -> str:
        """Get priority name from level number.

        Args:
            level: Priority level number

        Returns:
            Priority name or "custom-{level}" if not predefined

        Examples:
            get_priority_name(0) → "critical"
            get_priority_name(5) → "custom-5"
        """
        for name, lvl in self._priority_names.items():
            if lvl == level:
                return name
        return f"custom-{level}"

    def get_all_priority_names(self) -> list[str]:
        """Get all predefined priority names (sorted by level).

        Returns:
            ["critical", "high", "normal", "low"]
        """
        return sorted(
            self._priority_names.keys(),
            key=lambda p: self._priority_names[p],
        )

    def get_registered_commands(self) -> Dict[str, int]:
        """Get all registered commands and their levels.

        Returns:
            {"/stop": 0, "/status": 10, ...}
        """
        return dict(self._command_to_level)

    def unregister_command(
        self,
        command_prefix: str,
        *,
        owner: str | None = None,
    ) -> bool:
        """Remove a command from the priority registry.

        Args:
            command_prefix: Command prefix to remove (e.g. ``"/mystatus"``).
            owner: Plugin id that must still own the row.

        Returns:
            ``True`` if the command was found and removed, ``False``
            otherwise.
        """
        key = command_prefix.lower()
        if key not in self._command_to_level:
            logger.warning(
                f"unregister_command: '{command_prefix}' not registered",
            )
            return False
        if owner is not None and self._command_owners.get(key) != owner:
            return False
        del self._command_to_level[key]
        self._command_owners.pop(key, None)
        logger.info(f"Unregistered command from priority registry: {key}")
        return True

    def is_registered(self, command_prefix: str) -> bool:
        """Check if a command is registered.

        Args:
            command_prefix: Command prefix to check

        Returns:
            True if registered
        """
        return command_prefix.lower() in self._command_to_level
