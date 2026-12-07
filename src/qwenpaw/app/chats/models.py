# -*- coding: utf-8 -*-
"""Chat models with UUID management."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from pathlib import PureWindowsPath
from typing import Any, Dict, Literal, Optional
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)
from qwenpaw.schemas import Message

from ..._session_request import session_storage_identity

from ..channels.schema import DEFAULT_CHANNEL


def _ensure_aware_utc(value: datetime | None) -> datetime | None:
    """Normalize a legacy naive datetime to UTC-aware.

    Older releases could persist ``updated_at`` / ``created_at`` without a
    timezone offset in ``chats.json``.  Comparing those records with
    offset-aware datetimes raises ``TypeError``.

    This helper is used at read time so every ``ChatSpec`` field is always
    offset-aware, regardless of when it was first written.
    """
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class SessionSource(str, Enum):
    """Identifies how a session was initiated.

    For future using.
    """

    chat = "chat"
    cron = "cron"
    subagent = "subagent"


class ChatGroupKind(str, Enum):
    """Distinguishes built-in and user-created chat groups."""

    default = "default"
    cron = "cron"
    subagents = "subagents"
    custom = "custom"


DEFAULT_CHAT_GROUP_ID = "default"
CRON_CHAT_GROUP_ID = "cron"
SUBAGENT_CHAT_GROUP_ID = "subagents"
CHAT_NAME_MAX_LENGTH = 500

SOURCE_CHAT_GROUP_IDS = {
    SessionSource.chat: DEFAULT_CHAT_GROUP_ID,
    SessionSource.cron: CRON_CHAT_GROUP_ID,
    SessionSource.subagent: SUBAGENT_CHAT_GROUP_ID,
}


class ChatGroup(BaseModel):
    """One persisted group in the Console chat list."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    name: str = Field(min_length=1, max_length=64)
    order: int = Field(default=0, ge=0)
    kind: ChatGroupKind = Field(default=ChatGroupKind.custom)
    source: Optional[SessionSource] = Field(
        default=None,
        description="Session source represented by a built-in group",
    )
    pinned: bool = Field(
        default=False,
        description="Whether the group is pinned above regular groups",
    )


def default_chat_groups() -> list[ChatGroup]:
    """Return source-driven built-in groups for a chat registry."""
    return [
        ChatGroup(
            id=DEFAULT_CHAT_GROUP_ID,
            name="Uncategorized",
            order=0,
            kind=ChatGroupKind.default,
            source=SessionSource.chat,
        ),
        ChatGroup(
            id=CRON_CHAT_GROUP_ID,
            name="Scheduled tasks",
            order=1,
            kind=ChatGroupKind.cron,
            source=SessionSource.cron,
        ),
        ChatGroup(
            id=SUBAGENT_CHAT_GROUP_ID,
            name="Subagents",
            order=2,
            kind=ChatGroupKind.subagents,
            source=SessionSource.subagent,
        ),
    ]


class ChatSpec(BaseModel):
    """Chat specification with UUID identifier.

    Stored in Redis and can be persisted in JSON file.
    """

    id: str = Field(
        default_factory=lambda: str(uuid4()),
        description="Chat UUID identifier",
    )
    storage_id: str = Field(
        default_factory=lambda data: data["id"],
        validate_default=True,
        min_length=1,
        max_length=251,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$",
        description="Immutable storage identifier, defaulting to the chat ID",
    )
    name: str = Field(
        default="New Chat",
        max_length=CHAT_NAME_MAX_LENGTH,
        description="Chat name",
    )
    session_id: str = Field(
        ...,
        description="Session identifier (channel:user_id format)",
    )
    user_id: str = Field(..., description="User identifier")
    channel: str = Field(default=DEFAULT_CHANNEL, description="Channel name")
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Chat creation timestamp",
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Chat last update timestamp",
    )
    last_finished_at: Optional[datetime] = Field(
        default=None,
        description=f"When the most recent task for this chat succeeded",
    )
    meta: Dict[str, Any] = Field(
        default_factory=dict,
        description="Additional metadata",
    )
    status: str = Field(
        default="idle",
        description="Conversation status: idle or running",
    )
    pinned: bool = Field(
        default=False,
        description="Whether the chat is pinned to the top",
    )
    archived_at: Optional[datetime] = Field(
        default=None,
        description="When the chat was archived; None means active",
    )
    source: SessionSource = Field(
        default=SessionSource.chat,
        description="What initiated this session (chat, cron, …)",
    )
    group_id: Optional[str] = Field(
        default=None,
        description="Persisted Console group identifier",
    )
    parent_session_id: Optional[str] = Field(
        default=None,
        description="Immediate parent session for a subagent chat",
    )
    root_session_id: Optional[str] = Field(
        default=None,
        description="Root session for a subagent chat tree",
    )
    parent_chat_id: Optional[str] = Field(
        default=None,
        description="Immediate parent chat for a turn fork",
    )
    fork_name_root_id: Optional[str] = Field(
        default=None,
        description="Chat that starts this fork naming series",
    )
    fork_turn_id: Optional[str] = Field(
        default=None,
        description="Completed parent turn used as the fork boundary",
    )
    fork_turn_seq: Optional[int] = Field(
        default=None,
        ge=1,
        description="Parent turn sequence used as the fork boundary",
    )

    @field_validator("storage_id")
    @classmethod
    def validate_storage_filename(cls, value: str) -> str:
        """Reject reserved Windows filenames on every platform."""
        if PureWindowsPath(value).is_reserved():
            raise ValueError("storage_id is a reserved filename")
        return value

    @field_validator("name", mode="before")
    @classmethod
    def limit_name_length(cls, value: Any) -> Any:
        """Keep persisted chat names within the storage boundary."""
        if isinstance(value, str):
            return value[:CHAT_NAME_MAX_LENGTH]
        return value

    @field_validator("created_at", "updated_at", mode="after")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        """Normalize legacy naive datetimes to UTC-aware at read time."""
        result = _ensure_aware_utc(value)
        assert isinstance(result, datetime)
        return result

    @field_validator("last_finished_at", "archived_at", mode="after")
    @classmethod
    def normalize_optional_timestamp(
        cls,
        value: datetime | None,
    ) -> datetime | None:
        """Normalize legacy naive datetimes to UTC-aware at read time."""
        return _ensure_aware_utc(value)

    @computed_field  # type: ignore[misc]
    @property
    def archived(self) -> bool:
        """Whether this chat is archived (derived from archived_at)."""
        return self.archived_at is not None


class ChatUpdate(BaseModel):
    """Mutable chat fields accepted from external clients.

    Chat identity and system-managed fields stay read-only. The update API is
    currently used for renaming chats, so only externally mutable fields belong
    here.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(
        default=None,
        max_length=CHAT_NAME_MAX_LENGTH,
        description="Chat name",
    )

    @field_validator("name", mode="before")
    @classmethod
    def limit_name_length(cls, value: Any) -> Any:
        """Keep renamed chat names within the storage boundary."""
        if isinstance(value, str):
            return value[:CHAT_NAME_MAX_LENGTH]
        return value

    pinned: bool | None = Field(
        default=None,
        description="Whether the chat is pinned to the top",
    )
    group_id: str | None = Field(
        default=None,
        description="Target Console group identifier",
    )


class ChatGroupCreate(BaseModel):
    """Fields accepted when creating a custom chat group."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)


class ChatGroupUpdate(BaseModel):
    """Mutable chat-group fields."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=64)
    pinned: bool | None = None

    @model_validator(mode="after")
    def require_update(self) -> "ChatGroupUpdate":
        """Reject an empty group update."""
        if self.name is None and self.pinned is None:
            raise ValueError("At least one group field must be provided")
        return self


class ChatGroupOrderUpdate(BaseModel):
    """Complete group order submitted by the Console."""

    model_config = ConfigDict(extra="forbid")

    group_ids: list[str] = Field(min_length=2)


class ChatContextState(BaseModel):
    """Current model-context projection, separate from message history."""

    generation: int = Field(default=0, ge=0)
    usage: Optional[dict[str, Any]] = None


class ChatHistory(BaseModel):
    """Complete chat view with spec and state."""

    messages: list[Message] = Field(default_factory=list)
    status: str = Field(
        default="idle",
        description="Conversation status: idle or running",
    )
    steer_scope: Optional[str] = None
    steer: dict | None = None
    turn_fork_capabilities: dict[str, bool] = Field(default_factory=dict)
    history: Optional["ChatHistoryMetadata"] = None
    context_state: Optional[ChatContextState] = None


class ChatHistoryMetadata(BaseModel):
    """Cursor metadata for a transcript page."""

    has_more: bool = False
    next_before: Optional[str] = None
    snapshot: Optional[str] = None
    migration_pending: bool = False


class ChatMessagePage(ChatHistoryMetadata):
    """One byte-bounded page of durable chat messages."""

    steer_scope: Optional[str] = None
    steer: dict | None = None
    turn_fork_capabilities: dict[str, bool] = Field(default_factory=dict)

    messages: list[Message] = Field(default_factory=list)


class ChatUserMessage(BaseModel):
    """One lightweight user-message navigation entry."""

    message_id: str
    client_message_id: str | None = None
    preview: str
    created_at: str
    anchor: str


class ChatUserMessagePage(ChatHistoryMetadata):
    """One stable page of user-message navigation entries."""

    items: list[ChatUserMessage] = Field(default_factory=list)
    total: int = 0


class BatchFailure(BaseModel):
    """A single failure entry in a batch operation."""

    chat_id: str
    reason: Literal["not_found", "in_progress"]
    message: str


class BatchArchiveResult(BaseModel):
    """Result of a batch archive/unarchive operation."""

    succeeded: list[str] = Field(default_factory=list)
    failed: list[BatchFailure] = Field(default_factory=list)


class ChatsFile(BaseModel):
    """Chat registry file for JSON repository.

    Stores chat_id (UUID) -> session_id mappings for persistence.
    """

    version: int = 1
    chats: list[ChatSpec] = Field(default_factory=list)
    groups: list[ChatGroup] = Field(default_factory=default_chat_groups)

    @model_validator(mode="after")
    def ensure_system_groups(self) -> "ChatsFile":
        """Ensure every source-driven built-in group is present."""
        by_id = {group.id: group for group in self.groups}
        defaults = default_chat_groups()
        for group in defaults:
            if group.id not in by_id:
                self.groups.append(group)
        return self
