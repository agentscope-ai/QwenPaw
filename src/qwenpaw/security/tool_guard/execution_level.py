# -*- coding: utf-8 -*-
"""Tool execution security levels for QwenPaw agent.

Defines different approval strategies for tool execution:
- STRICT: All tools require approval
- SMART: Low-risk tools auto-allowed, medium+ require approval
- AUTO: Only guarded_tools require approval (backward compatible)
- OFF: Tool guard completely disabled
"""
from __future__ import annotations

from enum import Enum
from pathlib import Path


class ToolExecutionLevel(str, Enum):
    """Tool execution security level.

    Controls when tools require user approval before execution.
    """

    STRICT = "strict"
    """All tools require approval (highest security).

    Use case: Production environments, high-security deployments.
    Behavior: Even INFO-level findings trigger approval flow.
    """

    SMART = "smart"
    """Low-risk tools auto-allowed, medium+ require approval (recommended).

    Use case: Balanced security and productivity (default recommended).
    Behavior:
        - INFO/LOW severity: auto-allow
        - MEDIUM/HIGH/CRITICAL severity: require approval
    """

    JEV = "jev"
    """SMART baseline plus a decision-model pre-execution approval check."""

    AUTO = "auto"
    """Only explicitly guarded tools require approval (backward compatible).

    Use case: Current behavior, legacy compatibility.
    Behavior: Only tools in guarded_tools list are checked.
    """

    OFF = "off"
    """Tool guard completely disabled (no protection).

    Use case: Development/testing, fully trusted environments.
    Behavior: All tools execute immediately without any checks.
    """

    @classmethod
    def from_config(cls, value: str | None) -> "ToolExecutionLevel":
        """Parse execution level from config string.

        Args:
            value: Config value (case-insensitive)

        Returns:
            ToolExecutionLevel enum value, defaults to AUTO if invalid
        """
        if not value:
            return cls.AUTO

        if value.strip().upper() == "EDITS":
            # Drivers and non-file tools never receive the edit exception.
            return cls.STRICT
        try:
            return cls(value.lower().strip())
        except ValueError:
            return cls.AUTO

    @classmethod
    def for_edit(cls, tool, params) -> "ToolExecutionLevel":
        """Relax only ordinary built-in edits in the primary project.

        AUTO still applies guard rules, including protected paths and DENY.
        A tool name alone is never sufficient to opt into this exception.
        """
        from ...agents.tools.file_io import (
            _effective_project_roots,
            _resolve_file_path,
            edit_file,
            write_file,
        )

        if tool is not edit_file and tool is not write_file:
            return cls.STRICT
        path = params.get("file_path")
        if not isinstance(path, str) or not path:
            return cls.STRICT
        try:
            root = _effective_project_roots()[0].resolve(strict=True)
            target = Path(_resolve_file_path(path)).resolve()
            if not target.is_relative_to(root):
                return cls.STRICT
            if target.exists() and (
                not target.is_file() or target.stat().st_nlink > 1
            ):
                return cls.STRICT
        except (ValueError, RuntimeError, OSError):
            return cls.STRICT
        return cls.AUTO

    def requires_approval_for_all_tools(self) -> bool:
        """Check if this level requires approval for all tools."""
        return self == ToolExecutionLevel.STRICT

    def is_disabled(self) -> bool:
        """Check if tool guard is completely disabled."""
        return self == ToolExecutionLevel.OFF

    def is_smart_mode(self) -> bool:
        """Check if using smart risk-based approval."""
        return self in (ToolExecutionLevel.SMART, ToolExecutionLevel.JEV)
