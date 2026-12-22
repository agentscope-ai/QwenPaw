# -*- coding: utf-8 -*-
"""Project native bindings and coverage from a single transcript snapshot."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, get_args

from ...runtime.backends.handoff import PROVIDER_QUOTA

# A quota denial before any reply or tool call leaves no work to verify.
# Apply the same rule to the delivery notice, gap preview and handoff packet.
# The dispatch record itself still guards against duplicate sends.
QUOTA_WITHOUT_OUTPUT_SQL = (
    f"(json_extract(t.error_json, '$.code') IS '{PROVIDER_QUOTA}' "
    "AND NOT EXISTS (SELECT 1 FROM transcript_messages output "
    "WHERE output.session_id=t.session_id AND output.turn_id=t.turn_id "
    "AND output.role!='user'))"
)

# What is recorded of a turn on its way to a Harness, once for each phase.
DeliveryPhase = Literal[
    "prepared",
    "dispatch",
    "fallback",
    "accepted",
    "interrupted",
    "failed",
    "unread",
]
TurnColumn = Literal["t.turn_id", "e.turn_id"]


def delivery_key(turn_id: str, phase: str) -> str:
    """The unique key of what a turn recorded in this phase.

    Saved chats have these keys, so their format has to stay.
    """
    return f"delivery:{turn_id}:{phase}"


def delivery_key_sql(turn: TurnColumn, phase: DeliveryPhase) -> str:
    """The same key written in SQL, for the turn that a column names.

    Both become part of the statement, so neither may come from a request.
    """
    if turn not in get_args(TurnColumn) or phase not in get_args(
        DeliveryPhase,
    ):
        raise ValueError("a delivery key takes a known column and phase")
    return "'" + delivery_key(f"'||{turn}||'", phase) + "'"


# A clear is a record in the log. A copy made before copies kept that record
# has only the reply of the turn that cleared, which says so. That turn counts
# from its start: it is hidden too, and its own record always comes later, so
# the reply never moves the cut of a chat that has the record.
CLEAR_SEQ = (
    "SELECT MAX((SELECT COALESCE(MAX(seq),0) FROM event_log "
    "WHERE event_type='runtime.committed' "
    "AND json_extract(payload_json,'$.reason')='clear'), "
    # One pass over the replies: as a join, SQLite walks them once per turn.
    "(SELECT COALESCE(MAX((SELECT MAX(s.seq) FROM event_log s "
    "WHERE s.turn_id=cm.turn_id AND s.event_type='turn.started')),0) "
    "FROM transcript_messages cm WHERE cm.role='assistant' "
    "AND cm.superseded_at IS NULL "
    "AND json_type(cm.envelope_json,'$.metadata.context_reset')='true' "
    "AND EXISTS (SELECT 1 FROM transcript_turns ct "
    "WHERE ct.session_id=cm.session_id AND ct.turn_id=cm.turn_id "
    "AND ct.status='completed')))"
)

# Who answered a turn, from the facts of that turn alone (``e`` is its start,
# ``t`` its row). An older turn names its Harness only in the thread it
# reported. A copy up to a turn leaves that thread behind, and keeps what it
# said as the turn's ``origin``. One imported from a JSON chat has only the
# mark on the reply saved for the built-in agent: a question alone proves
# nothing. Otherwise unknown.
TURN_ORIGIN = (
    "COALESCE(json_extract(e.payload_json,'$.harness'), "
    "json_extract(e.payload_json,'$.origin'), "
    "(SELECT json_extract(b.payload_json,'$.provider') FROM event_log b "
    # ``+`` keeps SQLite from the index by type, which holds every turn.
    "WHERE b.turn_id=t.turn_id AND +b.event_type IN "
    "('provider.turn_boundary','provider.session_bound') "
    "ORDER BY b.event_type='provider.turn_boundary' DESC,b.seq DESC LIMIT 1), "
    "CASE WHEN t.turn_id LIKE 'legacy:%' THEN ("
    "SELECT NULLIF(json_extract(a.envelope_json,"
    "'$.metadata.metadata.third_party_backend'),'') FROM transcript_messages a "
    "WHERE a.session_id=t.session_id AND a.turn_id=t.turn_id "
    "AND a.role='assistant' AND a.superseded_at IS NULL "
    "ORDER BY a.ordinal DESC LIMIT 1) END)"
)

# The first message that a replacement ``r`` takes the place of in the turn
# it replaces. One that takes the turn up from a correction leaves what
# came before it. Any other replaces the turn from its question.
REPLACED_FROM = (
    "COALESCE((SELECT json_extract(s.payload_json,'$.replaces_from_ordinal') "
    "FROM event_log s WHERE s.idempotency_key='turn:'||r.turn_id||':started'),0)"
)

# The turns that a completed replacement took the place of. A statement lists
# them once, where a look for the replacement of each turn would walk all the
# turns every time: no index names what a turn replaces. A NULL among them
# would make ``NOT IN`` true of no turn.
_REPLACED_TURNS = (
    "(SELECT r.replaces_turn_id FROM transcript_turns r WHERE r.session_id=? "
    "AND r.replaces_turn_id IS NOT NULL AND r.status='completed')"
)


@dataclass(frozen=True, kw_only=True)
class HarnessResumeState:
    binding: dict | None = None
    receipt: str | None = None
    revision: str | None = None
    replacement: dict | None = None
    has_history: bool = False
    has_external_history: bool = False
    first_visit: bool = False
    diverged: bool = False
    interrupted: bool = False
    failed: bool = False
    superseded: bool = False
    legacy_codex: bool = False
    legacy_fork_parent: str | None = None
    covered: int = 0
    needs_handoff: bool = False
    injection_unconfirmed: bool = False
    # The account that the bound thread is known to have run under last.
    account: str | None = None
    history_files: dict[str, tuple[int, int, int]] = field(
        default_factory=dict,
        repr=False,
    )

    @property
    def handoff_after(self) -> int | None:
        """Zero requests the entire gap. None leaves the prompt untouched."""
        return self.covered if self.needs_handoff else None

    @property
    def thread_origin(self) -> dict | None:
        """The consent that a thread was, or is about to be, opened with.

        It holds until that thread has a receipt: a first turn that failed
        there left it without the chat's history. Only ``replacement`` asks
        for another thread.
        """
        if self.replacement:
            return self.replacement
        if self.receipt:
            return None
        return (self.binding or {}).get("replacement_origin")


def read_thread_account(
    db: sqlite3.Connection,
    harness: str,
    thread_id: str,
) -> str | None:
    """The account that a native thread is known to have run under last.

    Only a turn that the Harness acknowledged tells: its boundary, or that it
    was accepted or ended. A dispatch says what was tried. The whole log
    counts, also a turn after the one that is asked about and one before a
    clear: the thread is the same. A copy that was forked from the thread
    tells as well, by the receipt of the turn it took over. A copy also keeps
    what its source knew of each thread it took turns from. None means that
    nothing is known, as for a thread from before accounts were recorded, and
    for a copy of a copy from before copies kept it.
    """
    row = db.execute(
        "SELECT json_extract(e.payload_json,'$.namespace') FROM event_log e "
        "WHERE e.event_type IN ('provider.turn_boundary','harness.accepted',"
        "'harness.interrupted','harness.failed','provider.session_bound',"
        "'provider.thread_account') "
        "AND json_extract(e.payload_json,'$.provider')=? "
        "AND json_extract(e.payload_json,'$.namespace')!='' "
        "AND CASE WHEN e.event_type='provider.session_bound' "
        # The receipts of the thread are listed once, not for each binding.
        "THEN json_extract(e.payload_json,'$.fork_receipt') IN ("
        "SELECT json_extract(b.payload_json,'$.boundary_id') FROM event_log b "
        "WHERE b.event_type='provider.turn_boundary' "
        "AND json_extract(b.payload_json,'$.provider')=? "
        "AND json_extract(b.payload_json,'$.external_session_id')=?) "
        "ELSE json_extract(e.payload_json,'$.external_session_id')=? END "
        "ORDER BY e.seq DESC LIMIT 1",
        (harness, harness, thread_id, thread_id),
    ).fetchone()
    return row[0] if row else None


def read_harness_resume_state(
    db: sqlite3.Connection,
    session_id: str,
    harness: str,
    storage_id: str,
    store_path: Path,
) -> HarnessResumeState:
    cutoff = db.execute(CLEAR_SEQ).fetchone()[0]
    # Only completed turns establish prior use. Dispatched failures also
    # need handoff, while commands without native facts (e.g. /status)
    # can complete before the user has ever opened a thread. A turn marked
    # unread reached no model: the history waiting for its own Harness still
    # waits, and the turn itself is handed to the others like any reply.
    origins = db.execute(
        f"""
        WITH eligible_turns AS (
            SELECT
                t.turn_seq,
                t.status,
                EXISTS (
                    SELECT 1 FROM event_log u
                    WHERE u.idempotency_key =
                        {delivery_key_sql('t.turn_id', 'unread')}
                ) AS unread,
                json_extract(e.payload_json, '$.harness') IS NOT NULL AS named,
                {TURN_ORIGIN} AS origin
            FROM transcript_turns t
            JOIN event_log e ON e.turn_id = t.turn_id
            LEFT JOIN event_log d ON d.idempotency_key =
                {delivery_key_sql('t.turn_id', 'dispatch')}
            WHERE e.event_type = 'turn.started'
              AND e.seq > ?
              AND t.session_id = ?
              AND (
                  (
                      t.status = 'completed'
                      AND (
                          -- IS NOT also takes a record without the mark.
                          json_extract(d.payload_json, '$.managed_command')
                              IS NOT 1
                          OR EXISTS (
                              SELECT 1 FROM event_log p
                              WHERE p.turn_id = t.turn_id
                                AND p.event_type IN (
                                    'provider.session_bound',
                                    'provider.turn_boundary'
                                )
                          )
                      )
                  )
                  OR (
                      t.status IN ('failed', 'cancelled')
                      AND t.replaces_turn_id IS NULL
                      AND d.seq IS NOT NULL
                      AND NOT {QUOTA_WITHOUT_OUTPUT_SQL}
                  )
              )
              -- A turn that is taken up from a correction still stands. The
              -- replacements are listed once, not looked for by each turn.
              -- One NULL among them would leave no turn at all.
              AND t.turn_id NOT IN (
                  SELECT r.replaces_turn_id FROM transcript_turns r
                  WHERE r.session_id = ?
                    AND r.replaces_turn_id IS NOT NULL
                    AND r.status IN ('completed', 'running')
                    AND {REPLACED_FROM} = 0
              )
        )
        SELECT
            origin,
            MAX(
                CASE WHEN status = 'completed' AND NOT unread THEN turn_seq END
            ) AS last_completed,
            MAX(turn_seq) AS last_turn,
            -- Whether each turn that was answered names its Harness itself.
            MIN(
                CASE WHEN status = 'completed' AND NOT unread THEN named
                ELSE 1 END
            ) AS all_named
        FROM eligible_turns
        GROUP BY origin
        """,
        (cutoff, session_id, session_id),
    ).fetchall()
    latest = {
        row["origin"]: row["last_completed"]
        for row in origins
        if row["last_completed"] is not None
    }
    row = db.execute(
        "SELECT e.seq, e.payload_json FROM event_log e "
        "WHERE e.event_type='provider.session_bound' AND e.seq>? "
        "AND json_extract(e.payload_json, '$.provider')=? "
        "AND NOT EXISTS (SELECT 1 FROM transcript_turns t "
        "WHERE t.session_id=? AND t.turn_id=e.turn_id AND "
        "t.replaces_turn_id IS NOT NULL AND t.status!='completed') "
        "ORDER BY e.seq DESC LIMIT 1",
        (cutoff, harness, session_id),
    ).fetchone()
    binding = json.loads(row["payload_json"]) if row else None
    binding_seq = row["seq"] if row else cutoff
    thread_id = (binding or {}).get("external_session_id")
    receipt = (binding or {}).get("fork_receipt")
    incomplete = interrupted = failed = superseded = False
    ended_through = covered = receipt_turn = 0
    if thread_id:
        boundaries = db.execute(
            "SELECT e.payload_json, e.event_type, t.status, t.turn_seq, "
            f"t.turn_id IN {_REPLACED_TURNS} AS superseded "
            "FROM event_log e LEFT JOIN transcript_turns t "
            "ON t.turn_id=e.turn_id AND t.session_id=? "
            "WHERE e.event_type IN ('provider.turn_boundary',"
            "'harness.interrupted','harness.failed') "
            "AND e.seq>? "
            # Some plugins report a boundary at start, others only on success.
            # A confirmed stop or failure replaces the provisional start
            # boundary.
            "AND NOT EXISTS (SELECT 1 FROM event_log i "
            "WHERE e.event_type='provider.turn_boundary' "
            "AND i.idempotency_key IN ("
            f"{delivery_key_sql('e.turn_id', 'interrupted')},"
            f"{delivery_key_sql('e.turn_id', 'failed')}) "
            "AND i.seq>e.seq) "
            "AND json_extract(e.payload_json, '$.provider')=? "
            "AND (json_extract(e.payload_json, '$.external_session_id')=? OR "
            "(e.event_type='provider.turn_boundary' AND t.status='completed' "
            "AND json_extract(e.payload_json,'$.boundary_id')=?)) "
            # A boundary found later for an older turn is not the tip.
            "ORDER BY t.turn_seq, e.seq",
            (session_id, session_id, cutoff, harness, thread_id, receipt),
        )
        for boundary in boundaries:
            superseded |= bool(boundary["superseded"])
            fact = json.loads(boundary["payload_json"])
            if fact.get("external_session_id") != thread_id:
                # A fork's thread holds the turn it inherited: replacing that
                # turn diverges it. Its tip is set only by its own boundaries.
                continue
            interrupted = (
                boundary["event_type"] == "harness.interrupted"
                and boundary["status"] == "cancelled"
            )
            failed = boundary["event_type"] == "harness.failed" and (
                boundary["status"] in ("failed", "cancelled")
            )
            if interrupted or failed:
                ended_through = boundary["turn_seq"]
            else:
                incomplete |= boundary["status"] != "completed"
            receipt = fact.get("boundary_id")
            receipt_turn = boundary["turn_seq"] or 0
        # Only an acknowledged native boundary can advance this thread's coverage.
        # A fork inherits the parent's prefix through its stored fork receipt.
        covered = db.execute(
            "SELECT COALESCE(MAX(COALESCE(json_extract(e.payload_json,"
            "'$.covered_through'),t.turn_seq)),0) FROM transcript_turns t "
            "JOIN event_log e ON e.turn_id=t.turn_id "
            "WHERE t.session_id=? AND t.status='completed' AND e.seq>? "
            "AND e.event_type='provider.turn_boundary' "
            "AND json_extract(e.payload_json,'$.provider')=? AND "
            "(json_extract(e.payload_json,'$.external_session_id')=? OR "
            "json_extract(e.payload_json,'$.boundary_id')=?)",
            (
                session_id,
                cutoff,
                harness,
                thread_id,
                binding.get("fork_receipt"),
            ),
        ).fetchone()[0]
    diverged = superseded or incomplete
    # This cursor is usable only after the plugin verifies that the thread
    # still ends there. Do not inject the history that accompanied that input
    # a second time.
    if not diverged:
        covered = max(covered, ended_through)
    if harness == "qwenpaw":
        covered = latest.get(harness, 0)
    pending = db.execute(
        "SELECT payload_json FROM event_log WHERE seq>? "
        "AND event_type='harness.replacement_requested' "
        "AND json_extract(payload_json,'$.harness')=? "
        "ORDER BY seq DESC LIMIT 1",
        (binding_seq, harness),
    ).fetchone()
    last_turn = db.execute(
        "SELECT COALESCE(MAX(seq),0) FROM event_log WHERE "
        "event_type IN ('turn.completed','turn.failed','turn.cancelled')",
    ).fetchone()[0]
    revision = hashlib.sha256(
        json.dumps(
            [storage_id, harness, cutoff, binding_seq, last_turn],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode(),
    ).hexdigest()
    # Consent belongs only to the history reviewed before dispatch.
    replacement = json.loads(pending[0]) if pending else None
    if replacement and replacement.get("revision") != revision:
        replacement = None
    legacy_codex = False
    legacy_fork_parent = None
    # A thread from before accounts were recorded is trusted by its receipt.
    # A turn that names another Harness was never the thread's, and waits to
    # be handed to it. So does one that nothing ties to a Harness: upstream
    # recorded the thread of each turn that a Harness answered, and nothing
    # for the built-in agent. The plugin still verifies where the thread ends.
    if (
        harness == "codex"
        and thread_id
        and not binding.get("namespace")
        and all(
            row["origin"] in (None, "codex") or row["all_named"]
            for row in origins
        )
        and not diverged
    ):
        # The receipt answers for the turns up to it. The thread would have
        # to hold a later turn of Codex if that turn reported a boundary, or
        # if nothing proves that it added nothing: a command's mark or, for
        # an older turn, a reply saved after its binding. Upstream Codex
        # reported a boundary before any ordinary reply. A turn that is being
        # regenerated still counts until its replacement completes.
        required = db.execute(
            "SELECT COALESCE(MAX(t.turn_seq),0) FROM transcript_turns t "
            "JOIN event_log e ON t.turn_id=e.turn_id "
            "LEFT JOIN event_log d ON "
            f"d.idempotency_key={delivery_key_sql('t.turn_id', 'dispatch')} "
            "WHERE e.event_type='turn.started' AND e.seq>? AND t.session_id=? "
            "AND t.turn_seq>? AND t.status='completed' "
            f"AND {TURN_ORIGIN}='codex' "
            "AND NOT EXISTS (SELECT 1 FROM event_log u WHERE "
            f"u.idempotency_key={delivery_key_sql('t.turn_id', 'unread')}) "
            f"AND t.turn_id NOT IN {_REPLACED_TURNS} "
            "AND (EXISTS (SELECT 1 FROM event_log p WHERE p.turn_id=t.turn_id "
            "AND +p.event_type='provider.turn_boundary') OR ("
            "json_extract(d.payload_json,'$.managed_command') IS NOT 1 "
            "AND NOT EXISTS (SELECT 1 FROM event_log c JOIN event_log a "
            "ON a.turn_id=c.turn_id AND a.seq>c.seq "
            "WHERE json_extract(e.payload_json,'$.harness') IS NULL "
            "AND c.turn_id=t.turn_id AND c.event_type='provider.session_bound' "
            "AND json_extract(c.payload_json,'$.provider')='codex' "
            "AND json_extract(c.payload_json,'$.external_session_id')=? "
            "AND a.event_type='message.committed' "
            "AND json_extract(a.payload_json,'$.role')='assistant')))",
            (cutoff, session_id, covered, session_id, thread_id),
        ).fetchone()[0]
        # A chat from before turns named their Harness is known by its
        # first turn, which names none. Turns sent to another Harness since
        # do not change that.
        old_generation = db.execute(
            "SELECT 1 FROM (SELECT payload_json FROM event_log "
            "WHERE event_type='turn.started' AND seq>? ORDER BY seq LIMIT 1) "
            "WHERE json_extract(payload_json,'$.harness') IS NULL",
            (cutoff,),
        ).fetchone()
        if old_generation and not receipt:
            # An upstream fork copied its parent's boundary and then bound
            # a distinct child thread. Its first send must verify that the
            # actual child still ends at that exact inherited turn.
            fork = db.execute(
                "SELECT json_extract(b.payload_json,'$.boundary_id'), "
                "json_extract(b.payload_json,'$.external_session_id') FROM event_log f "
                "JOIN transcript_turns t ON t.turn_id=json_extract(f.payload_json,'$.turn_id') "
                "JOIN event_log b ON b.turn_id=t.turn_id "
                "WHERE f.event_type='session.forked' AND f.seq>? "
                "AND t.session_id=? AND t.status='completed' AND t.turn_seq=? "
                "AND b.event_type='provider.turn_boundary' AND b.seq>f.seq AND b.seq<? "
                "AND json_extract(b.payload_json,'$.provider')='codex' "
                "AND json_extract(b.payload_json,'$.external_session_id')<>? "
                "ORDER BY b.seq DESC LIMIT 1",
                (cutoff, session_id, required, binding_seq, thread_id),
            ).fetchone()
            if fork and fork[0]:
                receipt, covered = fork[0], required
                receipt_turn = required
                legacy_fork_parent = fork[1]
        # A command run after a gap reports a receipt and leaves the gap
        # open: the receipt answers for its turn, which is not yet covered.
        legacy_codex = bool(
            old_generation
            and receipt
            and covered
            and required <= max(covered, receipt_turn),
        )
    history_files = (
        _history_files(db, session_id, harness, cutoff, binding, store_path)
        if thread_id and not diverged
        else {}
    )
    return HarnessResumeState(
        binding=binding,
        history_files=history_files,
        legacy_codex=legacy_codex,
        legacy_fork_parent=legacy_fork_parent,
        receipt=receipt,
        diverged=diverged,
        interrupted=interrupted,
        failed=failed,
        superseded=superseded,
        revision=revision,
        first_visit=bool(latest) and harness not in latest,
        covered=covered,
        # History written into this thread by a turn that then failed may
        # or may not be there. It must not be written a second time.
        injection_unconfirmed=bool(thread_id)
        and db.execute(
            "SELECT 1 FROM transcript_turns t JOIN event_log e "
            "ON e.turn_id=t.turn_id WHERE t.session_id=? AND t.turn_seq>? "
            "AND e.seq>? AND e.event_type='harness.dispatch' "
            "AND t.status IN ('failed','cancelled') "
            "AND json_extract(e.payload_json,'$.thread_id')=? "
            "AND json_extract(e.payload_json,'$.handoff_delivery')='native' "
            # A fallback records an explicit no-write result, even when
            # the subsequent inline submission failed or was cancelled.
            "AND NOT EXISTS (SELECT 1 FROM event_log f WHERE "
            f"f.idempotency_key={delivery_key_sql('t.turn_id', 'fallback')}) "
            "LIMIT 1",
            (session_id, covered, cutoff, thread_id),
        ).fetchone()
        is not None,
        needs_handoff=any(
            row["last_turn"] > covered
            for row in origins
            if row["origin"] != harness
        ),
        replacement=replacement,
        has_history=bool(latest),
        has_external_history=any(
            row["origin"] not in (None, "qwenpaw") for row in origins
        ),
        account=read_thread_account(db, harness, thread_id)
        if thread_id
        else None,
    )


def _history_files(db, session_id, harness, cutoff, binding, store_path):
    """Only snapshots delivered to the exact verified thread may be read."""
    thread_id = binding["external_session_id"]
    history_files = {}
    snapshots = db.execute(
        "SELECT json_extract(e.payload_json,'$.handoff_file') "
        "FROM event_log e JOIN transcript_turns t ON e.turn_id=t.turn_id "
        "WHERE e.event_type='harness.dispatch' AND e.seq>? "
        "AND t.session_id=? AND (t.status='completed' OR "
        "(t.status='cancelled' AND EXISTS (SELECT 1 FROM event_log i "
        f"WHERE i.idempotency_key={delivery_key_sql('t.turn_id', 'interrupted')}))) "
        "AND json_extract(e.payload_json,'$.handoff_delivery')='file' "
        "AND json_type(e.payload_json,'$.handoff_file')='array' "
        "AND json_extract(e.payload_json,'$.harness')=? "
        "AND json_extract(e.payload_json,'$.thread_id')=? "
        "AND json_extract(e.payload_json,'$.namespace')=? "
        "AND json_extract(e.payload_json,'$.cwd')=?",
        (
            cutoff,
            session_id,
            harness,
            thread_id,
            binding.get("namespace"),
            binding.get("cwd"),
        ),
    )
    for (snapshot,) in snapshots:
        record = json.loads(snapshot)
        if len(record) != 4 or not isinstance(record[0], str):
            continue
        name, device, inode, ctime = record
        if (
            Path(name).name == name
            and name.startswith(store_path.name + ".handoff-")
            and name.endswith(".txt")
        ):
            path = store_path.absolute().with_name(name)
            history_files[str(path)] = (device, inode, ctime)
    return history_files
