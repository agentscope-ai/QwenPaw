# -*- coding: utf-8 -*-
"""Durable steer receipts in the conversation's existing event log."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from uuid import uuid4

from ...runtime.steering_history import authored_corrections
from .context_revisions import read_revision_state, revision_retired


def _receipt_key(client_message_id, revision):
    return f"steer:{client_message_id}:{revision}"


class SteerStoreMixin:
    """Keep receipt changes and transcript writes in one transaction."""

    def find_steer(self, *, session_id, client_message_id, **_):
        """Find one submission across turns by its event log keys."""
        # Only exact-turn offers write revision 1. Both paths settle at 2.
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM event_log "
                "WHERE idempotency_key IN (?, ?) ORDER BY seq DESC LIMIT 1",
                (
                    _receipt_key(client_message_id, 1),
                    _receipt_key(client_message_id, 2),
                ),
            ).fetchone()
        if row is None:
            return None
        receipt = json.loads(row[0])
        return receipt if receipt["session_id"] == session_id else None

    def list_steers(
        self,
        *,
        session_id,
        turn_id=None,
        latest=False,
        include_messages=False,
        **_,
    ):
        with self._lock:
            if latest and turn_id is None:
                turn = self._conn.execute(
                    "SELECT turn_id FROM transcript_turns "
                    "WHERE session_id = ? ORDER BY turn_seq DESC LIMIT 1",
                    (session_id,),
                ).fetchone()
                if turn is None:
                    return []
                turn_id = turn[0]
            query = (
                "SELECT payload_json FROM event_log "
                "WHERE event_type = 'steer.receipt'"
            )
            params = ()
            if turn_id is not None:
                query += " AND turn_id = ?"
                params = (turn_id,)
            rows = self._conn.execute(query + " ORDER BY seq", params)
            receipts = {}
            for row in rows:
                receipt = json.loads(row[0])
                if receipt["session_id"] == session_id:
                    receipts[receipt["client_message_id"]] = receipt
            result = list(receipts.values())
            if include_messages:
                for receipt in result:
                    if receipt["status"] != "applied":
                        continue
                    message = self._conn.execute(
                        "SELECT payload_json FROM transcript_message_payloads "
                        "WHERE session_id = ? AND message_id = ? "
                        "AND superseded_at IS NULL",
                        (session_id, receipt["user_message_id"]),
                    ).fetchone()
                    if message:
                        receipt["message"] = json.loads(message[0])
            return result

    def history_steers(self, *, session_id, messages, **_):
        """Project receipts only into the message range owning their row."""
        turns = {}
        for message in messages:
            position = (message.metadata or {}).get(
                "qwenpaw_transcript_position",
                {},
            )
            if position.get("turn_id"):
                turns.setdefault(position["turn_id"], []).append(message)
        result = {}
        with self._lock:
            for turn_id, fragment in turns.items():
                last = self._conn.execute(
                    "SELECT MAX(ordinal) FROM transcript_messages "
                    "WHERE session_id = ? AND turn_id = ? "
                    "AND superseded_at IS NULL",
                    (session_id, turn_id),
                ).fetchone()[0]
                tail = False
                for message in fragment:
                    metadata = message.metadata or {}
                    position = metadata["qwenpaw_transcript_position"]
                    bounds = metadata.get("qwenpaw_history_fragment", {})
                    if position["ordinal"] == last and all(
                        bounds.get(f"{kind}_end", 0)
                        == bounds.get(f"{kind}_total", 0)
                        for kind in ("content", "text", "serialized")
                    ):
                        tail = True
                present = {message.id for message in fragment}
                result[turn_id] = [
                    receipt
                    for receipt in self.list_steers(
                        session_id=session_id,
                        turn_id=turn_id,
                    )
                    if (
                        receipt["status"] == "applied"
                        and receipt["user_message_id"] in present
                    )
                    or (receipt["status"] != "applied" and tail)
                ]
        return result

    def _save_steer(self, receipt):
        self._append_fact(
            event_type="steer.receipt",
            payload=receipt,
            idempotency_key=_receipt_key(
                receipt["client_message_id"],
                receipt["revision"],
            ),
            turn_id=receipt["turn_id"],
            recorded_at=datetime.now(timezone.utc).isoformat(),
        )

    def accept_steer(
        self,
        *,
        session_id,
        turn_id,
        client_message_id,
        content,
        user_message_id=None,
        append_seq=None,
        **_,
    ):
        with self._transaction():
            receipt = self.find_steer(
                session_id=session_id,
                client_message_id=client_message_id,
            )
            if receipt is not None:
                if (
                    receipt["content"] != content
                    or receipt["turn_id"] != turn_id
                ):
                    raise ValueError("idempotency_conflict")
                return receipt
            turn = self._conn.execute(
                "SELECT status FROM transcript_turns "
                "WHERE session_id = ? AND turn_id = ?",
                (session_id, turn_id),
            ).fetchone()
            if turn is None or turn[0] != "running":
                raise ValueError("no_active_turn")
            if not content or len(json.dumps(content).encode()) > 16 * 1024:
                raise ValueError("unsupported_content")
            current = self.list_steers(session_id=session_id, turn_id=turn_id)
            if (
                len(current) >= 32
                or sum(r["status"] == "accepted" for r in current) >= 10
                or sum(len(json.dumps(r["content"]).encode()) for r in current)
                + len(json.dumps(content).encode())
                > 128 * 1024
            ):
                raise ValueError("capacity_exceeded")
            receipt = {
                "session_id": session_id,
                "turn_id": turn_id,
                "client_message_id": client_message_id,
                "user_message_id": user_message_id or "msg_" + uuid4().hex,
                "content": content,
                "append_seq": append_seq
                if append_seq is not None
                else len(current) + 1,
                "revision": 1,
                "status": "accepted",
                "created_at": datetime.now(timezone.utc).timestamp(),
            }
            self._save_steer(receipt)
            return receipt

    def apply_steers(
        self,
        *,
        session_id,
        turn_id,
        messages,
        step_index,
        admitted_content=None,
        **_,
    ):
        with self._transaction():
            receipts = {
                r["user_message_id"]: r
                for r in self.list_steers(
                    session_id=session_id,
                    turn_id=turn_id,
                )
            }
            for message, ordinal in messages:
                receipt = receipts.get(message.id)
                admitted = (
                    admitted_content is not None
                    and message.id in admitted_content
                )
                client_id = (message.metadata or {}).get("client_message_id")
                if receipt is None and admitted and client_id is not None:
                    receipt = {
                        "session_id": session_id,
                        "turn_id": turn_id,
                        "client_message_id": client_id,
                        "user_message_id": message.id,
                        "content": admitted_content[message.id],
                        "append_seq": message.metadata["append_seq"],
                        "status": "accepted",
                    }
                if (receipt is None and not admitted) or (
                    receipt and receipt["status"] != "accepted"
                ):
                    raise ValueError("steer_not_pending")
                accepted_at = datetime.fromtimestamp(
                    receipt["created_at"],
                    timezone.utc,
                ).isoformat()
                message.metadata = {
                    **(message.metadata or {}),
                    "timestamp": accepted_at,
                }
                self.upsert_message(
                    session_id=session_id,
                    turn_id=turn_id,
                    message=message,
                    ordinal=ordinal,
                    created_at=accepted_at,
                )
                # A single submitted input can contain several authored messages.
                # Each has a transcript position. Its first message owns the receipt.
                if receipt is None:
                    continue
                self._save_steer(
                    {
                        **receipt,
                        "status": "applied",
                        "revision": 2,
                        "applied_step_index": step_index,
                        "ordinal": ordinal,
                    },
                )

    def fail_steers(
        self,
        *,
        session_id,
        turn_id=None,
        reason,
        client_message_id=None,
        **_,
    ):
        with self._transaction():
            for receipt in self.list_steers(
                session_id=session_id,
                turn_id=turn_id,
            ):
                if (
                    client_message_id is not None
                    and receipt["client_message_id"] != client_message_id
                ):
                    continue
                if receipt["status"] == "accepted":
                    receipt = {
                        **receipt,
                        "status": "failed",
                        "revision": 2,
                        "reason": reason,
                    }
                    self._save_steer(receipt)
                if client_message_id is not None:
                    return receipt
        return None

    def can_fork_turn(self, *, session_id, turn_id, **_):
        """Report readiness; actual forks also validate the stored state."""
        with self._read_connection() as connection:
            return steer_fork_boundary(
                connection,
                session_id,
                turn_id,
                validate_state=False,
            )


def steer_fork_boundary(
    connection,
    session_id,
    turn_id,
    *,
    validate_state=True,
):
    """Validate a settled prefix against its committed context."""
    turn = connection.execute(
        "SELECT status FROM transcript_turns "
        "WHERE session_id = ? AND turn_id = ?",
        (session_id, turn_id),
    ).fetchone()
    revision = connection.execute(
        "SELECT t.revision_id FROM turn_context_revision t "
        "JOIN context_revisions r ON r.session_id = t.session_id "
        "AND r.revision_id = t.revision_id "
        "WHERE t.session_id = ? AND t.turn_id = ?",
        (session_id, turn_id),
    ).fetchone()
    if (
        turn is None
        or turn[0] not in ("completed", "cancelled")
        or revision is None
    ):
        return False
    running_prefix = connection.execute(
        "SELECT 1 FROM transcript_turns WHERE session_id = ? "
        "AND status = 'running' AND turn_seq <= "
        "(SELECT turn_seq FROM transcript_turns "
        "WHERE session_id = ? AND turn_id = ?) LIMIT 1",
        (session_id, session_id, turn_id),
    ).fetchone()
    if running_prefix is not None:
        return False
    latest = {}
    for row in connection.execute(
        "SELECT payload_json FROM event_log "
        "WHERE event_type = 'steer.receipt' AND turn_id = ? ORDER BY seq",
        (turn_id,),
    ):
        receipt = json.loads(row[0])
        latest[receipt["client_message_id"]] = receipt
    if any(r["status"] == "accepted" for r in latest.values()):
        return False
    applied_ids = {
        row[0]
        for row in connection.execute(
            "SELECT message_id FROM transcript_messages "
            "WHERE session_id = ? AND turn_id = ? "
            "AND json_extract(envelope_json, '$.metadata.input_kind') "
            "= 'steer'",
            (session_id, turn_id),
        )
    }
    expected = {
        r["user_message_id"]
        for r in latest.values()
        if r["status"] == "applied"
    }
    if not expected.issubset(applied_ids):
        return False
    committed = connection.execute(
        "SELECT 1 FROM event_log WHERE event_type = 'runtime.committed' "
        "AND json_extract(payload_json, '$.revision_id') = ? LIMIT 1",
        (revision[0],),
    ).fetchone()
    if committed is None:
        return False
    if (
        not validate_state
        and turn[0] == "completed"
        and not latest
        and not applied_ids
    ):
        if revision_retired(connection, revision[0]):
            return False
        return (
            connection.execute(
                "SELECT 1 FROM revision_components "
                "WHERE session_id = ? AND revision_id = ? LIMIT 1",
                (session_id, revision[0]),
            ).fetchone()
            is not None
        )
    state = read_revision_state(
        connection,
        session_id=session_id,
        revision_id=revision[0],
    )

    agent_state = state.get("agent", {}).get("state", {})
    if turn[0] == "cancelled":
        context = agent_state.get("context", [])
        client_id = turn_id.removeprefix("client:")
        if not any(
            message.get("role") == "user"
            and message.get("metadata", {}).get("qwenpaw_client_message_id")
            == client_id
            and message.get("metadata", {})
            .get("qwenpaw_turn_state", {})
            .get("status")
            == "canceled"
            for message in context
        ):
            return False
        pending_tools = set()
        for message in context:
            for block in message.get("content", []):
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_call":
                    pending_tools.add(block.get("id"))
                elif block.get("type") == "tool_result":
                    pending_tools.discard(block.get("id"))
        if pending_tools:
            return False
    if not applied_ids:
        return True
    # A fork can carry a correction only while its model-visible block survives.
    preserved = set()
    for message in agent_state.get("context", []):
        if message.get("role") != "assistant":
            continue
        records = authored_corrections(message.get("metadata"))
        if not records:
            continue
        for block in message.get("content", []):
            if block.get("type") != "hint":
                continue
            record = records.get(block["id"])
            if record:
                position = (
                    record["metadata"].get("qwenpaw_transcript_position") or {}
                )
                if position.get("turn_id") == turn_id:
                    preserved.add(record["id"])
    if applied_ids.issubset(preserved):
        return True
    # Previously saved snapshots used separate user messages and a turn marker.
    marker = agent_state.get("middle_context", {}).get(
        "qwenpaw_steer_boundary",
        {},
    )
    context_ids = {
        msg.get("id")
        for msg in agent_state.get("context", [])
        if isinstance(msg, dict) and msg.get("role") == "user"
    }
    return (
        marker.get("turn_id") == turn_id
        and set(marker.get("message_ids", [])) == applied_ids
        and applied_ids.issubset(context_ids)
    )
