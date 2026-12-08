# -*- coding: utf-8 -*-
"""Synchronous contracts consumed by history reads and turn recording.

Implementations may be called from different worker threads. Callers offload
I/O and wait for admitted writes during cancellation; implementations own
transactions and serialization. SessionStorage is the complete workspace
contract; the smaller reader/writer protocols describe individual consumers.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from ...schemas import Message
from .models import ChatSpec
from .transcript_models import (
    RuntimeSnapshot,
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


class SessionStorageError(RuntimeError):
    """A backend could not complete a storage operation."""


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


@runtime_checkable
class SessionStorage(TranscriptReader, TranscriptWriter, Protocol):
    """Workspace-scoped session persistence supplied by a storage plugin.

    The host owns this instance from construction through final close. Database
    connections, transaction boundaries and durable recovery belong to the
    implementation. Deletion tokens are opaque to callers. Session snapshots
    use the existing portable SQLite transcript format, regardless of the live
    database engine. Recall exposes a local SQLite projection for the sandboxed
    query tools; it is not the backend's authoritative runtime state.
    """

    def recall_path(self, **identity: Any) -> Path | None:
        """Return the session's current local Recall projection, if present."""

    def legacy_migration_complete(self, **identity: Any) -> bool:
        """Read the durable completion marker without creating a session."""

    def export_workspace_snapshot(self, destination: Path) -> None:
        """Write a consistent portable catalog, transcripts and chats.json.

        The destination is an empty host-owned staging directory. Export must
        fail if deletion cleanup is incomplete. It must not mutate live state.
        Restoring this portable archive selects the built-in SQLite backend.
        """

    def recover_startup_state(self) -> None:
        """Recover workspace-owned transcript state during startup."""

    def recording_lease(
        self,
        *,
        turn_id: str,
        **identity: Any,
    ) -> AbstractContextManager[None]:
        """Keep live recording owned through failed-write finalization."""

    def read_provider_state(self, **identity: Any) -> dict[str, Any]:
        """Read native session and Turn bindings for one conversation."""

    def read_legacy_turn_blocks(self, **identity: Any) -> dict:
        """Read imported turns under the conversation identity lease."""

    def record_provider_fact(
        self,
        *,
        kind: str,
        data: dict[str, Any],
        turn_id: str | None = None,
        **identity: Any,
    ) -> None:
        """Persist provider facts in the session-owned event database."""

    def has_session(self, **kwargs: Any) -> bool:
        """Return whether a durable transcript session already exists."""

    def storage_id_for(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> str:
        """Return the immutable physical identity for a logical session."""

    def ensure_session_database(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> None:
        """Create the empty destination before legacy Recall import."""

    def ensure_empty_session_database(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> None:
        """Materialize an empty registered chat for a checkpoint."""

    def is_empty_session(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> bool:
        """Return whether a durable session has no conversation state."""

    def read_runtime_state(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> RuntimeSnapshot | None:
        """Read one session's authoritative runtime snapshot."""

    def read_current_usage(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> tuple[int, dict[str, Any] | None] | None:
        """Read context usage without decoding the runtime state."""

    def record_legacy_migration(self, **kwargs: Any) -> bool:
        """Record migration progress under the conversation lease."""

    def has_incomplete_legacy_migration(self, **identity: Any) -> bool:
        """Read migration readiness without creating a conversation."""

    def write_runtime_state(self, **kwargs: Any) -> tuple[int, bool]:
        """Persist one session's runtime snapshot."""

    def read_turn_context(self, **kwargs: Any) -> RuntimeSnapshot | None:
        """Read a committed turn context under the session identity lease."""

    def turn_context_exists(self, **kwargs: Any) -> bool:
        """Report turn-context presence without rebuilding the revision."""

    def update_runtime_state(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        path: list[str],
        value: Any,
        create_if_missing: bool,
        delete: bool = False,
    ) -> None:
        """Update one nested runtime value under the session lock."""

    def replace_runtime_state(self, **kwargs: Any) -> None:
        """Replace one session's runtime snapshot exactly."""

    def set_current_usage(self, **kwargs: Any) -> None:
        """Update the current context projection for one session."""

    def export_session_database(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> bytes:
        """Export one session database for a checkpoint."""

    def restore_session_database(
        self,
        blob: bytes,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> None:
        """Restore one session database from a checkpoint."""

    def history_steers(self, **kwargs: Any) -> dict:
        """history steers"""

    def can_fork_turn(self, **kwargs: Any) -> bool:
        """can fork turn"""

    def list_steers(self, **kwargs: Any) -> list[dict]:
        """list steers"""

    def finish_turn(self, **kwargs: Any) -> None:
        """finish turn"""

    def read_replay_page(self, **kwargs: Any) -> list[tuple[int, str]]:
        """Read a bounded committed replay page under a session lease."""

    def attach_turn_usage(self, **kwargs: Any) -> bool:
        """attach turn usage"""

    def clone_session(
        self,
        *,
        source_session_id: str,
        source_user_id: str,
        source_channel: str,
        target_session_id: str,
        target_user_id: str,
        target_channel: str,
        target_storage_id: str | None = None,
    ) -> bool:
        """Clone completed history and agent runtime into a new session."""

    def fork_at_turn(
        self,
        *,
        source_session_id: str,
        source_user_id: str,
        source_channel: str,
        source_chat_id: str,
        turn_id: str,
        target_session_id: str,
        target_user_id: str,
        target_channel: str,
        target_storage_id: str,
        native_context: bool = False,
    ) -> int:
        """Create one independently rebuildable conversation at a turn."""

    def session_message_payloads(
        self,
        *,
        start_date: str,
        end_date: str,
    ) -> list[tuple[str, str, list[dict[str, Any]]]]:
        """Return persisted messages grouped by session and channel."""

    def session_runtime_payloads(
        self,
    ) -> list[tuple[str, str, dict[str, Any]]]:
        """Return runtime states grouped by session and channel."""

    def delete_session(
        self,
        session_id: str,
        user_id: str | None = None,
        channel: str | None = None,
    ) -> bool:
        """Delete one session after staging its database for rollback."""

    def stage_session_deletion(
        self,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> Any | None:
        """Move one transcript aside without committing its deletion."""

    def restore_staged_session_deletion(self, deletion: Any) -> None:
        """Restore a transcript because chat index deletion did not commit."""

    def commit_staged_session_deletion(self, deletion: Any) -> bool:
        """Commit a staged transcript deletion after chats.json changes."""

    def begin_deletion_operation(
        self,
        chat_ids: list[str],
        targets: list[dict[str, str]],
    ) -> str:
        """Persist one deletion owner before any visible side effect."""

    def has_pending_session_deletion(
        self,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> bool:
        """Keep new writers out while identity-based cleanup is pending."""

    def cleanup_deletion_target(self, target: dict[str, Any]) -> None:
        """Retry only the database owned by the original deletion."""

    def mark_deletion_mapping_deleted(self, operation_id: str) -> None:
        """Record the logical commit after the chat mapping is removed."""

    def record_deletion_cleanup_failure(
        self,
        operation_id: str,
        error: str,
    ) -> None:
        """Retain a bounded diagnostic for a retryable cleanup failure."""

    def finish_deletion_operation(self, operation_id: str) -> None:
        """Remove a deletion owner after every cleanup step completes."""

    def pending_deletion_operations(self) -> list[dict[str, Any]]:
        """Return durable deletion work without mutating workspace state."""

    def has_pending_deletion(self, chat_id: str) -> bool:
        """Return whether a logically deleted chat still has an owner."""

    def begin_pending_fork(self, chat: ChatSpec, provider: str) -> None:
        """Persist a native fork owner before calling the provider."""

    def mark_pending_fork_calling(self, child_chat_id: str) -> None:
        """Record the provider ambiguity boundary before invocation."""

    def mark_pending_fork_bound(
        self,
        child_chat_id: str,
        external_id: str,
    ) -> None:
        """Persist the external identity before chat registration."""

    def finish_pending_fork(self, child_chat_id: str) -> None:
        """Remove a native fork owner after registration or safe rollback."""

    def pending_forks(self) -> list[dict[str, Any]]:
        """Return pending native forks without changing their phase."""

    def pending_fork_for(
        self,
        parent_chat_id: str,
        turn_id: str,
    ) -> dict[str, Any] | None:
        """Find an unfinished fork for one parent turn."""

    def close(self) -> None:
        """Close all per-session stores and the catalog."""
