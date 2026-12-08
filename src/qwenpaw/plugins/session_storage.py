# -*- coding: utf-8 -*-
"""Storage provider contribution; connections remain workspace-owned."""

from __future__ import annotations

from dataclasses import dataclass, field
from inspect import iscoroutinefunction
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from .extensions import ExtensionPoint

if TYPE_CHECKING:
    from ..app.chats.storage_contracts import SessionStorage


class SessionStorageInUseError(RuntimeError):
    """A workspace still owns storage supplied by this plugin."""


@dataclass(frozen=True)
class SessionStorageContext:
    """Construction inputs for one workspace's storage instance."""

    workspace_dir: Path
    options: dict[str, Any]
    recover_orphaned_turns: bool = True
    recover_on_open: bool = True


@dataclass(frozen=True)
class SessionStorageSpec:
    """A synchronous, thread-safe session backend factory.

    Construction must clean up on failure. Every returned instance owns its
    connections until close(), independently of plugin startup/shutdown hooks.
    Configuration is selected per agent, not through a process-global DB.
    """

    id: str
    create: Callable[[SessionStorageContext], SessionStorage]
    config_schema: dict[str, Any] = field(
        default_factory=lambda: {
            "type": "object",
            "additionalProperties": False,
        },
    )

    def __post_init__(self):
        if not callable(self.create) or iscoroutinefunction(self.create):
            raise ValueError("SessionStorageSpec.create must be synchronous")


SESSION_STORAGE = ExtensionPoint("qwenpaw.session_storage", SessionStorageSpec)
