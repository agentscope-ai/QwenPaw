# -*- coding: utf-8 -*-
"""Check whether a transcript prefix has a matching, restorable model state."""

from ...runtime.steering_history import authored_corrections
from .context_revisions import read_revision_state, revision_retired
from .utils import is_voice_message


def can_fork_at_turn(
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
    # Speech is displayed like a correction until application replaces the
    # row. Older typed inputs could also carry a client-supplied display flag.
    applied_ids = {
        ident
        for ident, display_only in connection.execute(
            "SELECT message_id, json_type(envelope_json, '$.metadata.display_only') "
            "FROM transcript_messages "
            "WHERE session_id = ? AND turn_id = ? "
            "AND json_extract(envelope_json, '$.metadata.input_kind') "
            "= 'steer'",
            (session_id, turn_id),
        )
        if not (display_only == "true" and is_voice_message(ident))
    }
    committed = connection.execute(
        "SELECT 1 FROM event_log WHERE event_type = 'runtime.committed' "
        "AND json_extract(payload_json, '$.revision_id') = ? LIMIT 1",
        (revision[0],),
    ).fetchone()
    if committed is None:
        return False
    if not validate_state and turn[0] == "completed" and not applied_ids:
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
                # Older records of speech that this turn had shown before have
                # no position. Their ID alone names the row in this session.
                if position.get("turn_id") == turn_id or (
                    not position and is_voice_message(record["id"])
                ):
                    preserved.add(record["id"])
    return applied_ids.issubset(preserved)
