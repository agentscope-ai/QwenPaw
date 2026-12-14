# -*- coding: utf-8 -*-
"""Storage provider contribution; connections remain workspace-owned."""

from __future__ import annotations

from dataclasses import dataclass, field
from contextlib import contextmanager
from collections.abc import Iterator
from inspect import iscoroutinefunction
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from .extensions import ExtensionPoint

if TYPE_CHECKING:
    from .._session_request import session_storage_identity
    from ..schemas import Message as TranscriptMessage
    from ..app.chats.models import ChatSpec
    from ..app.chats.storage_contracts import (
        DeletionTarget,
        PendingDeletion,
        PendingFork,
        SessionStorage,
        SessionStorageError,
        TranscriptReader,
        TranscriptWriter,
    )
    from ..app.chats.transcript_models import (
        RuntimeSnapshot,
        TranscriptCursor,
        TranscriptPage,
        TranscriptUserMessage,
        TranscriptUserMessagePage,
        TurnStatus,
    )

SESSION_STORAGE_API_VERSION = 1

__all__ = [
    "open_sqlite_snapshot",
    "session_storage_identity",
    "DeletionTarget",
    "PendingDeletion",
    "PendingFork",
    "SESSION_STORAGE",
    "SESSION_STORAGE_API_VERSION",
    "SessionStorageContext",
    "SessionStorageSpec",
    "SessionStorage",
    "SessionStorageError",
    "TranscriptReader",
    "TranscriptWriter",
    "RuntimeSnapshot",
    "TranscriptCursor",
    "TranscriptPage",
    "TranscriptUserMessage",
    "TranscriptUserMessagePage",
    "TranscriptMessage",
    "ChatSpec",
    "TurnStatus",
]


def __getattr__(name: str):
    """Expose contract types without importing chat services during discovery."""
    if name == "session_storage_identity":
        from .._session_request import session_storage_identity

        return session_storage_identity
    if name == "TranscriptMessage":
        from ..schemas import Message

        return Message
    if name == "ChatSpec":
        from ..app.chats.models import ChatSpec

        return ChatSpec
    if name in {
        "DeletionTarget",
        "PendingDeletion",
        "PendingFork",
        "SessionStorage",
        "SessionStorageError",
        "TranscriptReader",
        "TranscriptWriter",
    }:
        from ..app.chats import storage_contracts

        return getattr(storage_contracts, name)
    if name in {
        "RuntimeSnapshot",
        "TranscriptCursor",
        "TranscriptPage",
        "TranscriptUserMessage",
        "TranscriptUserMessagePage",
        "TurnStatus",
    }:
        from ..app.chats import transcript_models

        return getattr(transcript_models, name)
    raise AttributeError(name)


@contextmanager
def open_sqlite_snapshot(directory: Path) -> Iterator[SessionStorage]:
    """Encode/decode portable snapshots using the host's SQLite schema.

    Use only an isolated staging directory, never a live workspace or provider
    database. Populate it through the public storage operations and close this
    context before publishing files. Existing snapshots can be inspected through
    the same read contract. Opening never recovers another writer's turns.
    This adapter owns schema details and connections, not provider transactions
    or the mapping from a provider's durable records to snapshot operations.
    """
    from ..app.chats.transcript_catalog import TranscriptCatalog

    catalog = TranscriptCatalog(
        directory,
        recover_on_open=False,
        recover_orphaned_turns=False,
    )
    try:
        yield catalog
    finally:
        catalog.close()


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
    api_version: int = SESSION_STORAGE_API_VERSION

    def __post_init__(self):
        if not callable(self.create) or iscoroutinefunction(self.create):
            raise ValueError("SessionStorageSpec.create must be synchronous")


SESSION_STORAGE = ExtensionPoint("qwenpaw.session_storage", SessionStorageSpec)
