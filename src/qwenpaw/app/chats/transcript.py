# -*- coding: utf-8 -*-
"""Durable, display-faithful chat transcript storage."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Literal, cast
from uuid import uuid4

from ...constant import QWENPAW_CLIENT_MESSAGE_ID_KEY
from ...schemas import Message, TextContent
from ...token_usage.turn_usage import TURN_USAGE_META_KEY
from ...utils.sqlite_uri import sqlite_uri
from ..visible_output import visible_replay_message
from .fork_boundary import can_fork_at_turn
from .models import session_storage_identity
from .context_revisions import (
    commit_turn_revision,
    has_turn_revision,
    read_revision_state,
    record_revision,
)
from .harness_session import (
    CLEAR_SEQ,
    TURN_ORIGIN,
    HarnessResumeState,
    delivery_key,
    delivery_key_sql,
    read_harness_resume_state,
    read_thread_account,
)
from .event_schema import advance_projection_watermark
from .event_store import ConversationEventStore, EventDraft
from .transcript_blocks import (
    message_envelope,
    replacement_ordinal,
    supersede_messages,
    write_message_blocks,
    write_message_envelope,
)
from .transcript_schema import (
    initialize_database,
    is_pristine_database,
    validate_database,
)
from .transcript_models import (
    RuntimeSnapshot,
    TranscriptCursor,
    TranscriptPage,
    TranscriptUserMessage,
    TranscriptUserMessagePage,
)
from .transcript_paging import TranscriptPageBuilder
from .projection_rebuild import rebuild_projections

_BUSY_TIMEOUT_MS = 5000
TurnStatus = Literal["running", "completed", "failed", "cancelled"]
_DEFAULT_PAGE_MAX_BYTES = 2 * 1024 * 1024
_DEFAULT_PAGE_MAX_CONTENT_BLOCKS = 40
_VISIBLE_MESSAGE_AT_SNAPSHOT = (
    "(m.superseded_at IS NULL OR NOT EXISTS ("
    "SELECT 1 FROM transcript_turns replacement "
    "JOIN event_log terminal ON terminal.turn_id = replacement.turn_id "
    "WHERE replacement.session_id = t.session_id "
    "AND replacement.replaces_turn_id = t.turn_id "
    "AND terminal.event_type = 'turn.completed' AND terminal.seq <= ?)) "
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _enum_value(value: Any) -> str:
    raw = getattr(value, "value", value)
    return str(raw or "")


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _content_hash(codec: str, payload: bytes) -> str:
    digest = hashlib.sha256()
    digest.update(codec.encode("utf-8"))
    digest.update(b"\0")
    digest.update(payload)
    return digest.hexdigest()


# pylint: disable=too-many-public-methods
class TranscriptStore:
    """Workspace-owned SQLite store for user-visible chat transcripts."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        storage_id: str | None = None,
        create: bool = True,
    ) -> None:
        self._path = Path(db_path).expanduser()
        self._storage_id = storage_id or self._path.stem
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        uri = sqlite_uri(self._path.resolve(), "rwc" if create else "rw")
        self._conn = sqlite3.connect(
            uri,
            uri=True,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        try:
            # On exFAT the first schema write can change the file's inode.
            # Validate existing databases before changing their journal mode.
            empty = self._conn.execute("PRAGMA page_count").fetchone()[0] == 0
            if empty:
                self._conn.execute("PRAGMA journal_mode=WAL")
            initialize_database(self._conn)
            if not empty:
                self._conn.execute("PRAGMA journal_mode=WAL")
            if storage_id is None:
                row = self._conn.execute(
                    "SELECT storage_id FROM transcript_sessions LIMIT 1",
                ).fetchone()
                if row is not None:
                    self._storage_id = str(row[0])
        except BaseException:
            self._conn.close()
            self._closed = True
            raise

    @property
    def path(self) -> Path:
        """Return the database path owned by this store."""
        return self._path

    @contextmanager
    def _read_connection(self) -> Iterator[sqlite3.Connection]:
        """Open a short-lived read-only connection for page reads."""
        uri = sqlite_uri(self._path.resolve(), "ro")
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        connection.execute("PRAGMA query_only=ON")
        try:
            yield connection
        finally:
            connection.close()

    @staticmethod
    def _client_message_id(message: Message) -> str | None:
        metadata = message.metadata or {}
        value = metadata.get(QWENPAW_CLIENT_MESSAGE_ID_KEY)
        nested = metadata.get("metadata")
        if not value and isinstance(nested, dict):
            value = nested.get(QWENPAW_CLIENT_MESSAGE_ID_KEY)
        return str(value) if value else None

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        with self._lock:
            if self._conn.in_transaction:
                yield
                return
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise

    def _write_fact_object(self, *, codec: str, value: Any) -> str:
        payload = _canonical_json(value).encode("utf-8")
        content_hash = _content_hash(codec, payload)
        self._conn.execute(
            "INSERT OR IGNORE INTO content_objects("
            "content_hash, codec, payload, byte_length) "
            "VALUES (?, ?, ?, ?)",
            (content_hash, codec, payload, len(payload)),
        )
        return content_hash

    def _append_fact(
        self,
        *,
        event_type: str,
        payload: dict[str, Any],
        idempotency_key: str,
        recorded_at: str,
        turn_id: str | None = None,
        message_id: str | None = None,
        block_id: str | None = None,
    ) -> int:
        payload_json = _canonical_json(payload)
        envelope = {
            "block_id": block_id,
            "event_type": event_type,
            "message_id": message_id,
            "payload": payload,
            "payload_version": 1,
            "turn_id": turn_id,
        }
        payload_hash = hashlib.sha256(
            _canonical_json(envelope).encode("utf-8"),
        ).hexdigest()
        cursor = self._conn.execute(
            "INSERT INTO event_log("
            "event_id, event_type, payload_version, turn_id, message_id, "
            "block_id, payload_json, payload_hash, idempotency_key, "
            "recorded_at) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(idempotency_key) DO NOTHING",
            (
                uuid4().hex,
                event_type,
                turn_id,
                message_id,
                block_id,
                payload_json,
                payload_hash,
                idempotency_key,
                recorded_at,
            ),
        )
        if cursor.rowcount == 1:
            if cursor.lastrowid is None:
                raise RuntimeError("event append returned no sequence")
            event_seq = int(cursor.lastrowid)
            advance_projection_watermark(
                self._conn,
                event_seq,
                updated_at=recorded_at,
            )
            return event_seq
        row = self._conn.execute(
            "SELECT seq, payload_hash FROM event_log "
            "WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if row is None or row["payload_hash"] != payload_hash:
            raise ValueError("event idempotency conflict")
        event_seq = int(row["seq"])
        advance_projection_watermark(
            self._conn,
            event_seq,
            updated_at=recorded_at,
        )
        return event_seq

    @staticmethod
    def _legacy_anchor_turn_seq(connection, session_id: str) -> int:
        return connection.execute(
            "SELECT COALESCE(MAX(t.turn_seq), 0) FROM context_revisions r "
            "JOIN transcript_turns t ON t.session_id = r.session_id "
            "AND t.turn_id = r.anchor_turn_id "
            "WHERE r.session_id = ? AND r.kind = 'migration_anchor'",
            (session_id,),
        ).fetchone()[0]

    def read_provider_state(
        self,
        *,
        session_id: str,
        user_id=None,
        channel=None,
    ) -> dict[str, Any]:
        """Read external identities directly from immutable provider facts."""
        with self._read_connection() as connection:
            connection.execute("BEGIN")
            session = self._session_row(session_id, connection)
            if session is None:
                return {
                    "binding": None,
                    "boundaries": {},
                    "has_history": False,
                    "has_failed_delivery": False,
                }
            if user_id is not None and channel is not None:
                self._assert_identity(
                    session,
                    user_id=user_id,
                    channel=channel,
                )
            rows = connection.execute(
                "SELECT event_type, turn_id, payload_json FROM event_log "
                "WHERE event_type IN "
                "('provider.session_bound', 'provider.turn_boundary') "
                "ORDER BY seq",
            ).fetchall()
            # Who answered each turn, where its own facts tell.
            turn_harnesses = {
                str(turn): origin
                for turn, origin in connection.execute(
                    f"SELECT t.turn_id, {TURN_ORIGIN} FROM transcript_turns t "
                    "JOIN event_log e ON e.turn_id=t.turn_id "
                    "AND e.event_type='turn.started' "
                    "WHERE t.session_id=? ORDER BY e.seq",
                    (session_id,),
                )
                if origin
            }
            completed = {
                str(row[0])
                for row in connection.execute(
                    "SELECT turn_id FROM transcript_turns "
                    "WHERE session_id = ? AND status = 'completed'",
                    (session_id,),
                )
            }
            has_history = (
                connection.execute(
                    "SELECT 1 FROM transcript_turns WHERE session_id = ? "
                    "AND status = 'completed' LIMIT 1",
                    (session_id,),
                ).fetchone()
                is not None
            )
            # A turn that was sent and then failed may have reached its
            # Harness. The next one is told about it like any other turn.
            has_failed_delivery = (
                connection.execute(
                    "SELECT 1 FROM transcript_turns t JOIN event_log d ON "
                    "d.idempotency_key="
                    f"{delivery_key_sql('t.turn_id', 'dispatch')} "
                    "WHERE t.session_id = ? AND t.replaces_turn_id IS NULL "
                    "AND t.status IN ('failed','cancelled') LIMIT 1",
                    (session_id,),
                ).fetchone()
                is not None
            )
            legacy_anchor = self._legacy_anchor_turn_seq(
                connection,
                session_id,
            )
            if legacy_anchor:
                completed.difference_update(
                    row[0]
                    for row in connection.execute(
                        "SELECT turn_id FROM transcript_turns "
                        "WHERE session_id = ? AND turn_seq < ? "
                        "AND turn_id LIKE 'legacy:%'",
                        (session_id, legacy_anchor),
                    )
                )
        binding = None
        boundaries = {}
        for row in rows:
            payload = json.loads(row["payload_json"])
            if row["event_type"] == "provider.session_bound":
                binding = payload
            elif row["turn_id"] in completed:
                boundaries[str(row["turn_id"])] = payload
        return {
            "binding": binding,
            "turn_harnesses": turn_harnesses,
            "boundaries": boundaries,
            "has_history": has_history,
            "has_failed_delivery": has_failed_delivery,
        }

    def harness_resume_state(
        self,
        *,
        session_id: str,
        harness: str,
    ) -> HarnessResumeState:
        """Read the current generation without changing historical fork facts."""
        return self._read_snapshot(
            read_harness_resume_state,
            session_id=session_id,
            harness=harness,
            storage_id=self._storage_id,
        )

    def harness_thread_account(self, *, session_id, **thread) -> str | None:
        """The last account known for a thread of this chat, in any turn."""
        del session_id
        return self._read_snapshot(read_thread_account, **thread)

    def legacy_harness(self, *, session_id):
        """Identify a unique current-generation binding without opening the provider.

        A chat that went on without that Harness is not bound to it: nothing
        ties its last completed turn to a thread, so the Agent decides.
        """
        with self._read_connection() as db:
            rows = db.execute(
                "WITH current AS (SELECT * FROM event_log "
                f"WHERE seq>({CLEAR_SEQ})), "
                "bindings AS (SELECT json_extract(payload_json,'$.provider') AS harness, "
                "json_extract(payload_json,'$.external_session_id') AS thread, "
                "row_number() OVER (PARTITION BY "
                "json_extract(payload_json,'$.provider') "
                "ORDER BY seq DESC) AS position "
                "FROM current WHERE event_type='provider.session_bound') "
                "SELECT harness,thread FROM bindings WHERE position=1 "
                "AND EXISTS (SELECT 1 FROM transcript_sessions WHERE session_id=?) "
                "AND (SELECT json_extract(payload_json,'$.harness') FROM current "
                "WHERE event_type='turn.started' ORDER BY seq LIMIT 1) IS NULL "
                "AND harness IS COALESCE((SELECT COALESCE("
                f"{TURN_ORIGIN},'') FROM current e "
                "JOIN transcript_turns t ON t.turn_id=e.turn_id "
                "WHERE e.event_type='turn.started' AND t.session_id=? "
                "AND t.status='completed' "
                "ORDER BY t.turn_seq DESC LIMIT 1),harness)",
                (session_id, session_id),
            )
            active = [row[0] for row in rows if row[1] and row[0]]
            return active[0] if len(active) == 1 else None

    def authorize_harness_replacement(
        self,
        *,
        session_id,
        harness,
        revision,
        cwd,
    ):
        """Record consent against the exact history reviewed, without dispatch."""
        with self._transaction():
            state = read_harness_resume_state(
                self._conn,
                session_id,
                harness,
                self._storage_id,
            )
            if state.revision != revision:
                raise ValueError("The chat changed. Review the thread again.")
            if self._conn.execute(
                "SELECT 1 FROM transcript_turns WHERE session_id=? AND status='running'",
                (session_id,),
            ).fetchone():
                raise ValueError("Wait for the current turn to finish.")
            old = state.binding or {}
            self._append_fact(
                event_type="harness.replacement_requested",
                payload={
                    "harness": harness,
                    "revision": revision,
                    "cwd": cwd,
                    "previous_thread_id": old.get("external_session_id"),
                },
                idempotency_key=f"harness:replace:{revision}:{cwd}",
                recorded_at=_utc_now(),
            )

    def public_handoff(self, **arguments):
        from .harness_history import public_handoff

        return self._read_snapshot(public_handoff, **arguments)

    def read_public_history(self, **arguments):
        from .harness_history import read_public_history

        return self._read_snapshot(
            read_public_history,
            storage_id=self._storage_id,
            **arguments,
        )

    def _read_snapshot(self, reader, **arguments):
        with self._read_connection() as db:
            db.execute("BEGIN")
            return reader(db, **arguments)

    def read_legacy_turn_blocks(self, *, session_id: str) -> dict:
        """Read completed imported turns for exact provider matching."""
        with self._read_connection() as connection:
            rows = connection.execute(
                "SELECT t.turn_id, m.role, b.payload_json "
                "FROM transcript_turns t "
                "JOIN transcript_messages m ON m.session_id=t.session_id "
                "AND m.turn_id=t.turn_id "
                "JOIN transcript_blocks b ON b.session_id=m.session_id "
                "AND b.message_id=m.message_id "
                "WHERE t.session_id=? AND t.status='completed' "
                "AND t.turn_id LIKE 'legacy:%' "
                "AND t.turn_seq >= ? "
                "AND m.superseded_at IS NULL "
                "ORDER BY t.turn_seq, m.ordinal, b.ordinal",
                (
                    session_id,
                    self._legacy_anchor_turn_seq(
                        connection,
                        session_id,
                    ),
                ),
            ).fetchall()
        turns = {}
        for row in rows:
            turns.setdefault(row["turn_id"], []).append(
                (row["role"], json.loads(row["payload_json"])),
            )
        return turns

    def record_provider_fact(
        self,
        *,
        session_id: str,
        kind: str,
        data: dict[str, Any],
        turn_id: str | None = None,
    ) -> None:
        """Append a provider identity, exact fork boundary or known account.

        ``thread_account`` is the account of a thread. It limits who may use
        that thread, and does not say who made any of its turns.
        """
        if kind not in {"session_bound", "turn_boundary", "thread_account"}:
            raise ValueError("invalid provider fact kind")
        with self._transaction():
            self._append_fact(
                event_type=f"provider.{kind}",
                payload=data,
                idempotency_key=(
                    f"provider:boundary:{turn_id}"
                    if kind == "turn_boundary"
                    else uuid4().hex
                ),
                recorded_at=_utc_now(),
                turn_id=turn_id,
            )

    def delivery_status(self, *, session_id: str, turn_id: str) -> str | None:
        """Classify a repeated submission from durable facts in this chat."""
        with self._lock:
            row = self._conn.execute(
                "SELECT t.status, "
                "EXISTS(SELECT 1 FROM event_log WHERE idempotency_key=?), "
                "EXISTS(SELECT 1 FROM event_log WHERE idempotency_key=?) "
                "FROM transcript_turns t WHERE session_id=? AND turn_id=?",
                (
                    delivery_key(turn_id, "prepared"),
                    delivery_key(turn_id, "dispatch"),
                    session_id,
                    turn_id,
                ),
            ).fetchone()
            if row is None:
                return None
            status, prepared, dispatched = row
            if status == "completed":
                return "completed"
            if status == "running":
                return "in_progress"
            if prepared and not dispatched:
                return "not_sent"
            return "unknown"

    def latest_delivery_notice(self, *, session_id: str) -> str | None:
        """Report a last turn whose Harness may have gone on unseen.

        The built-in agent stops with its turn, and so does a Harness that
        confirmed the stop or reported that the turn failed.
        """
        with self._lock:
            turn = self._conn.execute(
                "SELECT turn_id FROM (SELECT * FROM transcript_turns "
                "WHERE session_id=? ORDER BY turn_seq DESC LIMIT 1) t "
                "WHERE status IN ('cancelled','failed') AND EXISTS("
                "SELECT 1 FROM event_log WHERE idempotency_key="
                f"{delivery_key_sql('t.turn_id', 'prepared')} "
                "AND json_extract(payload_json,'$.harness')!='qwenpaw') "
                "AND NOT EXISTS(SELECT 1 FROM event_log WHERE idempotency_key "
                f"IN ({delivery_key_sql('t.turn_id', 'interrupted')},"
                f"{delivery_key_sql('t.turn_id', 'failed')}))",
                (session_id,),
            ).fetchone()
            return turn and self.delivery_status(
                session_id=session_id,
                turn_id=turn["turn_id"],
            )

    def record_delivery(
        self,
        *,
        session_id: str,
        turn_id: str,
        phase: str,
        data: dict,
    ) -> None:
        """Keep the initial dispatch intent, any fallback and the native receipt.

        ``interrupted`` and ``failed`` name the turn that the Harness itself
        reported as ended that way. ``unread`` marks a turn that reached no
        model, such as a command.
        """
        if phase not in {
            "dispatch",
            "fallback",
            "accepted",
            "interrupted",
            "failed",
            "unread",
        }:
            raise ValueError("invalid delivery phase")
        with self._transaction():
            if (
                self.delivery_status(session_id=session_id, turn_id=turn_id)
                != "in_progress"
            ):
                raise ValueError("submission no longer running")
            facts = {
                row["event_type"]: json.loads(row["payload_json"])
                for row in self._conn.execute(
                    "SELECT event_type, payload_json FROM event_log "
                    "WHERE turn_id=? AND event_type IN "
                    "('harness.dispatch','harness.accepted','provider.turn_boundary')",
                    (turn_id,),
                )
            }
            sent = facts.get("harness.dispatch", {})
            if phase == "dispatch" and "harness.dispatch" in facts:
                raise ValueError("submission already dispatched")
            if phase == "fallback" and (
                sent.get("handoff_delivery"),
                sent.get("thread_id"),
            ) != ("native", data.get("thread_id")):
                raise ValueError(
                    "fallback requires a native dispatch on this thread",
                )
            # The account that ran the turn, also on a thread whose own is
            # not recorded. The acknowledgement has to say it by itself: the
            # turn may be stopped before its boundary is saved.
            account = sent.get("account") or sent.get("namespace")
            ran_as = {"namespace": account} if account else {}
            if phase == "accepted" and sent.get("thread_id"):
                data = {
                    **data,
                    "provider": sent["harness"],
                    "external_session_id": sent["thread_id"],
                    **ran_as,
                }
            if phase in {"interrupted", "failed"}:
                # Derive the thread from our own dispatch. The CLI may stop
                # before streaming an acceptance event (notably on first input).
                accepted = facts.get("harness.accepted", {})
                boundary = facts.get("provider.turn_boundary", {})
                thread = sent.get("thread_id")
                receipt = data.get("receipt")
                if (
                    not thread
                    or not isinstance(receipt, str)
                    or not receipt
                    or sent.get("harness") != data.get("harness")
                    or accepted.get("receipt", receipt) != receipt
                    or boundary.get("boundary_id", receipt) != receipt
                    or boundary.get("external_session_id", thread) != thread
                ):
                    return
                data = {
                    "provider": sent["harness"],
                    "external_session_id": thread,
                    "boundary_id": receipt,
                    **ran_as,
                }
            self._append_fact(
                event_type=f"harness.{phase}",
                idempotency_key=delivery_key(turn_id, phase),
                recorded_at=_utc_now(),
                turn_id=turn_id,
                payload=data,
            )

    def _append_session_fact(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        recorded_at: str,
    ) -> None:
        session = self._session_row(session_id)
        if session is not None:
            self._assert_identity(session, user_id=user_id, channel=channel)
            # Aliases must not change the immutable session-created fact.
            user_id = session["user_id"]
        self._append_fact(
            event_type="session.created",
            payload={
                "channel": channel,
                "session_id": session_id,
                "storage_id": self._storage_id,
                "user_id": user_id,
            },
            idempotency_key="session:created",
            recorded_at=recorded_at,
        )

    def _session_row(
        self,
        session_id: str,
        connection: sqlite3.Connection | None = None,
    ) -> sqlite3.Row | None:
        database = connection or self._conn
        return database.execute(
            "SELECT * FROM transcript_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()

    @staticmethod
    def _assert_identity(
        row: sqlite3.Row,
        *,
        user_id: str,
        channel: str,
        storage_id: str | None = None,
    ) -> None:
        if session_storage_identity(
            row["session_id"],
            row["user_id"],
            row["channel"],
        ) != session_storage_identity(row["session_id"], user_id, channel) or (
            storage_id is not None and row["storage_id"] != storage_id
        ):
            raise ValueError("transcript session identity mismatch")

    def has_session(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> bool:
        """Return whether this database already owns the session."""
        with self._read_connection() as connection:
            session = self._session_row(session_id, connection)
            if session is None:
                return False
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            return True

    def ensure_session_identity(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> None:
        """Initialize a recording destination without creating a turn."""
        with self._transaction():
            self._conn.execute(
                "INSERT INTO transcript_sessions "
                "(session_id, storage_id, user_id, channel) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(session_id) DO NOTHING",
                (session_id, self._storage_id, user_id, channel),
            )
            session = self._session_row(session_id)
            assert session is not None
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            self._append_session_fact(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                recorded_at=_utc_now(),
            )

    def is_empty_session(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> bool:
        """Return whether a session has identity but no conversation state."""
        with self._read_connection() as connection:
            session = self._session_row(session_id, connection)
            if session is None:
                return False
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            has_state = connection.execute(
                "SELECT EXISTS(SELECT 1 FROM transcript_turns "
                "WHERE session_id = ?) OR "
                "EXISTS(SELECT 1 FROM session_runtime "
                "WHERE session_id = ?) OR "
                "EXISTS(SELECT 1 FROM context_revisions "
                "WHERE session_id = ?) OR "
                "EXISTS(SELECT 1 FROM event_log "
                "WHERE event_type <> 'session.created')",
                (session_id, session_id, session_id),
            ).fetchone()[0]
            return not bool(has_state)

    def is_pristine(self) -> bool:
        """Return whether the schema has no durable conversation data."""
        with self._read_connection() as connection:
            return is_pristine_database(connection)

    def read_runtime_state(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> RuntimeSnapshot | None:
        """Read the current runtime snapshot without mutating the store."""
        with self._read_connection() as connection:
            session = self._session_row(session_id, connection)
            if session is None:
                return None
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            row = connection.execute(
                "SELECT state_json, context_generation, current_usage_json "
                "FROM session_runtime WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if row is None:
                return None
            return RuntimeSnapshot(
                state=json.loads(row["state_json"]),
                context_generation=int(row["context_generation"]),
                current_usage=(
                    json.loads(row["current_usage_json"])
                    if row["current_usage_json"]
                    else None
                ),
            )

    def read_current_usage(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> tuple[int, dict[str, Any] | None] | None:
        """Read context usage without decoding the runtime state."""
        with self._read_connection() as connection:
            session = self._session_row(session_id, connection)
            if session is None:
                return None
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            row = connection.execute(
                "SELECT context_generation, current_usage_json "
                "FROM session_runtime WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if row is None:
                return None
            usage = (
                json.loads(row["current_usage_json"])
                if row["current_usage_json"]
                else None
            )
            return int(row["context_generation"]), usage

    def read_turn_context(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
    ) -> RuntimeSnapshot | None:
        """Read the exact committed context; legacy turns have no revision."""
        with self._read_connection() as connection:
            session = self._session_row(session_id, connection)
            if session is None:
                return None
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            row = connection.execute(
                "SELECT r.revision_id, r.context_generation, "
                "COALESCE(u.usage_json, r.current_usage_json) "
                "AS current_usage_json FROM turn_context_revision t "
                "JOIN context_revisions r ON r.session_id = t.session_id "
                "AND r.revision_id = t.revision_id "
                "LEFT JOIN projection_turn_usage u "
                "ON u.session_id = t.session_id "
                "AND u.turn_id = t.turn_id "
                "WHERE t.session_id = ? AND t.turn_id = ?",
                (session_id, turn_id),
            ).fetchone()
            if row is None:
                return None
            return RuntimeSnapshot(
                state=read_revision_state(
                    connection,
                    session_id=session_id,
                    revision_id=str(row["revision_id"]),
                ),
                context_generation=int(row["context_generation"]),
                current_usage=(
                    json.loads(row["current_usage_json"])
                    if row["current_usage_json"]
                    else None
                ),
            )

    def turn_context_exists(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
    ) -> bool:
        """Report whether one turn already owns a readable revision.

        Same identity checks as ``read_turn_context``, but no chain rebuild:
        callers that only need existence must not pay for the whole context.
        """
        with self._read_connection() as connection:
            session = self._session_row(session_id, connection)
            if session is None:
                return False
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            return has_turn_revision(
                connection,
                session_id=session_id,
                turn_id=turn_id,
            )

    def replaced_append(self, *, session_id, user_id, channel, turn_id):
        """Read what the turn that ``turn_id`` replaces added to the context.

        None when that turn saved no context. Nothing when what it saved is
        not the context before it with messages added at the end.
        """
        with self._read_connection() as db:
            session = self._session_row(session_id, db)
            if session is None:
                return None
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            row = db.execute(
                "SELECT r.revision_id, r.parent_revision_id, r.kind "
                "FROM transcript_turns t JOIN turn_context_revision b "
                "ON b.session_id = t.session_id "
                "AND b.turn_id = t.replaces_turn_id "
                "JOIN context_revisions r ON r.session_id = b.session_id "
                "AND r.revision_id = b.revision_id "
                "WHERE t.session_id = ? AND t.turn_id = ?",
                (session_id, turn_id),
            ).fetchone()
            if row is None or row["kind"] != "turn_commit":
                return None if row is None else []

            def context(revision):
                state = read_revision_state(
                    db,
                    session_id=session_id,
                    revision_id=revision,
                )
                agent = (state.get("agent") or {}).get("state") or {}
                return agent.get("context") or []

            parent = row["parent_revision_id"]
            prior = context(parent) if parent else []
            saved = context(row["revision_id"])
            return saved[len(prior) :] if saved[: len(prior)] == prior else []

    def replaces_unsaved_harness_turn(
        self,
        *,
        session_id,
        user_id,
        channel,
        turn_id,
    ):
        """Only a recorded external attempt can prove no rewind is needed."""
        if not self.has_session(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
        ):
            return False
        with self._read_connection() as db:
            found = db.execute(
                "SELECT 1 FROM transcript_turns r JOIN transcript_turns t "
                "ON t.session_id=r.session_id AND t.turn_id=r.replaces_turn_id "
                "JOIN event_log e ON "
                f"e.idempotency_key={delivery_key_sql('t.turn_id', 'prepared')} "
                "WHERE r.session_id=? AND r.turn_id=? "
                "AND t.status IN ('failed','cancelled') "
                "AND json_extract(e.payload_json,'$.harness') NOT IN ('','qwenpaw') "
                "AND NOT EXISTS (SELECT 1 FROM turn_context_revision b "
                "WHERE b.session_id=t.session_id AND b.turn_id=t.turn_id)",
                (session_id, turn_id),
            ).fetchone()
        return found is not None

    def _ensure_migration_anchor(
        self,
        *,
        session_id: str,
        state: dict[str, Any],
        generation: int,
        usage_json: str | None,
        created_at: str,
    ) -> None:
        latest = self._conn.execute(
            "SELECT turn_id FROM transcript_turns "
            "WHERE session_id = ? AND status != 'running' "
            "ORDER BY turn_seq DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if latest is None:
            return
        bound = self._conn.execute(
            "SELECT 1 FROM turn_context_revision "
            "WHERE session_id = ? AND turn_id = ?",
            (session_id, latest[0]),
        ).fetchone()
        if bound is not None:
            return
        record_revision(
            self._conn,
            session_id=session_id,
            turn_id=str(latest[0]),
            state=state,
            generation=generation,
            usage_json=usage_json,
            created_at=created_at,
            kind="migration_anchor",
        )

    def record_legacy_migration(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        complete: bool = False,
    ) -> bool:
        """Persist migration ownership and its final completion boundary."""
        with self._transaction():
            self.ensure_session_identity(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
            row = self._conn.execute(
                "SELECT payload_json FROM event_log "
                "WHERE idempotency_key = ?",
                (f"migration:started:{session_id}",),
            ).fetchone()
            restore_runtime = (
                json.loads(row[0])["restore_runtime"]
                if row
                else self._conn.execute(
                    "SELECT 1 FROM session_runtime WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
                is None
            )
            stage = "completed" if complete else "started"
            self._append_fact(
                event_type=f"migration.{stage}",
                payload={"restore_runtime": restore_runtime},
                idempotency_key=f"migration:{stage}:{session_id}",
                recorded_at=_utc_now(),
            )
            return restore_runtime

    def has_incomplete_legacy_migration(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> bool:
        """Distinguish identity ownership from migration readiness."""
        with self._read_connection() as connection:
            session = self._session_row(session_id, connection)
            if session is not None:
                self._assert_identity(
                    session,
                    user_id=user_id,
                    channel=channel,
                )
            return self._migration_incomplete(connection, session_id)

    @staticmethod
    def _migration_incomplete(connection, session_id: str) -> bool:
        keys = {
            row[0]
            for row in connection.execute(
                "SELECT idempotency_key FROM event_log "
                "WHERE idempotency_key IN (?, ?)",
                (
                    f"migration:started:{session_id}",
                    f"migration:completed:{session_id}",
                ),
            )
        }
        return (
            f"migration:started:{session_id}" in keys
            and f"migration:completed:{session_id}" not in keys
        )

    def append_context(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        generation: int,
        message: dict[str, Any],
    ) -> bool:
        """Append model history without creating a display row or running a turn."""
        with self._transaction():
            session = self._session_row(session_id)
            if session is not None:
                self._assert_identity(
                    session, user_id=user_id, channel=channel
                )
            row = self._conn.execute(
                "SELECT state_json, context_generation FROM session_runtime "
                "WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if generation != (row["context_generation"] if row else 0):
                return False
            state = json.loads(row["state_json"]) if row else {}
            agent = state.setdefault("agent", {})
            if "state" not in agent and isinstance(agent.get("memory"), dict):
                from .utils import parse_legacy_memory_state

                msgs, summary = parse_legacy_memory_state(agent.pop("memory"))
                agent["state"] = {
                    "context": [msg.model_dump(mode="json") for msg in msgs],
                    "summary": summary,
                }
            context = agent.setdefault("state", {}).setdefault("context", [])
            if any(
                isinstance(m, dict) and m.get("id") == message["id"]
                for m in context
            ):
                return True
            context.append(message)
            # Track the writer that can commit an older snapshot. Read it
            # in this transaction, including turns without a live inbox.
            for (turn_id,) in self._conn.execute(
                "SELECT turn_id FROM transcript_turns "
                "WHERE session_id = ? AND status = 'running'",
                (session_id,),
            ):
                pending = state.setdefault("_context_appends", {})
                pending.setdefault(turn_id, []).append(message["id"])
            self.write_runtime_state(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                state=state,
            )
            return True

    @staticmethod
    def _merge_context(state: dict, previous: dict, pending: set[str]) -> dict:
        agent = state.get("agent", {})
        current = agent.get("state", {})
        context = current.get("context", [])
        pending.difference_update(
            m.get("id") for m in context if isinstance(m, dict)
        )
        if not pending:
            return state
        extra = [
            m
            for m in previous["agent"]["state"]["context"]
            if isinstance(m, dict) and m.get("id") in pending
        ]
        current = {**current, "context": [*context, *extra]}
        return {**state, "agent": {**agent, "state": current}}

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
        applied_context: tuple[str, ...] = (),
    ) -> tuple[int, bool]:
        """Persist one runtime snapshot and optionally start a new context."""
        timestamp = _utc_now()
        with self._transaction():
            self._conn.execute(
                "INSERT INTO transcript_sessions("
                "session_id, storage_id, user_id, channel) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(session_id) DO NOTHING",
                (session_id, self._storage_id, user_id, channel),
            )
            session = self._session_row(session_id)
            if session is None:
                raise RuntimeError("failed to create transcript session")
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            self._append_session_fact(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                recorded_at=timestamp,
            )
            existing = self._conn.execute(
                "SELECT context_generation, current_usage_json, state_json "
                "FROM session_runtime WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if existing is not None and legacy_import:
                revision = self._conn.execute(
                    "SELECT r.kind FROM current_context_revision c "
                    "JOIN context_revisions r ON r.session_id = c.session_id "
                    "AND r.revision_id = c.revision_id "
                    "WHERE c.session_id = ?",
                    (session_id,),
                ).fetchone()
                if revision is None or revision[0] != "migration_approximate":
                    return int(existing["context_generation"]), False
            if existing is not None and only_if_missing:
                if migration_anchor:
                    self._ensure_migration_anchor(
                        session_id=session_id,
                        state=json.loads(
                            self._conn.execute(
                                "SELECT state_json FROM session_runtime "
                                "WHERE session_id = ?",
                                (session_id,),
                            ).fetchone()[0],
                        ),
                        generation=int(existing["context_generation"]),
                        usage_json=existing["current_usage_json"],
                        created_at=timestamp,
                    )
                return int(existing["context_generation"]), False

            previous = json.loads(existing["state_json"]) if existing else {}
            appended = previous.get("_context_appends", {}).get(turn_id)
            if appended and not reset_context:
                # The live agent may already have compacted an applied
                # message. Only merge appends that missed its last step.
                state = self._merge_context(
                    state,
                    previous,
                    set(appended).difference(applied_context),
                )
            state_json = _canonical_json(state)
            generation = int(existing["context_generation"]) if existing else 0
            if context_generation is not None:
                generation = context_generation
            usage_json = existing["current_usage_json"] if existing else None
            if current_usage is not None or exact_current_usage:
                usage_json = (
                    _canonical_json(current_usage)
                    if current_usage is not None
                    else None
                )
            # A copied clear already carries its generation and usage.
            if reset_context and context_generation is None:
                generation += 1
                prior_usage = json.loads(usage_json) if usage_json else {}
                previous_context = prior_usage.get("context_usage") or {}
                usage_json = _canonical_json(
                    {
                        "usage": None,
                        "context_usage": {
                            "estimated_tokens": 0,
                            "max_input_length": int(
                                previous_context.get("max_input_length", 0)
                                or 0,
                            ),
                            "context_usage_ratio": 0,
                        },
                    },
                )
            self._conn.execute(
                "INSERT INTO session_runtime("
                "session_id, context_generation, state_json, "
                "current_usage_json, updated_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(session_id) DO UPDATE SET "
                "context_generation = excluded.context_generation, "
                "state_json = excluded.state_json, "
                "current_usage_json = excluded.current_usage_json, "
                "updated_at = excluded.updated_at",
                (
                    session_id,
                    generation,
                    state_json,
                    usage_json,
                    timestamp,
                ),
            )
            if migration_anchor and turn_id is None:
                latest = self._conn.execute(
                    "SELECT turn_id FROM transcript_turns "
                    "WHERE session_id = ? AND status != 'running' "
                    "ORDER BY turn_seq DESC LIMIT 1",
                    (session_id,),
                ).fetchone()
                turn_id = str(latest[0]) if latest else None
            revision_id = record_revision(
                self._conn,
                session_id=session_id,
                turn_id=turn_id,
                state=state,
                previous_state=previous,
                generation=generation,
                usage_json=usage_json,
                created_at=timestamp,
                kind=(
                    "migration_approximate"
                    if migration_approximate
                    else (
                        "migration_anchor"
                        if migration_anchor
                        else (
                            "clear"
                            if reset_context
                            else (
                                "turn_commit"
                                if turn_id is not None
                                else "snapshot"
                            )
                        )
                    )
                ),
            )
            reason = "turn_commit" if turn_id is not None else "snapshot"
            if reset_context:
                reason = "clear"
            elif migration_approximate:
                reason = "migration_approximate"
            elif migration_anchor:
                reason = "migration"
            self._append_fact(
                event_type="runtime.committed",
                payload={
                    "generation": generation,
                    "reason": reason,
                    "revision_id": revision_id,
                },
                idempotency_key=f"runtime:{revision_id}",
                recorded_at=timestamp,
                turn_id=turn_id,
            )
            if reset_provider is not None:
                self._append_fact(
                    event_type="provider.session_bound",
                    payload={
                        "provider": reset_provider,
                        "external_session_id": None,
                    },
                    idempotency_key=uuid4().hex,
                    recorded_at=timestamp,
                    turn_id=turn_id,
                )
            return generation, True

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
        """Replace a runtime snapshot while preserving its generation."""
        timestamp = _utc_now()
        usage_json = (
            _canonical_json(current_usage)
            if current_usage is not None
            else None
        )
        with self._transaction():
            self._conn.execute(
                "INSERT INTO transcript_sessions("
                "session_id, storage_id, user_id, channel) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(session_id) DO NOTHING",
                (session_id, self._storage_id, user_id, channel),
            )
            session = self._session_row(session_id)
            if session is None:
                raise RuntimeError("failed to create transcript session")
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            self._append_session_fact(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                recorded_at=timestamp,
            )
            self._conn.execute(
                "INSERT INTO session_runtime("
                "session_id, context_generation, state_json, "
                "current_usage_json, updated_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(session_id) DO UPDATE SET "
                "context_generation = excluded.context_generation, "
                "state_json = excluded.state_json, "
                "current_usage_json = excluded.current_usage_json, "
                "updated_at = excluded.updated_at",
                (
                    session_id,
                    context_generation,
                    _canonical_json(state),
                    (usage_json),
                    timestamp,
                ),
            )
            revision_id = record_revision(
                self._conn,
                session_id=session_id,
                turn_id=None,
                state=state,
                generation=context_generation,
                usage_json=usage_json,
                created_at=timestamp,
                kind="restore",
            )
            self._append_fact(
                event_type="runtime.committed",
                payload={
                    "generation": context_generation,
                    "reason": "restore",
                    "revision_id": revision_id,
                },
                idempotency_key=f"runtime:{revision_id}",
                recorded_at=timestamp,
            )

    def update_runtime_state(
        self,
        *,
        session_id: str,
        path: list[str],
        value: Any,
        delete: bool = False,
    ) -> None:
        """Update one nested value in an existing runtime snapshot."""
        with self._transaction():
            row = self._conn.execute(
                "SELECT state_json, context_generation, current_usage_json "
                "FROM session_runtime "
                "WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if row is None:
                raise KeyError(session_id)
            state = json.loads(row["state_json"])
            current = state
            for key in path[:-1]:
                child = current.get(key)
                if not isinstance(child, dict):
                    if delete:
                        return
                    child = {}
                    current[key] = child
                current = child
            if delete:
                current.pop(path[-1], None)
            else:
                current[path[-1]] = value
            state_json = _canonical_json(state)
            timestamp = _utc_now()
            self._conn.execute(
                "UPDATE session_runtime SET state_json = ?, updated_at = ? "
                "WHERE session_id = ?",
                (state_json, timestamp, session_id),
            )
            revision_id = record_revision(
                self._conn,
                session_id=session_id,
                turn_id=None,
                state=state,
                generation=int(row["context_generation"]),
                usage_json=row["current_usage_json"],
                created_at=timestamp,
                kind="state_update",
                previous_state=json.loads(row["state_json"]),
            )
            self._append_fact(
                event_type="runtime.committed",
                payload={
                    "generation": int(row["context_generation"]),
                    "reason": "state_update",
                    "revision_id": revision_id,
                },
                idempotency_key=f"runtime:{revision_id}",
                recorded_at=timestamp,
            )

    def set_current_usage(
        self,
        *,
        session_id: str,
        usage: dict[str, Any] | None,
        context_usage: dict[str, Any] | None,
    ) -> None:
        """Persist the current context projection independently of history."""
        payload = _canonical_json(
            {"usage": usage, "context_usage": context_usage},
        )
        with self._transaction():
            row = self._conn.execute(
                "SELECT state_json, context_generation "
                "FROM session_runtime WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if row is None:
                raise KeyError(session_id)
            timestamp = _utc_now()
            cursor = self._conn.execute(
                "UPDATE session_runtime SET current_usage_json = ?, "
                "updated_at = ? WHERE session_id = ?",
                (payload, timestamp, session_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(session_id)
            revision_id = record_revision(
                self._conn,
                session_id=session_id,
                turn_id=None,
                state=json.loads(row["state_json"]),
                generation=int(row["context_generation"]),
                usage_json=payload,
                created_at=timestamp,
                kind="usage_update",
            )
            self._append_fact(
                event_type="runtime.committed",
                payload={
                    "generation": int(row["context_generation"]),
                    "reason": "usage_update",
                    "revision_id": revision_id,
                },
                idempotency_key=f"runtime:{revision_id}",
                recorded_at=timestamp,
            )

    def export_database(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> bytes:
        """Return a consistent database snapshot without running turns."""
        with tempfile.TemporaryDirectory() as directory:
            snapshot_path = Path(directory) / "session.db"
            snapshot = sqlite3.connect(str(snapshot_path))
            snapshot.row_factory = sqlite3.Row
            snapshot.execute("PRAGMA foreign_keys=ON")
            try:
                with self._lock:
                    session = self._session_row(session_id)
                    if session is None:
                        raise KeyError(session_id)
                    self._assert_identity(
                        session,
                        user_id=user_id,
                        channel=channel,
                        storage_id=self._storage_id,
                    )
                    self._conn.backup(snapshot)
                running_turn_ids = [
                    row[0]
                    for row in snapshot.execute(
                        "SELECT turn_id FROM transcript_turns "
                        "WHERE session_id = ? AND status = 'running'",
                        (session_id,),
                    )
                ]
                with snapshot:
                    snapshot.execute(
                        "DELETE FROM transcript_turns "
                        "WHERE session_id = ? AND status = 'running'",
                        (session_id,),
                    )
                    snapshot.execute(
                        "UPDATE transcript_sessions SET next_turn_seq = "
                        "COALESCE((SELECT MAX(turn_seq) + 1 "
                        "FROM transcript_turns WHERE session_id = ?), 1) "
                        "WHERE session_id = ?",
                        (session_id, session_id),
                    )
                integrity = snapshot.execute(
                    "PRAGMA integrity_check",
                ).fetchone()
                if integrity is None or integrity[0] != "ok":
                    raise sqlite3.DatabaseError(
                        "checkpoint database integrity check failed",
                    )
            finally:
                snapshot.close()
            events = ConversationEventStore(snapshot_path)
            try:
                for turn_id in running_turn_ids:
                    events.append(
                        EventDraft(
                            event_type="turn.excluded",
                            payload={},
                            turn_id=turn_id,
                            idempotency_key=f"checkpoint:exclude:{turn_id}",
                        ),
                    )
            finally:
                events.close()
            return snapshot_path.read_bytes()

    def restore_database(
        self,
        blob: bytes,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> None:
        """Restore a database snapshot and retain active command turns."""
        with tempfile.TemporaryDirectory() as directory:
            snapshot_path = Path(directory) / "session.db"
            snapshot_path.write_bytes(blob)
            source = sqlite3.connect(str(snapshot_path))
            source.row_factory = sqlite3.Row
            source.execute("PRAGMA query_only=ON")
            try:
                validate_database(source)
                integrity = source.execute(
                    "PRAGMA integrity_check",
                ).fetchone()
                if integrity is None or integrity[0] != "ok":
                    raise sqlite3.DatabaseError(
                        "checkpoint database integrity check failed",
                    )
                session = self._session_row(session_id, source)
                if session is None:
                    raise KeyError(session_id)
                self._assert_identity(
                    session,
                    user_id=user_id,
                    channel=channel,
                    storage_id=self._storage_id,
                )
                with self._lock:
                    running_turns = self._conn.execute(
                        "SELECT session_id, turn_seq, turn_id, status, "
                        "error_json, replaces_turn_id, created_at, "
                        "finished_at FROM transcript_turns "
                        "WHERE session_id = ? AND status = 'running'",
                        (session_id,),
                    ).fetchall()
                    restored = TranscriptStore(
                        snapshot_path,
                        storage_id=self._storage_id,
                    )
                    try:
                        for turn in running_turns:
                            restored._fork_copy_turn(
                                self._conn,
                                turn,
                                source_session_id=session_id,
                                target_session_id=session_id,
                                target_user_id=user_id,
                                target_channel=channel,
                                native_context=True,
                                keep_clears=False,
                                restore_active=True,
                            )
                        restored._conn.backup(self._conn)
                    finally:
                        restored.close()
            finally:
                source.close()

    def clone_completed_session_from(
        self,
        *,
        source_path: Path,
        source_session_id: str,
        target_session_id: str,
        target_user_id: str,
        target_channel: str,
    ) -> bool:
        """Clone persisted chat history and agent context into this store."""
        if self._session_row(target_session_id) is not None:
            raise ValueError("target transcript session already exists")

        source = sqlite3.connect(
            sqlite_uri(source_path.resolve(), "ro"),
            uri=True,
        )
        source.row_factory = sqlite3.Row
        try:
            source.execute("BEGIN")
            if self._session_row(source_session_id, source) is None:
                return False
            with self._transaction():
                self._conn.execute(
                    "INSERT INTO transcript_sessions("
                    "session_id, storage_id, user_id, channel) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        target_session_id,
                        self._storage_id,
                        target_user_id,
                        target_channel,
                    ),
                )
                self._append_session_fact(
                    session_id=target_session_id,
                    user_id=target_user_id,
                    channel=target_channel,
                    recorded_at=_utc_now(),
                )
            turns = source.execute(
                "SELECT * FROM transcript_turns WHERE session_id = ? "
                "AND status != 'running' ORDER BY turn_seq",
                (source_session_id,),
            ).fetchall()
            last_seq = source.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM event_log",
            ).fetchone()[0]
            # Clears go first: the runtime written below already follows them.
            self._fork_copy_turns(
                source,
                turns,
                last_seq,
                source_session_id=source_session_id,
                target_session_id=target_session_id,
                target_user_id=target_user_id,
                target_channel=target_channel,
                agent_only=True,
            )
            runtime = source.execute(
                "SELECT * FROM session_runtime WHERE session_id = ?",
                (source_session_id,),
            ).fetchone()
            if runtime is not None:
                state = json.loads(runtime["state_json"])
                self.write_runtime_state(
                    session_id=target_session_id,
                    user_id=target_user_id,
                    channel=target_channel,
                    state=self._fork_runtime_state(
                        {"agent": state["agent"]} if "agent" in state else {},
                        source_session_id=source_session_id,
                        target_session_id=target_session_id,
                    ),
                    context_generation=int(runtime["context_generation"]),
                    current_usage=(
                        json.loads(runtime["current_usage_json"])
                        if runtime["current_usage_json"]
                        else None
                    ),
                    exact_current_usage=True,
                )
            from ...agents.context.scroll.history import HistoryStore

            history = HistoryStore(self._path)
            history.close()
            self._fork_copy_recall_events(
                source,
                source_session_id=source_session_id,
                target_session_id=target_session_id,
                through_event_seq=last_seq,
            )
            self.rebuild_projections()
            return True
        finally:
            source.close()

    @staticmethod
    def _fork_history_session_id(
        value: str,
        *,
        source_session_id: str,
        target_session_id: str,
    ) -> str:
        """Retarget one Scroll history identity without changing generation."""
        if value == source_session_id:
            return target_session_id
        prefix = f"{source_session_id}\x1fcontext:"
        if value.startswith(prefix):
            return f"{target_session_id}{value[len(source_session_id):]}"
        return value

    @classmethod
    def _fork_runtime_state(
        cls,
        state: dict[str, Any],
        *,
        source_session_id: str,
        target_session_id: str,
    ) -> dict[str, Any]:
        """Retarget the session identity embedded in Scroll bookkeeping."""
        copied = json.loads(_canonical_json(state))
        agent = copied.get("agent")
        if not isinstance(agent, dict):
            return copied
        scroll = agent.get("scroll")
        if not isinstance(scroll, dict):
            return copied
        index = scroll.get("index")
        if isinstance(index, dict) and isinstance(
            index.get("session_id"),
            str,
        ):
            index["session_id"] = cls._fork_history_session_id(
                index["session_id"],
                source_session_id=source_session_id,
                target_session_id=target_session_id,
            )
        return copied

    def _fork_copy_revision(
        self,
        source: sqlite3.Connection,
        revision: sqlite3.Row,
        *,
        source_session_id: str,
        target_session_id: str,
        target_user_id: str,
        target_channel: str,
        turn_id: str | None = None,
        agent_only: bool = False,
    ) -> None:
        """Write one source revision to the copy, a clear still as a clear."""
        state = read_revision_state(
            source,
            session_id=source_session_id,
            revision_id=str(revision["revision_id"]),
        )
        if agent_only:
            state = {"agent": state["agent"]} if "agent" in state else {}
        usage_json = revision["current_usage_json"]
        self.write_runtime_state(
            session_id=target_session_id,
            user_id=target_user_id,
            channel=target_channel,
            state=self._fork_runtime_state(
                state,
                source_session_id=source_session_id,
                target_session_id=target_session_id,
            ),
            current_usage=(json.loads(usage_json) if usage_json else None),
            turn_id=turn_id,
            context_generation=int(revision["context_generation"]),
            exact_current_usage=True,
            # Earlier turns stay out of the copy's context as well.
            reset_context=revision["kind"] == "clear",
        )

    def _fork_copy_turn(
        self,
        source: sqlite3.Connection,
        turn: sqlite3.Row,
        *,
        source_session_id: str,
        target_session_id: str,
        target_user_id: str,
        target_channel: str,
        native_context: bool = False,
        keep_clears: bool = True,
        keep_origin: bool = False,
        agent_only: bool = False,
        restore_active: bool = False,
    ) -> None:
        """Copy one materialized turn as new append-only target facts."""
        source_turn_id = str(turn["turn_id"])
        # A copy of the whole chat takes no native fact along. It names who
        # answered an older turn itself, by the rule that every reader uses.
        # A copy up to a turn leaves the thread behind as well. An older chat
        # is recognised by turns that name no Harness, so such a copy says
        # who answered in a field of its own.
        origin = source.execute(
            f"SELECT json_extract(e.payload_json,'$.harness'), {TURN_ORIGIN} "
            "FROM event_log e JOIN transcript_turns t "
            "ON t.session_id=? AND t.turn_id=e.turn_id "
            "WHERE e.turn_id=? AND e.event_type='turn.started' "
            "ORDER BY e.seq DESC LIMIT 1",
            (source_session_id, source_turn_id),
        ).fetchone()
        harness, inferred = origin or (None, None)
        if agent_only:
            harness = inferred
        recorded_start = self._conn.execute(
            "SELECT 1 FROM event_log WHERE idempotency_key = ?",
            (f"turn:{source_turn_id}:started",),
        ).fetchone()
        self.start_turn(
            session_id=target_session_id,
            user_id=target_user_id,
            channel=target_channel,
            turn_id=source_turn_id,
            harness=harness,
            origin=inferred if keep_origin and not harness else None,
            replaces_turn_id=turn["replaces_turn_id"],
            replaces_from_ordinal=(
                replacement_ordinal(source, source_turn_id)
                if turn["replaces_turn_id"] is not None
                else 0
            ),
            created_at=str(turn["created_at"]),
        )
        if restore_active and recorded_start:
            with self._transaction():
                restored_turn = self._conn.execute(
                    "SELECT turn_seq FROM transcript_turns "
                    "WHERE session_id = ? AND turn_id = ?",
                    (target_session_id, source_turn_id),
                ).fetchone()
                self._append_fact(
                    event_type="turn.started",
                    payload={
                        "created_at": str(turn["created_at"]),
                        "replaces_turn_id": turn["replaces_turn_id"],
                        "turn_seq": restored_turn[0],
                        **({"harness": harness} if harness else {}),
                    },
                    idempotency_key=f"restore:turn:{uuid4().hex}",
                    recorded_at=_utc_now(),
                    turn_id=source_turn_id,
                )
        messages = source.execute(
            "SELECT payload_json FROM event_log "
            "WHERE event_type = 'message.committed' AND turn_id = ? "
            "ORDER BY seq",
            (source_turn_id,),
        ).fetchall()
        for event in messages:
            row = json.loads(event["payload_json"])
            envelope = json.loads(
                source.execute(
                    "SELECT payload FROM content_objects "
                    "WHERE content_hash = ?",
                    (row["envelope_ref"],),
                ).fetchone()[0],
            )
            envelope["content"] = [
                json.loads(
                    source.execute(
                        "SELECT payload FROM content_objects "
                        "WHERE content_hash = ?",
                        (ref,),
                    ).fetchone()[0],
                )
                for ref in row["block_refs"]
            ]
            message = Message.model_validate(envelope)
            if message.metadata is not None:
                message.metadata.pop(TURN_USAGE_META_KEY, None)
            self.upsert_message(
                session_id=target_session_id,
                turn_id=source_turn_id,
                message=message,
                ordinal=int(row["ordinal"]),
                created_at=str(row["created_at"]),
                finished_at=row["finished_at"],
                force_event=restore_active,
            )

        revision = source.execute(
            "SELECT r.revision_id, r.context_generation, r.kind, "
            "COALESCE(u.usage_json, r.current_usage_json) "
            "AS current_usage_json "
            "FROM turn_context_revision t "
            "JOIN context_revisions r ON r.session_id = t.session_id "
            "AND r.revision_id = t.revision_id "
            "LEFT JOIN projection_turn_usage u "
            "ON u.session_id = t.session_id AND u.turn_id = t.turn_id "
            "WHERE t.session_id = ? AND t.turn_id = ?",
            (source_session_id, source_turn_id),
        ).fetchone()
        # A clear decides which turns the copy shows. It is copied even where
        # the built-in agent's context is left behind, unless the copy takes
        # nothing of that agent's runtime along.
        if revision is not None and (
            not native_context or (keep_clears and revision["kind"] == "clear")
        ):
            self._fork_copy_revision(
                source,
                revision,
                source_session_id=source_session_id,
                target_session_id=target_session_id,
                target_user_id=target_user_id,
                target_channel=target_channel,
                turn_id=source_turn_id,
                agent_only=agent_only,
            )

        # The copy keeps that a turn was sent: it may have had effects. The
        # thread it went to stays with the source. Of a command, the copy
        # keeps whether it takes part in the handoff: one that reached a
        # thread does, and is copied as a turn like any other. A turn that
        # reached no model is unread in the copy as well. It also keeps that
        # a turn was prepared for sending, so one that ended before it was
        # sent still says so.
        select = "SELECT payload_json FROM event_log WHERE idempotency_key = ?"
        for phase, kept in (
            ("prepared", None),
            ("dispatch", ("harness", "managed_command")),
            ("unread", None),
        ):
            key = (delivery_key(source_turn_id, phase),)
            fact = source.execute(select, key).fetchone()
            # An active turn that is restored may already have the fact.
            if fact is None or self._conn.execute(select, key).fetchone():
                continue
            data = json.loads(fact["payload_json"])
            if phase == "prepared":
                # Only the start of a turn records this fact, so it is
                # copied as it is. The caller may hold no transaction.
                with self._transaction():
                    self._append_fact(
                        event_type="harness.prepared",
                        idempotency_key=key[0],
                        recorded_at=str(turn["created_at"]),
                        turn_id=source_turn_id,
                        payload=data,
                    )
                continue
            if kept:
                data = {name: data[name] for name in kept if name in data}
            if (
                data.get("managed_command")
                and turn["status"] == "completed"
                and source.execute(
                    "SELECT 1 FROM event_log WHERE turn_id = ? AND event_type "
                    "IN ('provider.session_bound', 'provider.turn_boundary')",
                    (source_turn_id,),
                ).fetchone()
            ):
                del data["managed_command"]
            self.record_delivery(
                session_id=target_session_id,
                turn_id=source_turn_id,
                phase=phase,
                data=data,
            )

        if turn["status"] != "running":
            error = (
                json.loads(turn["error_json"]) if turn["error_json"] else None
            )
            self.finish_turn(
                session_id=target_session_id,
                turn_id=source_turn_id,
                status=cast(TurnStatus, str(turn["status"])),
                error=error,
                finished_at=turn["finished_at"],
            )
        usage = source.execute(
            "SELECT usage_json FROM projection_turn_usage "
            "WHERE session_id = ? AND turn_id = ?",
            (source_session_id, source_turn_id),
        ).fetchone()
        if usage is not None:
            snapshot = json.loads(usage["usage_json"])
            self.attach_turn_usage(
                session_id=target_session_id,
                turn_id=source_turn_id,
                usage=snapshot.get("usage"),
                context_usage=snapshot.get("context_usage"),
            )

    def _fork_copy_turns(
        self,
        source: sqlite3.Connection,
        turns: list[sqlite3.Row],
        through_seq: int | None,
        *,
        native_context: bool = False,
        keep_clears: bool = True,
        keep_origin: bool = False,
        **copy: Any,
    ) -> None:
        """Copy turns and, between them, the clears that none of them saved."""
        # A clear hides the turns started before it. Every one up to
        # ``through_seq`` is kept, between the same turns. One that a copied
        # turn ended with is written together with that turn.
        clears = source.execute(
            "SELECT e.seq, r.revision_id, r.kind, r.context_generation, "
            "r.current_usage_json FROM event_log e "
            "JOIN context_revisions r ON r.session_id = ? AND "
            "r.revision_id = json_extract(e.payload_json, '$.revision_id') "
            "WHERE e.event_type = 'runtime.committed' "
            "AND json_extract(e.payload_json, '$.reason') = 'clear' "
            "AND e.seq <= ? AND NOT EXISTS ("
            "SELECT 1 FROM turn_context_revision b "
            "WHERE b.session_id = r.session_id "
            "AND b.revision_id = r.revision_id "
            "AND b.turn_id IN (SELECT value FROM json_each(?))) "
            "ORDER BY e.seq",
            (
                copy["source_session_id"],
                through_seq,
                json.dumps([turn["turn_id"] for turn in turns]),
            ),
        ).fetchall()
        if not keep_clears:
            clears = []
        started = dict(
            source.execute(
                "SELECT turn_id, MAX(seq) FROM event_log "
                "WHERE event_type = 'turn.started' GROUP BY turn_id",
            ).fetchall(),
        )
        for turn in turns:
            while clears and clears[0]["seq"] < started[turn["turn_id"]]:
                self._fork_copy_revision(source, clears.pop(0), **copy)
            self._fork_copy_turn(
                source,
                turn,
                native_context=native_context,
                keep_clears=keep_clears,
                keep_origin=keep_origin,
                **copy,
            )
        for clear in clears:
            self._fork_copy_revision(source, clear, **copy)

    def _fork_copy_recall_events(
        self,
        source: sqlite3.Connection,
        *,
        source_session_id: str,
        target_session_id: str,
        through_event_seq: int,
        next_legacy_source_seq: int | None = None,
    ) -> None:
        """Copy Recall facts visible at the selected runtime boundary."""
        recall_events = source.execute(
            "SELECT event_type, payload_json, recorded_at "
            "FROM event_log WHERE seq <= ? AND event_type IN "
            "('recall.entry_committed', 'recall.entries_purged') "
            "ORDER BY seq",
            (through_event_seq,),
        ).fetchall()
        candidates = {
            int(json.loads(event["payload_json"])["source_seq"])
            for event in recall_events
            if event["event_type"] == "recall.entry_committed"
        }
        purged = set()
        for event in source.execute(
            "SELECT payload_json FROM event_log WHERE seq > ? "
            "AND event_type = 'recall.entries_purged' ORDER BY seq",
            (through_event_seq,),
        ):
            payload = json.loads(event[0])
            obj = source.execute(
                "SELECT payload FROM content_objects WHERE content_hash = ?",
                (payload["purge_ref"],),
            ).fetchone()
            if obj is None:
                raise ValueError("fork recall purge object is missing")
            purge = json.loads(bytes(obj[0]).decode())
            purged.update(candidates.intersection(purge["seqs"]))
        with self._transaction():
            for event in recall_events:
                payload = json.loads(event["payload_json"])
                if (
                    event["event_type"] == "recall.entry_committed"
                    and int(payload["source_seq"]) in purged
                ):
                    continue
                if (
                    next_legacy_source_seq is not None
                    and event["event_type"] == "recall.entry_committed"
                    and int(payload.get("source_seq") or 0)
                    >= next_legacy_source_seq
                ):
                    continue
                ref_key = (
                    "entry_ref"
                    if event["event_type"] == "recall.entry_committed"
                    else "purge_ref"
                )
                source_object = source.execute(
                    "SELECT codec, payload FROM content_objects "
                    "WHERE content_hash = ?",
                    (payload[ref_key],),
                ).fetchone()
                if source_object is None:
                    raise ValueError("fork recall object is missing")
                value = json.loads(bytes(source_object["payload"]).decode())
                if ref_key == "entry_ref":
                    history_session_id = self._fork_history_session_id(
                        str(payload["history_session_id"]),
                        source_session_id=source_session_id,
                        target_session_id=target_session_id,
                    )
                    payload["history_session_id"] = history_session_id
                    value["session_id"] = history_session_id
                    metadata = json.loads(value.get("metadata") or "{}")
                    conflict = metadata.get("recall_conflict")
                    if conflict:
                        for identity in conflict["identities"]:
                            identity[
                                "session_id"
                            ] = self._fork_history_session_id(
                                identity["session_id"],
                                source_session_id=source_session_id,
                                target_session_id=target_session_id,
                            )
                        value["metadata"] = _canonical_json(metadata)
                target_ref = self._write_fact_object(
                    codec=str(source_object["codec"]),
                    value=value,
                )
                payload[ref_key] = target_ref
                key = (
                    f"recall:{payload['history_session_id']}:"
                    f"{payload['source_seq']}:{target_ref}"
                    if ref_key == "entry_ref"
                    else f"recall:purge:{target_ref}"
                )
                self._append_fact(
                    event_type=str(event["event_type"]),
                    payload=payload,
                    idempotency_key=key,
                    recorded_at=str(event["recorded_at"]),
                )

    def fork_completed_turn_from(
        self,
        *,
        source_path: Path,
        source_session_id: str,
        source_chat_id: str,
        turn_id: str,
        target_session_id: str,
        target_user_id: str,
        target_channel: str,
        native_context: bool = False,
        keeps_runtime: bool = False,
    ) -> int:
        """Rebuild an independent conversation through a settled turn."""
        if (
            self._conn.execute(
                "SELECT 1 FROM transcript_sessions LIMIT 1",
            ).fetchone()
            is not None
        ):
            raise ValueError("target transcript session already exists")

        uri = sqlite_uri(source_path.resolve(), "ro")
        source = sqlite3.connect(uri, uri=True)
        source.row_factory = sqlite3.Row
        source.execute("PRAGMA query_only=ON")
        source.execute("BEGIN")
        try:
            source_session = source.execute(
                "SELECT storage_id FROM transcript_sessions "
                "WHERE session_id = ?",
                (source_session_id,),
            ).fetchone()
            if source_session is None:
                raise KeyError("source transcript session not found")
            boundary = source.execute(
                "SELECT turn_seq, status FROM transcript_turns "
                "WHERE session_id = ? AND turn_id = ?",
                (source_session_id, turn_id),
            ).fetchone()
            if boundary is None:
                raise KeyError("fork turn not found")
            if boundary["status"] not in ("completed", "cancelled"):
                raise ValueError("fork turn must be settled")
            # A provider fork takes the built-in agent's runtime along only
            # from a chat that keeps it next to the Harness's thread.
            runtime = keeps_runtime or not native_context
            consistent = runtime and can_fork_at_turn(
                source,
                source_session_id,
                turn_id,
            )
            if not native_context and not consistent:
                raise ValueError("fork turn has no consistent runtime")
            turn_seq = int(boundary["turn_seq"])
            boundary_event = None
            # In such a chat a Harness turn commits the runtime too. Its copy
            # lets the new chat return to the built-in agent.
            if consistent:
                boundary_revision = source.execute(
                    "SELECT r.revision_id FROM turn_context_revision t "
                    "JOIN context_revisions r "
                    "ON r.session_id = t.session_id "
                    "AND r.revision_id = t.revision_id "
                    "WHERE t.session_id = ? AND t.turn_id = ?",
                    (source_session_id, turn_id),
                ).fetchone()
                if boundary_revision is None:
                    raise ValueError("fork turn has no committed runtime")
                boundary_event = source.execute(
                    "SELECT seq FROM event_log "
                    "WHERE event_type = 'runtime.committed' "
                    "AND json_extract(payload_json, '$.revision_id') = ? "
                    "ORDER BY seq DESC LIMIT 1",
                    (boundary_revision["revision_id"],),
                ).fetchone()
                if boundary_event is None:
                    raise ValueError("fork runtime event is missing")
            next_legacy_source_seq = None
            if turn_id.startswith("legacy:"):
                next_legacy = source.execute(
                    "SELECT turn_id FROM transcript_turns "
                    "WHERE session_id = ? AND turn_seq > ? "
                    "AND turn_id LIKE 'legacy:%' "
                    "ORDER BY turn_seq LIMIT 1",
                    (source_session_id, turn_seq),
                ).fetchone()
                if next_legacy is not None:
                    next_row = source.execute(
                        "SELECT MIN(json_extract(payload_json, "
                        "'$.source_seq')) FROM event_log "
                        "WHERE event_type = 'recall.entry_committed' "
                        "AND turn_id = ?",
                        (next_legacy["turn_id"],),
                    ).fetchone()
                    if next_row[0] is not None:
                        next_legacy_source_seq = int(next_row[0])

            with self._transaction():
                timestamp = _utc_now()
                self._conn.execute(
                    "INSERT INTO transcript_sessions("
                    "session_id, storage_id, user_id, channel) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        target_session_id,
                        self._storage_id,
                        target_user_id,
                        target_channel,
                    ),
                )
                self._append_session_fact(
                    session_id=target_session_id,
                    user_id=target_user_id,
                    channel=target_channel,
                    recorded_at=timestamp,
                )
                self._append_fact(
                    event_type="session.forked",
                    payload={
                        "source_chat_id": source_chat_id,
                        "source_session_id": source_session_id,
                        "source_storage_id": str(source_session["storage_id"]),
                        "turn_id": turn_id,
                        "turn_seq": turn_seq,
                    },
                    idempotency_key="session:forked",
                    recorded_at=timestamp,
                    turn_id=turn_id,
                )

            from ...agents.context.scroll.history import HistoryStore

            history = HistoryStore(self._path)
            history.close()

            turns = source.execute(
                "SELECT * FROM transcript_turns WHERE session_id = ? "
                "AND turn_seq <= ? ORDER BY turn_seq",
                (source_session_id, turn_seq),
            ).fetchall()
            if any(row["status"] == "running" for row in turns):
                raise ValueError("fork history contains a running turn")

            # Clears count up to the end of the fork turn.
            ended = source.execute(
                "SELECT MAX(seq) FROM event_log WHERE turn_id = ? "
                "AND event_type IN ('turn.completed', 'turn.cancelled')",
                (turn_id,),
            ).fetchone()[0]
            self._fork_copy_turns(
                source,
                turns,
                ended,
                source_session_id=source_session_id,
                target_session_id=target_session_id,
                target_user_id=target_user_id,
                target_channel=target_channel,
                native_context=boundary_event is None,
                keep_clears=runtime,
                # Only a chat that a user opened in the Console tells who
                # answered each of its turns.
                keep_origin=keeps_runtime,
            )

            threads = set()
            for turn in turns:
                anchor = source.execute(
                    "SELECT payload_json FROM event_log WHERE "
                    "event_type = 'provider.turn_boundary' AND turn_id = ? "
                    "ORDER BY seq DESC LIMIT 1",
                    (turn["turn_id"],),
                ).fetchone()
                if anchor is not None:
                    data = json.loads(anchor["payload_json"])
                    self.record_provider_fact(
                        session_id=target_session_id,
                        kind="turn_boundary",
                        turn_id=str(turn["turn_id"]),
                        data=data,
                    )
                    threads.add(
                        (
                            data.get("provider"),
                            data.get("external_session_id"),
                        ),
                    )
            # What tells the account of a thread may stay behind: a later
            # turn, or the binding of the source itself. The boundaries are
            # copied as they are, so the account is kept beside them.
            for harness, thread_id in threads:
                account = read_thread_account(source, harness, thread_id)
                if account:
                    self.record_provider_fact(
                        session_id=target_session_id,
                        kind="thread_account",
                        data={
                            "provider": harness,
                            "external_session_id": thread_id,
                            "namespace": account,
                        },
                    )

            if boundary_event is not None:
                self._fork_copy_recall_events(
                    source,
                    source_session_id=source_session_id,
                    target_session_id=target_session_id,
                    through_event_seq=int(boundary_event["seq"]),
                    next_legacy_source_seq=next_legacy_source_seq,
                )

            self.rebuild_projections()
            return turn_seq
        finally:
            source.close()

    def recent_text_by_prefix(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        prefix: str,
        limit: int,
    ) -> list[tuple[str, str, str]]:
        """Read matching public text without paging through unrelated tools."""
        with self._read_connection() as connection:
            connection.execute("BEGIN")
            session = self._session_row(session_id, connection)
            if session is None:
                return []
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            rows = connection.execute(
                "SELECT m.message_id, m.role, "
                "json_extract(b.payload_json, '$.text') "
                "FROM transcript_turns t JOIN transcript_messages m "
                "ON m.session_id=t.session_id AND m.turn_id=t.turn_id "
                "JOIN transcript_blocks b ON b.session_id=m.session_id "
                "AND b.message_id=m.message_id "
                "WHERE t.session_id=? AND m.superseded_at IS NULL "
                "AND m.role IN ('user','assistant') AND b.kind='text' "
                "AND substr(m.message_id, 1, length(?)) = ? "
                "ORDER BY t.turn_seq DESC, m.ordinal DESC, b.ordinal DESC "
                "LIMIT ?",
                (session_id, prefix, prefix, limit),
            )
            return [(ident, role, text) for ident, role, text in rows][::-1]

    def message_payloads(
        self,
        *,
        session_id: str,
        start_date: str,
        end_date: str,
    ) -> list[dict[str, Any]]:
        """Return visible persisted messages within an inclusive date range."""
        with self._read_connection() as connection:
            rows = connection.execute(
                "SELECT payload_json, created_at "
                "FROM transcript_message_payloads WHERE session_id = ? "
                "AND superseded_at IS NULL "
                "AND substr(created_at, 1, 10) BETWEEN ? AND ? "
                "ORDER BY created_at, ordinal",
                (session_id, start_date, end_date),
            ).fetchall()
        messages: list[dict[str, Any]] = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            if not isinstance(payload, dict):
                continue
            if not payload.get("created_at") and not payload.get("timestamp"):
                payload["created_at"] = row["created_at"]
            messages.append(payload)
        return messages

    def recover_running_turns(self) -> int:
        """Cancel turns left running by a previous process."""
        with self._lock:
            orphans = self._conn.execute(
                "SELECT session_id, turn_id FROM transcript_turns "
                "WHERE status = 'running' ORDER BY turn_seq",
            ).fetchall()
            if not orphans:
                return 0
            with self._transaction():
                timestamp = _utc_now()
                cursor = self._conn.execute(
                    "UPDATE transcript_turns SET status = 'cancelled', "
                    "finished_at = COALESCE(finished_at, ?) "
                    "WHERE status = 'running'",
                    (timestamp,),
                )
                for orphan in orphans:
                    turn_id = str(orphan["turn_id"])
                    self._append_fact(
                        event_type="turn.cancelled",
                        payload={
                            "error": None,
                            "finished_at": timestamp,
                            "status": "cancelled",
                        },
                        idempotency_key=f"turn:{turn_id}:terminal",
                        recorded_at=timestamp,
                        turn_id=turn_id,
                    )
                for orphan in orphans:
                    commit_turn_revision(
                        self._conn,
                        session_id=str(orphan["session_id"]),
                        turn_id=str(orphan["turn_id"]),
                    )
                return cursor.rowcount

    def rebuild_projections(self) -> None:
        """Recreate UI and runtime projections from append-only facts."""
        with self._transaction():
            rebuild_projections(self._conn)

    def import_legacy_messages(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        messages: list[Message],
    ) -> bool:
        """Atomically seed an empty transcript from legacy display history."""
        if not messages:
            return False
        turns: list[list[Message]] = []
        for message in messages:
            if not turns or _enum_value(message.role) == "user":
                turns.append([])
            turns[-1].append(message)

        now = _utc_now()
        with self._transaction():
            session = self._session_row(session_id)
            if session is not None:
                self._assert_identity(
                    session,
                    user_id=user_id,
                    channel=channel,
                    storage_id=self._storage_id,
                )
                existing_turn = self._conn.execute(
                    "SELECT 1 FROM transcript_turns WHERE session_id = ? "
                    "LIMIT 1",
                    (session_id,),
                ).fetchone()
                if existing_turn is not None:
                    return False
                self._conn.execute(
                    "UPDATE transcript_sessions SET next_turn_seq = ? "
                    "WHERE session_id = ?",
                    (len(turns) + 1, session_id),
                )
            else:
                self._conn.execute(
                    "INSERT INTO transcript_sessions("
                    "session_id, storage_id, user_id, channel, "
                    "next_turn_seq) VALUES (?, ?, ?, ?, ?)",
                    (
                        session_id,
                        self._storage_id,
                        user_id,
                        channel,
                        len(turns) + 1,
                    ),
                )
            self._append_session_fact(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                recorded_at=now,
            )
            for turn_seq, turn_messages in enumerate(turns, start=1):
                first_metadata = turn_messages[0].metadata or {}
                last_metadata = turn_messages[-1].metadata or {}
                created_at = str(first_metadata.get("timestamp") or now)
                finished_at = str(
                    last_metadata.get("finished_at")
                    or last_metadata.get("timestamp")
                    or created_at,
                )
                turn_id = f"legacy:{turn_seq}"
                self._conn.execute(
                    "INSERT INTO transcript_turns("
                    "session_id, turn_seq, turn_id, status, created_at, "
                    "finished_at) VALUES (?, ?, ?, 'completed', ?, ?)",
                    (
                        session_id,
                        turn_seq,
                        turn_id,
                        created_at,
                        finished_at,
                    ),
                )
                self._append_fact(
                    event_type="turn.started",
                    payload={
                        "created_at": created_at,
                        "replaces_turn_id": None,
                        "turn_seq": turn_seq,
                    },
                    idempotency_key=f"turn:{turn_id}:started",
                    recorded_at=created_at,
                    turn_id=turn_id,
                )
                for ordinal, message in enumerate(turn_messages):
                    metadata = message.metadata or {}
                    self._conn.execute(
                        "INSERT INTO transcript_messages("
                        "session_id, turn_id, message_id, ordinal, role, "
                        "envelope_json, created_at, client_message_id, "
                        "finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            session_id,
                            turn_id,
                            message.id,
                            ordinal,
                            _enum_value(message.role),
                            message_envelope(message),
                            str(metadata.get("timestamp") or created_at),
                            self._client_message_id(message),
                            metadata.get("finished_at"),
                        ),
                    )
                    blocks = message.model_dump(mode="json")["content"]
                    write_message_blocks(
                        self._conn,
                        session_id=session_id,
                        message_id=message.id,
                        content=blocks,
                    )
                    envelope_ref = self._write_fact_object(
                        codec="message-envelope-v1",
                        value=json.loads(message_envelope(message)),
                    )
                    block_refs = []
                    for block in blocks:
                        content_ref = self._write_fact_object(
                            codec="message-block-v1",
                            value=block,
                        )
                        block_refs.append(content_ref)
                    snapshot_hash = hashlib.sha256(
                        _canonical_json(
                            {
                                "blocks": block_refs,
                                "envelope": envelope_ref,
                                "finished_at": metadata.get("finished_at"),
                                "ordinal": ordinal,
                            },
                        ).encode("utf-8"),
                    ).hexdigest()
                    self._append_fact(
                        event_type="message.committed",
                        payload={
                            "block_refs": block_refs,
                            "client_message_id": self._client_message_id(
                                message,
                            ),
                            "created_at": str(
                                metadata.get("timestamp") or created_at,
                            ),
                            "envelope_ref": envelope_ref,
                            "finished_at": metadata.get("finished_at"),
                            "ordinal": ordinal,
                            "role": _enum_value(message.role),
                        },
                        idempotency_key=(
                            f"message:{message.id}:{snapshot_hash}"
                        ),
                        recorded_at=created_at,
                        turn_id=turn_id,
                        message_id=message.id,
                    )
                self._append_fact(
                    event_type="turn.completed",
                    payload={
                        "error": None,
                        "finished_at": finished_at,
                        "status": "completed",
                    },
                    idempotency_key=f"turn:{turn_id}:terminal",
                    recorded_at=finished_at,
                    turn_id=turn_id,
                )
            self._append_fact(
                event_type="migration.json_imported",
                payload={"message_count": len(messages)},
                idempotency_key="migration:json",
                recorded_at=now,
            )
        return True

    def start_turn(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str,
        replaces_turn_id: str | None = None,
        replaces_from_ordinal: int = 0,
        harness: str | None = None,
        origin: str | None = None,
        created_at: str | None = None,
        claim_delivery: bool = False,
    ) -> None:
        """Create a running turn if it does not already exist.

        A copied turn that names no Harness may say who answered it in the
        chat it was copied from, as its ``origin``.
        """
        replacement_fields = {"replaces_turn_id": replaces_turn_id}
        if replaces_from_ordinal:
            replacement_fields["replaces_from_ordinal"] = replaces_from_ordinal
        timestamp = created_at or _utc_now()
        with self._transaction():
            self._conn.execute(
                "INSERT INTO transcript_sessions("
                "session_id, storage_id, user_id, channel) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(session_id) DO NOTHING",
                (
                    session_id,
                    self._storage_id,
                    user_id,
                    channel,
                ),
            )
            session = self._session_row(session_id)
            if session is None:
                raise RuntimeError("failed to create transcript session")
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            self._append_session_fact(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                recorded_at=timestamp,
            )
            existing = self._conn.execute(
                "SELECT turn_seq, replaces_turn_id, created_at "
                "FROM transcript_turns "
                "WHERE session_id = ? AND turn_id = ?",
                (session_id, turn_id),
            ).fetchone()
            if existing is not None:
                if claim_delivery:
                    raise ValueError("submission already recorded")
                if existing["replaces_turn_id"] != replaces_turn_id:
                    raise ValueError("transcript replacement target mismatch")
                original_timestamp = str(existing["created_at"])
                self._append_fact(
                    event_type="turn.started",
                    payload={
                        "created_at": original_timestamp,
                        **replacement_fields,
                        "turn_seq": int(existing["turn_seq"]),
                        **({"harness": harness} if harness else {}),
                        **({"origin": origin} if origin else {}),
                    },
                    idempotency_key=f"turn:{turn_id}:started",
                    recorded_at=original_timestamp,
                    turn_id=turn_id,
                )
                return

            if replaces_turn_id is not None:
                replacement = self._conn.execute(
                    "SELECT 1 FROM transcript_turns "
                    "WHERE session_id = ? AND turn_id = ?",
                    (session_id, replaces_turn_id),
                ).fetchone()
                if replacement is None:
                    raise ValueError("replacement transcript turn not found")
                if claim_delivery:
                    # Only the built-in agent takes a turn up again from a
                    # correction that was sent while the turn ran.
                    latest = self._latest_regenerable_user(
                        self._conn,
                        session_id,
                        harness != "qwenpaw",
                    )
                    if (
                        latest is None
                        or latest["turn_id"] != replaces_turn_id
                        or latest["ordinal"] != replaces_from_ordinal
                    ):
                        raise ValueError(
                            "The regeneration target is no longer the last turn",
                        )

            turn_seq = int(session["next_turn_seq"])
            if claim_delivery:
                self._append_fact(
                    event_type="harness.prepared",
                    idempotency_key=delivery_key(turn_id, "prepared"),
                    recorded_at=timestamp,
                    turn_id=turn_id,
                    payload={"harness": harness},
                )
            self._conn.execute(
                "INSERT INTO transcript_turns("
                "session_id, turn_seq, turn_id, status, "
                "replaces_turn_id, created_at) "
                "VALUES (?, ?, ?, 'running', ?, ?)",
                (
                    session_id,
                    turn_seq,
                    turn_id,
                    replaces_turn_id,
                    timestamp,
                ),
            )
            self._append_fact(
                event_type="turn.started",
                payload={
                    "created_at": timestamp,
                    **replacement_fields,
                    "turn_seq": turn_seq,
                    **({"harness": harness} if harness else {}),
                    **({"origin": origin} if origin else {}),
                },
                idempotency_key=f"turn:{turn_id}:started",
                recorded_at=timestamp,
                turn_id=turn_id,
            )
            self._conn.execute(
                "UPDATE transcript_sessions SET "
                "next_turn_seq = ? WHERE session_id = ?",
                (
                    turn_seq + 1,
                    session_id,
                ),
            )

    def can_fork_turn(self, *, session_id, turn_id, **_):
        """Report readiness; actual forks also validate the stored state."""
        with self._read_connection() as connection:
            return can_fork_at_turn(
                connection,
                session_id,
                turn_id,
                validate_state=False,
            )

    def has_applied_input(self, input_id: str, **_) -> bool:
        """A consumed Console submission cannot be admitted again after restart."""
        with self._lock:
            return (
                self._conn.execute(
                    "SELECT 1 FROM event_log WHERE idempotency_key = ?",
                    (f"input:{input_id}",),
                ).fetchone()
                is not None
            )

    def apply_steers(self, *, session_id, turn_id, messages, **_) -> None:
        """Commit the batch and its Console retry keys in one transaction."""
        with self._transaction():
            for message, ordinal, input_id in messages:
                # A correction may wait through a tool call before application.
                accepted_at = (message.metadata or {}).get("received_at")
                if accepted_at:
                    message.metadata["timestamp"] = accepted_at
                self.upsert_message(
                    session_id=session_id,
                    turn_id=turn_id,
                    message=message,
                    ordinal=ordinal,
                    created_at=accepted_at,
                )
                if input_id:
                    self._append_fact(
                        event_type="input.applied",
                        payload={},
                        idempotency_key=f"input:{input_id}",
                        turn_id=turn_id,
                        message_id=message.id,
                        recorded_at=_utc_now(),
                    )

    def upsert_message(
        self,
        *,
        session_id: str,
        user_id: str | None = None,
        channel: str | None = None,
        turn_id: str,
        message: Message,
        ordinal: int,
        created_at: str | None = None,
        finished_at: str | None = None,
        force_event: bool = False,
    ) -> None:
        """Insert or update one complete display message snapshot."""
        del user_id, channel
        payload = message_envelope(message)
        role = _enum_value(message.role)
        client_message_id = self._client_message_id(message)
        timestamp = created_at or _utc_now()
        blocks = message.model_dump(mode="json")["content"]
        with self._transaction():
            turn = self._conn.execute(
                "SELECT 1 FROM transcript_turns "
                "WHERE session_id = ? AND turn_id = ?",
                (session_id, turn_id),
            ).fetchone()
            if turn is None:
                raise ValueError("transcript turn does not exist")
            existing = self._conn.execute(
                "SELECT turn_id, ordinal, role, envelope_json, "
                "client_message_id, created_at, finished_at "
                "FROM transcript_messages "
                "WHERE session_id = ? AND message_id = ?",
                (session_id, message.id),
            ).fetchone()
            if existing is not None and existing["turn_id"] != turn_id:
                raise ValueError("transcript message belongs to another turn")
            if existing is not None:
                timestamp = str(existing["created_at"])

            write_message_envelope(
                self._conn,
                session_id=session_id,
                turn_id=turn_id,
                message_id=message.id,
                ordinal=ordinal,
                role=role,
                envelope_json=payload,
                client_message_id=client_message_id,
                created_at=timestamp,
                finished_at=finished_at,
            )

            write_message_blocks(
                self._conn,
                session_id=session_id,
                message_id=message.id,
                content=blocks,
            )
            envelope_ref = self._write_fact_object(
                codec="message-envelope-v1",
                value=json.loads(payload),
            )
            block_refs = []
            for block in blocks:
                content_ref = self._write_fact_object(
                    codec="message-block-v1",
                    value=block,
                )
                block_refs.append(content_ref)
            snapshot_hash = hashlib.sha256(
                _canonical_json(
                    {
                        "blocks": block_refs,
                        "envelope": envelope_ref,
                        "finished_at": finished_at,
                        "ordinal": ordinal,
                    },
                ).encode("utf-8"),
            ).hexdigest()
            key_prefix = f"message:{message.id}:{snapshot_hash}"
            latest = self._conn.execute(
                "SELECT idempotency_key FROM event_log "
                "WHERE message_id = ? AND event_type = 'message.committed' "
                "ORDER BY seq DESC LIMIT 1",
                (message.id,),
            ).fetchone()
            if (
                not force_event
                and latest
                and (
                    latest[0] == key_prefix
                    or latest[0].startswith(key_prefix + ":")
                )
            ):
                return
            self._append_fact(
                event_type="message.committed",
                payload={
                    "block_refs": block_refs,
                    "client_message_id": client_message_id,
                    "created_at": timestamp,
                    "envelope_ref": envelope_ref,
                    "finished_at": finished_at,
                    "ordinal": ordinal,
                    "role": role,
                },
                idempotency_key=f"{key_prefix}:{uuid4().hex}",
                recorded_at=timestamp,
                turn_id=turn_id,
                message_id=message.id,
            )

    def read_replay_page(
        self,
        *,
        session_id: str,
        user_id: str | None = None,
        channel: str | None = None,
        turn_id: str,
        through: int,
        after: int,
    ) -> list[tuple[int, str]]:
        """Read committed envelope messages without exposing running turns.

        Envelope terminal message sequence numbers do not change when the
        containing response is finalized. Later completions are excluded.
        """
        del user_id, channel
        result: list[tuple[int, str]] = []
        size = 0
        with self._read_connection() as connection:
            rows = connection.execute(
                "SELECT ordinal,payload_json FROM transcript_message_payloads "
                "WHERE session_id = ? AND turn_id = ? AND ordinal > ? "
                "AND json_extract(envelope_json, "
                "'$.sequence_number') <= ? "
                "AND (role != 'user' OR json_extract(envelope_json, "
                "'$.metadata.input_kind') = 'steer') "
                "ORDER BY ordinal LIMIT 40",
                (session_id, turn_id, after, through),
            )
            for row in rows:
                payload = str(row["payload_json"])
                length = len(payload.encode("utf-8"))
                if length > 8 * 1024 * 1024:
                    raise ValueError("replay message exceeds byte budget")
                if result and size + length > 2 * 1024 * 1024:
                    break
                result.append(
                    (int(row["ordinal"]), visible_replay_message(payload)),
                )
                size += length
        return result

    def commit_turn(
        self,
        *,
        session_id: str,
        user_id: str | None = None,
        channel: str | None = None,
        turn_id: str,
        status: TurnStatus,
        messages: list[tuple[Message, int]],
        runtime: dict[str, Any] | None = None,
        usage: dict[str, Any] | None = None,
        keep_context_usage: bool = False,
        error: dict[str, Any] | None = None,
        finished_at: str | None = None,
    ) -> None:
        """Commit final projections and their facts as one transaction."""
        del user_id, channel
        with self._transaction():
            session = self._session_row(session_id)
            if session is None:
                raise ValueError("transcript session does not exist")
            for message, ordinal in messages:
                self.upsert_message(
                    session_id=session_id,
                    turn_id=turn_id,
                    message=message,
                    ordinal=ordinal,
                    finished_at=finished_at,
                )
            if runtime is not None:
                self.write_runtime_state(
                    session_id=session_id,
                    user_id=session["user_id"],
                    channel=session["channel"],
                    turn_id=turn_id,
                    current_usage=usage,
                    **runtime,
                )
            elif usage is not None:
                row = self._conn.execute(
                    "SELECT current_usage_json FROM session_runtime "
                    "WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
                if row is not None:
                    current = dict(usage)
                    if keep_context_usage:
                        # The turn measured a context that was not saved.
                        kept = json.loads(row[0] or "{}").get("context_usage")
                        current["context_usage"] = kept
                    self.set_current_usage(session_id=session_id, **current)
            if usage is not None:
                self.attach_turn_usage(
                    session_id=session_id,
                    turn_id=turn_id,
                    **usage,
                )
            self.finish_turn(
                session_id=session_id,
                turn_id=turn_id,
                status=status,
                error=error,
                finished_at=finished_at,
            )

    def fail_turn(
        self,
        *,
        session_id: str,
        turn_id: str,
        error: dict[str, Any],
    ) -> bool:
        """Atomically fail an unsettled turn and its unapplied inputs."""
        with self._transaction():
            row = self._conn.execute(
                "SELECT status FROM transcript_turns "
                "WHERE session_id = ? AND turn_id = ?",
                (session_id, turn_id),
            ).fetchone()
            if row is None or row[0] != "running":
                return False
            self.finish_turn(
                session_id=session_id,
                turn_id=turn_id,
                status="failed",
                error=error,
            )
            return True

    def finish_turn(
        self,
        *,
        session_id: str,
        user_id: str | None = None,
        channel: str | None = None,
        turn_id: str,
        status: TurnStatus,
        error: dict[str, Any] | None = None,
        finished_at: str | None = None,
    ) -> None:
        """Set a terminal turn status and activate successful replacements."""
        del user_id, channel
        if status == "running":
            raise ValueError("finish_turn requires a terminal status")
        error_json = (
            json.dumps(error, ensure_ascii=False, sort_keys=True)
            if error is not None
            else None
        )
        with self._transaction():
            existing = self._conn.execute(
                "SELECT status, error_json, finished_at, replaces_turn_id "
                "FROM transcript_turns "
                "WHERE session_id = ? AND turn_id = ?",
                (session_id, turn_id),
            ).fetchone()
            if existing is None:
                raise ValueError("transcript turn does not exist")
            if (
                finished_at is None
                and existing["status"] == status
                and existing["error_json"] == error_json
                and existing["finished_at"] is not None
            ):
                return
            timestamp = finished_at or _utc_now()
            values = (status, error_json, timestamp)
            if tuple(existing)[:3] == values:
                return
            self._conn.execute(
                "UPDATE transcript_turns SET status = ?, error_json = ?, "
                "finished_at = ? WHERE session_id = ? AND turn_id = ?",
                (status, error_json, timestamp, session_id, turn_id),
            )
            self._append_fact(
                event_type=f"turn.{status}",
                payload={
                    "error": error,
                    "finished_at": timestamp,
                    "status": status,
                },
                idempotency_key=f"turn:{turn_id}:terminal",
                recorded_at=timestamp,
                turn_id=turn_id,
            )
            commit_turn_revision(
                self._conn,
                session_id=session_id,
                turn_id=turn_id,
            )
            if status == "completed" and existing["replaces_turn_id"]:
                supersede_messages(
                    self._conn,
                    session_id,
                    existing["replaces_turn_id"],
                    turn_id,
                    timestamp,
                )

    def attach_turn_usage(
        self,
        *,
        session_id: str,
        user_id: str | None = None,
        channel: str | None = None,
        turn_id: str,
        usage: dict[str, Any] | None,
        context_usage: dict[str, Any] | None,
    ) -> bool:
        """Attach one usage snapshot to the turn's closing assistant."""
        del user_id, channel
        snapshot = {
            "usage": usage,
            "context_usage": context_usage,
        }
        with self._transaction():
            row = self._conn.execute(
                "SELECT message_id, envelope_json "
                "FROM transcript_messages "
                "WHERE session_id = ? AND turn_id = ? "
                "AND role = 'assistant' "
                "ORDER BY ordinal DESC LIMIT 1",
                (session_id, turn_id),
            ).fetchone()
            if row is None:
                return False

            message = Message.model_validate_json(row["envelope_json"])
            metadata = dict(message.metadata or {})
            if metadata.get(TURN_USAGE_META_KEY) == snapshot:
                return True

            metadata[TURN_USAGE_META_KEY] = snapshot
            updated = message.model_copy(
                update={"metadata": metadata},
                deep=True,
            )
            self._conn.execute(
                "UPDATE transcript_messages SET envelope_json = ? "
                "WHERE session_id = ? AND message_id = ?",
                (
                    message_envelope(updated),
                    session_id,
                    row["message_id"],
                ),
            )
            usage_json = _canonical_json(snapshot)
            usage_ref = self._write_fact_object(
                codec="turn-usage-v1",
                value=snapshot,
            )
            timestamp = _utc_now()
            event_seq = self._append_fact(
                event_type="turn.usage_attached",
                payload={"usage_ref": usage_ref},
                idempotency_key=f"turn:{turn_id}:usage:{usage_ref}",
                recorded_at=timestamp,
                turn_id=turn_id,
                message_id=str(row["message_id"]),
            )
            self._conn.execute(
                "INSERT INTO projection_turn_usage VALUES (?, ?, ?, ?) "
                "ON CONFLICT(session_id, turn_id) DO UPDATE SET "
                "usage_json=excluded.usage_json, "
                "event_seq=excluded.event_seq",
                (session_id, turn_id, usage_json, event_seq),
            )
            return True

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
        max_bytes: int = _DEFAULT_PAGE_MAX_BYTES,
        max_content_blocks: int = _DEFAULT_PAGE_MAX_CONTENT_BLOCKS,
    ) -> TranscriptPage | None:
        """Read a turn-, block-, and byte-bounded durable history page."""
        if (
            sum(
                value is not None
                for value in (
                    before,
                    after_message_id,
                    before_message_id,
                )
            )
            > 1
        ):
            raise ValueError("history boundaries are mutually exclusive")
        if limit < 1 or limit > 100:
            raise ValueError(
                "transcript turn limit must be between 1 and 100",
            )
        if max_bytes < 1:
            raise ValueError("transcript page max_bytes must be positive")
        if max_content_blocks < 1:
            raise ValueError(
                "transcript page max_content_blocks must be positive",
            )
        with self._read_connection() as connection:
            connection.execute("BEGIN")
            session = self._session_row(session_id, connection)
            if session is None:
                return None
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            snapshot_turn_seq = (
                before.snapshot_turn_seq
                if before is not None and before.snapshot_turn_seq is not None
                else max(0, int(session["next_turn_seq"]) - 1)
            )
            if snapshot_turn_seq == 0 and self._migration_incomplete(
                connection,
                session_id,
            ):
                return None
            snapshot_event_seq = (
                before.snapshot_event_seq
                if before is not None and before.snapshot_event_seq is not None
                else int(
                    connection.execute(
                        "SELECT COALESCE(MAX(seq), 0) FROM event_log",
                    ).fetchone()[0],
                )
            )
            if before_message_id is not None:
                boundary = connection.execute(
                    "SELECT t.turn_seq FROM transcript_messages m "
                    "JOIN transcript_turns t ON t.session_id=m.session_id "
                    "AND t.turn_id=m.turn_id WHERE m.session_id=? "
                    "AND m.message_id=? AND m.superseded_at IS NULL",
                    (session_id, before_message_id),
                ).fetchone()
                if boundary is None:
                    raise ValueError("history boundary message not found")
                before = TranscriptCursor(
                    turn_seq=int(boundary["turn_seq"]),
                    ordinal=0,
                    snapshot_turn_seq=snapshot_turn_seq,
                    snapshot_event_seq=snapshot_event_seq,
                )
            turn_sql = "SELECT t.turn_seq FROM transcript_turns t "
            after_turn_seq: int | None = None
            if after_message_id is not None:
                boundary = connection.execute(
                    "SELECT t.turn_seq FROM transcript_messages m "
                    "JOIN transcript_turns t ON t.session_id = m.session_id "
                    "AND t.turn_id = m.turn_id WHERE m.session_id = ? "
                    "AND m.message_id = ? AND m.superseded_at IS NULL",
                    (session_id, after_message_id),
                ).fetchone()
                if boundary is None:
                    raise ValueError("history boundary message not found")
                after_turn_seq = int(boundary["turn_seq"])
                following = connection.execute(
                    "SELECT t.turn_seq FROM transcript_turns t "
                    "WHERE t.session_id = ? AND t.turn_seq > ? "
                    "AND t.turn_seq <= ? AND EXISTS ("
                    "SELECT 1 FROM transcript_messages m "
                    "WHERE m.session_id = t.session_id "
                    "AND m.turn_id = t.turn_id "
                    "AND m.superseded_at IS NULL "
                    "AND (t.status != 'running' OR m.role = 'user')) "
                    "ORDER BY t.turn_seq ASC LIMIT ?",
                    (
                        session_id,
                        boundary["turn_seq"],
                        snapshot_turn_seq,
                        limit,
                    ),
                ).fetchall()
                if not following:
                    return TranscriptPage(
                        messages=[],
                        next_before=None,
                        has_more=False,
                        snapshot_turn_seq=snapshot_turn_seq,
                        snapshot_event_seq=snapshot_event_seq,
                    )
                before = TranscriptCursor(
                    turn_seq=int(following[-1]["turn_seq"]) + 1,
                    ordinal=0,
                    snapshot_turn_seq=snapshot_turn_seq,
                    snapshot_event_seq=snapshot_event_seq,
                )
            turn_sql += "WHERE t.session_id = ? AND t.turn_seq <= ? "
            params: list[Any] = [session_id, snapshot_turn_seq]
            if after_turn_seq is not None:
                turn_sql += "AND t.turn_seq > ? "
                params.append(after_turn_seq)
            if before is not None:
                at_turn_boundary = (
                    before.ordinal == 0 and before.content_before == 0
                )
                operator = "<" if at_turn_boundary else "<="
                turn_sql += f"AND t.turn_seq {operator} ? "
                params.append(before.turn_seq)
            turn_sql += (
                "AND EXISTS (SELECT 1 FROM transcript_messages m "
                "WHERE m.session_id = t.session_id "
                "AND m.turn_id = t.turn_id "
                "AND (t.status != 'running' OR m.role = 'user') AND "
                + _VISIBLE_MESSAGE_AT_SNAPSHOT
                + ") ORDER BY t.turn_seq DESC LIMIT ?"
            )
            params.extend([snapshot_event_seq, limit + 1])
            candidates = connection.execute(turn_sql, params).fetchall()
            selected_turns = [
                int(row["turn_seq"]) for row in candidates[:limit]
            ]
            if not selected_turns:
                return TranscriptPage(
                    messages=[],
                    next_before=None,
                    has_more=False,
                    snapshot_turn_seq=snapshot_turn_seq,
                    snapshot_event_seq=snapshot_event_seq,
                )

            message_filter = (
                "FROM transcript_turns t CROSS JOIN transcript_messages m "
                "ON m.session_id = t.session_id AND m.turn_id = t.turn_id "
                "WHERE t.session_id = ? AND "
                + _VISIBLE_MESSAGE_AT_SNAPSHOT
                + "AND (t.status != 'running' OR m.role = 'user') "
                "AND t.turn_seq IN (SELECT value FROM json_each(?)) "
            )
            message_params: list[Any] = [
                session_id,
                snapshot_event_seq,
                json.dumps(selected_turns),
            ]
            if before is not None and (
                before.ordinal > 0 or before.content_before > 0
            ):
                message_filter += "AND (t.turn_seq < ? OR "
                message_filter += (
                    "(t.turn_seq = ? AND m.ordinal <= ?)) "
                    if before.content_before > 0
                    else "(t.turn_seq = ? AND m.ordinal < ?)) "
                )
                message_params.extend(
                    [before.turn_seq, before.turn_seq, before.ordinal],
                )

            size_sql = (
                "SELECT m.envelope_json, m.session_id, m.message_id, "
                "(SELECT COUNT(*) FROM transcript_blocks b "
                "WHERE b.session_id = m.session_id "
                "AND b.message_id = m.message_id) AS content_total, "
                "(SELECT json_extract(e.payload_json, '$.harness') "
                "FROM event_log e WHERE e.turn_id = t.turn_id "
                "AND e.event_type = 'turn.started' LIMIT 1) AS turn_harness, "
                "m.created_at AS message_created_at, "
                "m.finished_at AS message_finished_at, m.ordinal, "
                "t.turn_id, t.turn_seq, t.status AS turn_status, "
                "t.error_json, t.finished_at AS turn_finished_at "
                + message_filter
                + "ORDER BY t.turn_seq DESC, m.ordinal DESC"
            )
            selection = TranscriptPageBuilder().select(
                connection.execute(size_sql, message_params),
                connection=connection,
                before=before,
                snapshot_turn_seq=snapshot_turn_seq,
                snapshot_event_seq=snapshot_event_seq,
                max_bytes=max_bytes,
                max_content_blocks=max_content_blocks,
                has_more=len(candidates) > limit,
            )
            if not selection.messages:
                return TranscriptPage(
                    messages=[],
                    next_before=None,
                    has_more=False,
                    snapshot_turn_seq=snapshot_turn_seq,
                    snapshot_event_seq=snapshot_event_seq,
                )

            selection.messages.reverse()
            return TranscriptPage(
                messages=selection.messages,
                next_before=(
                    selection.oldest_position if selection.has_more else None
                ),
                has_more=selection.has_more,
                snapshot_turn_seq=snapshot_turn_seq,
                snapshot_event_seq=snapshot_event_seq,
            )

    def regeneration_input(
        self,
        *,
        session_id,
        user_id,
        channel,
        turn_id,
        questions_only=False,
    ):
        """Read the original input, including attachments, in one snapshot.

        The input is the turn's last one. With ``questions_only`` it is what
        the turn asked, also where a correction followed that.
        """
        with self._read_connection() as db:
            db.execute("BEGIN")
            session = self._session_row(session_id, db)
            if session is None:
                return None
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            # An attempt that failed or was stopped replaced nothing. Asking
            # again from it asks for the turn it was meant to replace.
            while failed := db.execute(
                "SELECT replaces_turn_id FROM transcript_turns "
                "WHERE session_id=? AND turn_id=? AND replaces_turn_id "
                "IS NOT NULL AND status IN ('failed','cancelled')",
                (session_id, turn_id),
            ).fetchone():
                turn_id = failed[0]
            last = self._latest_regenerable_user(
                db,
                session_id,
                questions_only,
            )
            if not last or last["turn_id"] != turn_id:
                return None
            row = db.execute(
                "SELECT payload_json FROM transcript_message_payloads "
                "WHERE session_id=? AND message_id=?",
                (session_id, last["message_id"]),
            ).fetchone()
            if not row:
                return None
            message = Message.model_validate_json(row["payload_json"])
            return {
                # The saved context knows a migrated message by its first id.
                "message_id": last["original_id"] or message.id,
                "client_message_id": last["client_message_id"],
                "content": [
                    part.model_dump(mode="json") for part in message.content
                ],
            }

    def get_user_message_text(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        message_id: str,
    ) -> str | None:
        """Read one complete user input without loading assistant messages."""
        with self._read_connection() as connection:
            connection.execute("BEGIN")
            session = self._session_row(session_id, connection)
            if session is None:
                return None
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            row = connection.execute(
                "SELECT payload_json FROM transcript_message_payloads "
                "WHERE session_id = ? AND message_id = ? "
                "AND role = 'user' AND superseded_at IS NULL",
                (session_id, message_id),
            ).fetchone()
            if row is None:
                return None
            message = Message.model_validate_json(row["payload_json"])
            return "\n".join(
                part.text
                for part in message.content
                if isinstance(part, TextContent) and part.text
            )

    def get_user_message_page(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        before: TranscriptCursor | None = None,
        limit: int = 200,
    ) -> TranscriptUserMessagePage | None:
        """Read lightweight user-message entries for history navigation."""
        if limit < 1 or limit > 1000:
            raise ValueError(
                "user-message index limit must be between 1 and 1000",
            )
        with self._read_connection() as connection:
            connection.execute("BEGIN")
            session = self._session_row(session_id, connection)
            if session is None:
                return None
            self._assert_identity(
                session,
                user_id=user_id,
                channel=channel,
                storage_id=self._storage_id,
            )
            snapshot_turn_seq = (
                before.snapshot_turn_seq
                if before is not None and before.snapshot_turn_seq is not None
                else max(0, int(session["next_turn_seq"]) - 1)
            )
            snapshot_event_seq = (
                before.snapshot_event_seq
                if before is not None and before.snapshot_event_seq is not None
                else int(
                    connection.execute(
                        "SELECT COALESCE(MAX(seq), 0) FROM event_log",
                    ).fetchone()[0],
                )
            )
            query = (
                "SELECT m.message_id, m.created_at, "
                "m.client_message_id, "
                "m.ordinal, t.turn_seq "
                "FROM transcript_turns AS t "
                "JOIN transcript_messages AS m "
                "ON m.session_id = t.session_id "
                "AND m.turn_id = t.turn_id "
                "WHERE t.session_id = ? AND t.turn_seq <= ? "
                "AND m.role = 'user' AND " + _VISIBLE_MESSAGE_AT_SNAPSHOT
            )
            params: list[Any] = [
                session_id,
                snapshot_turn_seq,
                snapshot_event_seq,
            ]
            total = int(
                connection.execute(
                    "SELECT COUNT(*) FROM transcript_turns AS t "
                    "JOIN transcript_messages AS m "
                    "ON m.session_id = t.session_id AND m.turn_id = t.turn_id "
                    "WHERE t.session_id = ? AND t.turn_seq <= ? "
                    "AND m.role = 'user' AND " + _VISIBLE_MESSAGE_AT_SNAPSHOT,
                    params,
                ).fetchone()[0],
            )
            if before is not None:
                query += (
                    "AND (t.turn_seq < ? OR "
                    "(t.turn_seq = ? AND m.ordinal < ?)) "
                )
                params.extend(
                    [before.turn_seq, before.turn_seq, before.ordinal],
                )
            query += "ORDER BY t.turn_seq DESC, m.ordinal DESC LIMIT ?"
            params.append(limit + 1)
            rows = connection.execute(query, params).fetchall()
            has_more = len(rows) > limit
            selected = rows[:limit]
            items = []
            for row in selected:
                preview = self._user_message_preview(
                    connection,
                    session_id,
                    str(row["message_id"]),
                )
                items.append(
                    TranscriptUserMessage(
                        message_id=str(row["message_id"]),
                        client_message_id=row["client_message_id"],
                        preview=preview,
                        created_at=str(row["created_at"]),
                        anchor=TranscriptCursor(
                            turn_seq=int(row["turn_seq"]) + 1,
                            ordinal=0,
                            snapshot_turn_seq=snapshot_turn_seq,
                            snapshot_event_seq=snapshot_event_seq,
                        ),
                    ),
                )
            items.reverse()
            next_before = None
            if has_more and selected:
                oldest = selected[-1]
                next_before = TranscriptCursor(
                    turn_seq=int(oldest["turn_seq"]),
                    ordinal=int(oldest["ordinal"]),
                    snapshot_turn_seq=snapshot_turn_seq,
                    snapshot_event_seq=snapshot_event_seq,
                )
            return TranscriptUserMessagePage(
                items=items,
                next_before=next_before,
                has_more=has_more,
                snapshot_turn_seq=snapshot_turn_seq,
                snapshot_event_seq=snapshot_event_seq,
                total=total,
            )

    @staticmethod
    def _user_message_preview(
        connection: sqlite3.Connection,
        session_id: str,
        message_id: str,
        limit: int = 160,
    ) -> str:
        """Read text blocks incrementally without decoding attachments."""
        blocks = connection.execute(
            "SELECT ordinal FROM transcript_blocks WHERE session_id = ? "
            "AND message_id = ? AND kind = 'text' ORDER BY ordinal",
            (session_id, message_id),
        )
        preview: list[str] = []
        for (ordinal,) in blocks:
            whitespace = bool(preview)
            offset = 1
            while True:
                text = (
                    connection.execute(
                        "SELECT substr(json_extract(payload_json, '$.text'), "
                        "?, 1024) FROM transcript_blocks WHERE session_id = ? "
                        "AND message_id = ? AND ordinal = ?",
                        (offset, session_id, message_id, ordinal),
                    ).fetchone()[0]
                    or ""
                )
                for char in text:
                    if char.isspace():
                        whitespace = bool(preview)
                        continue
                    if whitespace:
                        preview.append(" ")
                        whitespace = False
                    if len(preview) < limit:
                        preview.append(char)
                    if len(preview) >= limit:
                        return "".join(preview)
                if len(text) < 1024:
                    break
                offset += len(text)
        return "".join(preview)

    @staticmethod
    def _latest_regenerable_user(connection, session_id, questions_only):
        """The last turn's last input. With ``questions_only``, the last one
        that is no correction sent while the turn ran: what the turn asked."""
        row = connection.execute(
            "SELECT t.turn_id,m.message_id,m.client_message_id,m.ordinal, "
            "json_extract(m.envelope_json,'$.metadata.original_id') AS original_id, "
            "json_extract(m.envelope_json,'$.metadata.input_kind') AS input_kind "
            "FROM transcript_turns t JOIN transcript_messages m USING(session_id,turn_id) "
            "JOIN event_log e ON e.turn_id=t.turn_id AND e.event_type='turn.started' "
            "WHERE t.session_id=? AND m.role='user' AND m.superseded_at IS NULL "
            # A replacement that failed or was stopped left its turn in place.
            "AND NOT (t.replaces_turn_id IS NOT NULL "
            "AND t.status IN ('failed','cancelled')) "
            f"AND e.seq>({CLEAR_SEQ}) "
            "ORDER BY t.turn_seq DESC,"
            + ("input_kind IS 'steer'," if questions_only else "")
            + "m.ordinal DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        # A turn of corrections alone asked nothing that can be asked again.
        if row and questions_only and row["input_kind"] == "steer":
            return None
        return row

    def find_message_position(
        self,
        *,
        session_id: str,
        user_id: str | None = None,
        channel: str | None = None,
        message_id: str | None = None,
        client_message_id: str | None = None,
        latest_only: bool = False,
        questions_only: bool = False,
    ) -> tuple[str, int] | None:
        """Locate a user input without losing its position within the turn.

        With ``latest_only``, only the current generation's last visible
        user message is located. With ``questions_only`` that is what the
        last turn asked, and not a correction sent while the turn ran.
        """
        del user_id, channel
        if not message_id and not client_message_id:
            return None
        with self._read_connection() as connection:
            if latest_only:
                row = self._latest_regenerable_user(
                    connection,
                    session_id,
                    questions_only,
                )
                if row and (
                    (
                        message_id
                        and message_id
                        in (row["message_id"], row["original_id"])
                    )
                    or (
                        client_message_id
                        and client_message_id == row["client_message_id"]
                    )
                ):
                    return (row["turn_id"], row["ordinal"])
                return None
            row = connection.execute(
                "SELECT turn_id, ordinal FROM transcript_messages "
                "WHERE session_id = ? AND role = 'user' "
                "AND superseded_at IS NULL "
                "AND (message_id = ? OR client_message_id = ?) "
                "ORDER BY message_id = ? DESC, created_at DESC LIMIT 1",
                (session_id, message_id, client_message_id, message_id),
            ).fetchone()
            return (row["turn_id"], row["ordinal"]) if row else None

    def close(self) -> None:
        """Close the SQLite connection idempotently."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._conn.close()


__all__ = [
    "RuntimeSnapshot",
    "TranscriptCursor",
    "TranscriptPage",
    "TranscriptStore",
]
