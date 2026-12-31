# -*- coding: utf-8 -*-
"""Check whether a transcript prefix has a matching, restorable model state."""

from ...runtime.steering_history import authored_corrections
from .context_revisions import read_revision_state

_TURN_FETCH_CHUNK = 400
_RETIRED_PREFIX = "migration:retired:"


def _state_allows_fork(
    connection,
    *,
    session_id: str,
    turn_id: str,
    status: str,
    revision_id: str,
    applied_ids: set[str],
) -> bool:
    state = read_revision_state(
        connection,
        session_id=session_id,
        revision_id=revision_id,
    )

    agent_state = state.get("agent", {}).get("state", {})
    if status == "cancelled":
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
    return applied_ids.issubset(preserved)


def can_fork_turns_for_session(
    connection,
    session_id,
    turn_ids,
    *,
    validate_state=True,
):
    """Validate many settled prefixes for a session in constant SQLite work."""
    ordered_turn_ids = list(dict.fromkeys(turn_ids))
    results = {turn_id: False for turn_id in ordered_turn_ids}
    if not ordered_turn_ids:
        return results

    min_running_row = connection.execute(
        "SELECT MIN(turn_seq) FROM transcript_turns "
        "WHERE session_id = ? AND status = 'running'",
        (session_id,),
    ).fetchone()
    min_running_seq = min_running_row[0] if min_running_row else None

    turns_by_id: dict[str, tuple[str, int]] = {}
    revisions_by_id: dict[str, str] = {}
    for start in range(0, len(ordered_turn_ids), _TURN_FETCH_CHUNK):
        chunk = ordered_turn_ids[start : start + _TURN_FETCH_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        for row in connection.execute(
            "SELECT turn_id, status, turn_seq FROM transcript_turns "
            f"WHERE session_id = ? AND turn_id IN ({placeholders})",
            [session_id, *chunk],
        ):
            turns_by_id[str(row[0])] = (str(row[1]), int(row[2]))
        for row in connection.execute(
            "SELECT t.turn_id, t.revision_id "
            "FROM turn_context_revision t "
            "JOIN context_revisions r ON r.session_id = t.session_id "
            "AND r.revision_id = t.revision_id "
            f"WHERE t.session_id = ? AND t.turn_id IN ({placeholders})",
            [session_id, *chunk],
        ):
            revisions_by_id[str(row[0])] = str(row[1])

    candidates = [
        turn_id
        for turn_id in ordered_turn_ids
        if turn_id in turns_by_id
        and turns_by_id[turn_id][0] in ("completed", "cancelled")
        and turn_id in revisions_by_id
        and (
            min_running_seq is None
            or min_running_seq > turns_by_id[turn_id][1]
        )
    ]
    if not candidates:
        return results

    steers_by_turn: dict[str, set[str]] = {}
    for start in range(0, len(candidates), _TURN_FETCH_CHUNK):
        chunk = candidates[start : start + _TURN_FETCH_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        for row in connection.execute(
            "SELECT turn_id, message_id FROM transcript_messages "
            f"WHERE session_id = ? AND turn_id IN ({placeholders}) "
            "AND json_extract(envelope_json, '$.metadata.input_kind') "
            "= 'steer'",
            [session_id, *chunk],
        ):
            steers_by_turn.setdefault(str(row[0]), set()).add(str(row[1]))

    candidate_revisions = list(
        dict.fromkeys(revisions_by_id[turn_id] for turn_id in candidates),
    )
    committed_revisions: set[str] = set()
    for start in range(0, len(candidate_revisions), _TURN_FETCH_CHUNK):
        chunk = candidate_revisions[start : start + _TURN_FETCH_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        for row in connection.execute(
            "SELECT DISTINCT json_extract(payload_json, '$.revision_id') "
            "FROM event_log WHERE event_type = 'runtime.committed' "
            "AND json_extract(payload_json, '$.revision_id') "
            f"IN ({placeholders})",
            chunk,
        ):
            if row[0] is not None:
                committed_revisions.add(str(row[0]))

    fast_path_revisions = list(
        dict.fromkeys(
            revisions_by_id[turn_id]
            for turn_id in candidates
            if revisions_by_id[turn_id] in committed_revisions
            and not validate_state
            and turns_by_id[turn_id][0] == "completed"
            and not steers_by_turn.get(turn_id)
        ),
    )
    retired_revisions: set[str] = set()
    revisions_with_components: set[str] = set()
    if fast_path_revisions:
        for start in range(0, len(fast_path_revisions), _TURN_FETCH_CHUNK):
            chunk = fast_path_revisions[start : start + _TURN_FETCH_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            retired_keys = [f"{_RETIRED_PREFIX}{rev}" for rev in chunk]
            for row in connection.execute(
                "SELECT idempotency_key FROM event_log "
                "WHERE event_type = 'migration.state_retired' "
                f"AND idempotency_key IN ({placeholders})",
                retired_keys,
            ):
                key = str(row[0])
                if key.startswith(_RETIRED_PREFIX):
                    retired_revisions.add(key[len(_RETIRED_PREFIX) :])
            for row in connection.execute(
                "SELECT DISTINCT revision_id FROM revision_components "
                f"WHERE session_id = ? AND revision_id IN ({placeholders})",
                [session_id, *chunk],
            ):
                revisions_with_components.add(str(row[0]))

    for turn_id in candidates:
        revision_id = revisions_by_id[turn_id]
        if revision_id not in committed_revisions:
            continue
        status, _ = turns_by_id[turn_id]
        applied_ids = steers_by_turn.get(turn_id, set())
        if not validate_state and status == "completed" and not applied_ids:
            results[turn_id] = (
                revision_id not in retired_revisions
                and revision_id in revisions_with_components
            )
            continue
        results[turn_id] = _state_allows_fork(
            connection,
            session_id=session_id,
            turn_id=turn_id,
            status=status,
            revision_id=revision_id,
            applied_ids=applied_ids,
        )
    return results


def can_fork_at_turn(
    connection,
    session_id,
    turn_id,
    *,
    validate_state=True,
):
    """Validate a settled prefix against its committed context."""
    return can_fork_turns_for_session(
        connection,
        session_id,
        (turn_id,),
        validate_state=validate_state,
    ).get(turn_id, False)
