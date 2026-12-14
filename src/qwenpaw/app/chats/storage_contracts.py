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
from typing import Any, Literal, Protocol, TypedDict, runtime_checkable
from ...config.config import SessionStorageConfig

from ...schemas import Message
from .models import ChatSpec
from .transcript_models import (
    RuntimeSnapshot,
    TranscriptCursor,
    TranscriptPage,
    TranscriptUserMessagePage,
    TurnStatus,
)


class DeletionTarget(TypedDict):
    """Immutable owner captured when deletion is prepared; None means absent."""

    session_id: str
    user_id: str
    channel: str
    storage_id: str | None


class PendingDeletion(TypedDict):
    """prepared -> cleanup_pending -> removed after successful cleanup.

    The host removes chats.json mappings between the two phases. On restart,
    a prepared operation with surviving mappings is rolled back; without those
    mappings cleanup is resumed. Never delete a replacement storage owner.
    """

    operation_id: str
    chat_ids: list[str]
    targets: list[DeletionTarget]
    phase: Literal["prepared", "cleanup_pending"]
    last_error: str | None
    attempt_count: int


class PendingFork(TypedDict):
    """local_ready -> provider_calling -> provider_bound -> removed.

    chat is a JSON-mode ChatSpec. provider_calling marks an ambiguous external
    side effect: recovery must not replay it blindly. provider_bound persists
    external_id before the host publishes the child chat. Remove the journal
    only after registration or a proven safe rollback.
    """

    child_chat_id: str
    chat: dict[str, Any]
    provider: str
    phase: Literal["local_ready", "provider_calling", "provider_bound"]
    external_id: str | None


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
        """Atomically commit messages, runtime, usage and terminal status.

        runtime supplies state and optional write_runtime_state flags (excluding
        identity, turn_id and current_usage). usage has usage/context_usage
        keys, each a JSON object or None. With runtime, apply usage to that
        revision; without runtime, update existing runtime usage if present.
        Also attach usage to the turn's closing assistant message. No reader
        may observe a terminal turn without these facts and projections. Roll
        back every part on failure; preserve the prior committed runtime.
        """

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

    def register_session(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        storage_id: str,
    ) -> str:
        """Atomically bind an identity to its immutable storage ID.

        The host proposes storage_id before publishing chats.json. If the
        identity already exists, return its original ID, even if the proposal
        differs; retries must not allocate another session. Reject an ID owned
        by a different identity. Return only after the binding is durable.
        Later recording and exports must use this binding without reading
        chats.json. A failed host index write can leave an empty bound session;
        retrying registration must recover that same binding.
        """

    def recall_path(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> Path | None:
        """Return the session's current local Recall projection, if present."""

    def legacy_migration_complete(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> bool:
        """Read the durable completion marker without creating a session."""

    def export_workspace_snapshot(self, destination: Path) -> None:
        """Write a consistent portable catalog and transcript databases.

        The destination is an empty host-owned staging directory. Export must
        fail if deletion cleanup is incomplete. It must not mutate live state.
        The host adds its captured chats.json and checks its bindings against
        the exported catalog. An optional provider-exported chats.json must
        agree with that host snapshot; providers need not read the host index.
        Restoring this portable archive selects the built-in SQLite backend.
        """

    def recover_startup_state(self) -> None:
        """Recover workspace-owned transcript state during startup."""

    def recording_lease(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
    ) -> AbstractContextManager[None]:
        """Keep live recording owned through failed-write finalization.

        Factory and entry run together in a worker; exit may run in a different
        worker. Do not retain thread-affine locks or transactions across yield.
        Track ownership by session/turn, not by thread. The host drains admitted
        writes before exiting, including after repeated cancellation.
        """

    def read_provider_state(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> dict[str, Any]:
        """Return binding, boundaries and has_history for this identity.

        binding is the latest provider-session payload or None; boundaries maps
        completed turn IDs to provider boundary payloads. has_history indicates
        completed transcript history. Reads must not create a session.
        """

    def read_legacy_turn_blocks(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> dict:
        """Map completed legacy turn IDs to ordered (role, block JSON) pairs.

        Exclude superseded messages and turns before the migration anchor;
        return an empty mapping when the session or legacy history is absent.
        """

    def record_provider_fact(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        kind: str,
        data: dict[str, Any],
        turn_id: str | None = None,
    ) -> None:
        """Append a provider session binding or exact turn boundary.

        kind is 'session_bound' or 'turn_boundary'; data is the provider's JSON
        payload. A turn boundary uses turn_id as its idempotency identity.
        Reject unknown kinds and conflicting retries without replacing facts.
        """

    def has_session(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> bool:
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

    def record_legacy_migration(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        complete: bool = False,
    ) -> bool:
        """Idempotently record migration start, or completion if complete=True.

        Return the original decision whether legacy runtime should be restored
        (no runtime existed at migration start). Retries preserve that decision.
        """

    def reset_incomplete_migration(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        provider_binding: dict | None = None,
    ) -> bool:
        """Reset a failed legacy import after the host validates its sources.

        Return False for absent or complete/native sessions. Otherwise replace
        only disposable import state, retaining the storage ID and original
        identity, and persist a migration-start marker before returning True.
        Reject conflicting provider bindings, active turns and pending deletion;
        drain readers before replacement. An interrupted reset must be retryable
        without deleting native data or publishing an initialized empty session.
        """

    def has_incomplete_legacy_migration(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> bool:
        """Read migration readiness without creating a conversation."""

    def write_runtime_state(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        state: dict[str, Any],
        current_usage: dict[str, Any] | None = None,
        reset_context: bool = False,
        reset_provider: str | None = None,
        only_if_missing: bool = False,
        turn_id: str | None = None,
        migration_anchor: bool = False,
        migration_approximate: bool = False,
        context_generation: int | None = None,
        exact_current_usage: bool = False,
        legacy_import: bool = False,
    ) -> tuple[int, bool]:
        """Atomically persist runtime and its revision; return (generation, written).

        only_if_missing preserves an existing runtime. legacy_import may replace
        only an absent runtime or a migration-approximate revision. A skipped
        write returns the existing generation and False.

        context_generation explicitly sets the generation; reset_context then
        increments it, clears usage estimates, and starts a new context.
        reset_provider annotates the context reset with its provider name.
        current_usage=None preserves prior usage unless exact_current_usage is
        True, which permits clearing it. turn_id links the revision to a turn.
        migration_anchor records a legacy reconstruction boundary, including
        when only_if_missing skips a write; migration_approximate marks a
        best-effort reconstructed revision rather than an exact turn context.
        """

    def read_turn_context(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
    ) -> RuntimeSnapshot | None:
        """Return the exact committed turn context, or None if unavailable.

        A legacy display turn without a context revision is not an exact
        snapshot and must not be reconstructed as one by this operation.
        """

    def turn_context_exists(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
    ) -> bool:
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

    def replace_runtime_state(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        state: dict[str, Any],
        context_generation: int,
        current_usage: dict[str, Any] | None,
    ) -> None:
        """Replace state, generation and usage exactly, creating the session if needed.

        Unlike write_runtime_state, do not infer a generation increment or
        preserve prior usage when current_usage is None.
        """

    def set_current_usage(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        usage: dict[str, Any] | None,
        context_usage: dict[str, Any] | None,
    ) -> None:
        """Record usage and context_usage without replacing runtime state.

        Keep the current generation; raise KeyError if runtime is absent.
        """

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

    def history_steers(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        messages: list[Message],
    ) -> dict[str, list[dict[str, Any]]]:
        """Map turn IDs to steer receipts visible in the supplied history page.

        Applied receipts belong to the page containing their user message;
        unapplied/failed receipts appear only with the complete turn tail.
        Use the messages' transcript-position and fragment metadata to avoid
        repeating receipts across paginated fragments. Turns with no matching
        receipts have an empty list; an absent session raises ValueError.
        """

    def can_fork_turn(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
    ) -> bool:
        """Return whether the turn is a safe, exact fork boundary.

        Require a completed/cancelled turn with a committed context, no running
        prefix turns or accepted steers, and matching applied steer messages.
        Return False for missing/incomplete turns in an existing session;
        an absent session raises ValueError. Do not mutate state.
        """

    def list_steers(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str | None = None,
        latest: bool = False,
        include_messages: bool = False,
    ) -> list[dict[str, Any]]:
        """Return the latest revision of each steer receipt for this identity.

        turn_id filters a turn; latest=True selects the newest turn only when
        turn_id is absent. Otherwise include all turns. include_messages adds
        the visible user-message JSON to applied receipts when available.
        No matching receipts gives []; an absent session raises ValueError.
        Never create storage during reads.
        """

    def finish_turn(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
        status: TurnStatus,
        error: dict[str, Any] | None = None,
        finished_at: str | None = None,
    ) -> None:
        """Record terminal status, error and finish time for an existing turn.

        Successful replacements supersede their replaced turn's projection;
        failed replacements preserve it. An omitted finished_at uses UTC now.
        This operation does not write runtime or messages; use commit_turn to
        atomically persist those together with terminal status.
        """

    def read_replay_page(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
        through: int,
        after: int,
    ) -> list[tuple[int, str]]:
        """Return ordered (ordinal, message JSON) pairs for replay.

        after is an exclusive message ordinal; through is an inclusive envelope
        sequence-number watermark. Exclude initial user input, retaining steer
        messages. Return at most 40 messages and normally 2 MiB; a first message
        may exceed that budget up to 8 MiB, beyond which raise ValueError.
        Missing sessions raise ValueError; no matching messages gives [].
        """

    def attach_turn_usage(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
        usage: dict[str, Any] | None,
        context_usage: dict[str, Any] | None,
    ) -> bool:
        """Attach usage/context_usage to the turn's last assistant message.

        Return False if there is no assistant message, True if updated or
        already identical. Persist the usage fact and projection atomically;
        repeated identical snapshots must not append duplicate facts. An absent
        session raises ValueError.
        """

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
        """Persist a prepared owner before any visible side effect.

        Each target supplies session_id/user_id/channel. Atomically capture
        its current storage_id (or None) with the operation. Hold this identity
        against new writers until finish_deletion_operation removes the owner.
        """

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

    def pending_deletion_operations(self) -> list[PendingDeletion]:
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

    def pending_forks(self) -> list[PendingFork]:
        """Return pending native forks without changing their phase."""

    def pending_fork_for(
        self,
        parent_chat_id: str,
        turn_id: str,
    ) -> PendingFork | None:
        """Find an unfinished fork for one parent turn."""

    def close(self) -> None:
        """Close all per-session stores and the catalog."""


class SelectedSessionStorage(SessionStorage, Protocol):
    """Host-owned storage handle; provider factories supply SessionStorage."""

    @property
    def selection(self) -> SessionStorageConfig:
        """Return the selection fixed at construction, never an inferred default."""
