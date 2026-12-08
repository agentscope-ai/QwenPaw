# -*- coding: utf-8 -*-
"""Synchronous contracts consumed by history reads and turn recording.

Implementations may be called from different worker threads. Callers offload
I/O and wait for admitted writes during cancellation; implementations own
transactions and serialization. These are internal consumer contracts, not
yet the complete lifecycle contract for a storage plugin.
"""

from __future__ import annotations

from typing import Any, Protocol

from ...schemas import Message
from .transcript_models import (
    TranscriptCursor,
    TranscriptPage,
    TranscriptUserMessagePage,
    TurnStatus,
)


class TranscriptReader(Protocol):
    """Read committed history using stable turn and event snapshot cursors."""

    def get_page(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        before: TranscriptCursor | None = None,
        after_message_id: str | None = None,
        before_message_id: str | None = None,
        limit: int = 5,
        max_bytes: int = 2 * 1024 * 1024,
        max_content_blocks: int = 40,
    ) -> TranscriptPage | None:
        """Return a bounded page, or None for a missing conversation."""

    def get_user_message_text(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        message_id: str,
    ) -> str | None:
        """Return the complete user input identified by message_id."""

    def get_user_message_page(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        before: TranscriptCursor | None = None,
        limit: int = 200,
    ) -> TranscriptUserMessagePage | None:
        """Return navigation entries from the cursor's stable snapshot."""


class TranscriptWriter(Protocol):
    """Persist conversation facts and their projections for the recorder.

    Every operation receives the full logical conversation identity. Repeated
    identical writes must be safe; conflicting idempotency keys must fail.
    Implementations must not acknowledge a write before its transaction commits.
    """

    def import_legacy_messages(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        messages: list[Message],
    ) -> bool:
        """Seed legacy history once; return whether messages were imported."""

    def start_turn(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
        replaces_turn_id: str | None = None,
        created_at: str | None = None,
    ) -> None:
        """Persist the turn before accepting its messages."""

    def upsert_message(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
        message: Message,
        ordinal: int,
        finished_at: str | None = None,
    ) -> None:
        """Append the message fact and update its display projection."""

    def commit_turn(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
        status: TurnStatus,
        messages: list[tuple[Message, int]],
        runtime: dict[str, Any] | None = None,
        usage: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
        finished_at: str | None = None,
    ) -> None:
        """Atomically commit messages, runtime, usage and terminal status."""

    def fail_turn(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
        error: dict[str, Any],
    ) -> bool:
        """Fail an unsettled turn and unapplied steers in one transaction."""

    def find_turn_for_message(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        message_id: str | None = None,
        client_message_id: str | None = None,
    ) -> str | None:
        """Resolve a regeneration target without creating a conversation."""

    def accept_steer(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
        client_message_id: str,
        content: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Durably accept an idempotent input for a running turn."""

    def apply_steers(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
        messages: list[tuple[Message, int]],
        step_index: int,
    ) -> None:
        """Commit applied receipts together with their visible messages."""

    def fail_steers(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
        reason: str,
    ) -> None:
        """Settle unapplied inputs when their turn cannot consume them."""
