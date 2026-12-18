# -*- coding: utf-8 -*-
"""Project native bindings and coverage from a single transcript snapshot."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

# A quota denial before any reply or tool call leaves no work to verify.
# Apply the same rule to the delivery notice, gap preview and handoff packet.
# The dispatch record itself still guards against duplicate sends.
QUOTA_WITHOUT_OUTPUT_SQL = (
    "(json_extract(t.error_json, '$.code') IS 'harness_provider_quota' "
    "AND NOT EXISTS (SELECT 1 FROM transcript_messages output "
    "WHERE output.session_id=t.session_id AND output.turn_id=t.turn_id "
    "AND output.role!='user'))"
)


@dataclass(frozen=True, kw_only=True)
class HarnessResumeState:
    binding: dict | None = None
    receipt: str | None = None
    revision: str | None = None
    replacement: dict | None = None
    has_history: bool = False
    first_visit: bool = False
    diverged: bool = False
    superseded: bool = False
    legacy_codex: bool = False
    legacy_fork_parent: str | None = None
    covered: int = 0
    needs_handoff: bool = False
    injection_unconfirmed: bool = False
    history_files: dict[str, tuple[int, int, int]] = field(default_factory=dict, repr=False)

    @property
    def handoff_after(self) -> int | None:
        """Zero requests the entire gap. None leaves the prompt untouched."""
        return self.covered if self.needs_handoff else None


def read_harness_resume_state(
    db: sqlite3.Connection, session_id: str, harness: str, storage_id: str, store_path: Path,
) -> HarnessResumeState:
    cutoff = db.execute(
        "SELECT COALESCE(MAX(seq), 0) FROM event_log "
        "WHERE event_type='runtime.committed' "
        "AND json_extract(payload_json, '$.reason')='clear'",
    ).fetchone()[0]
    # Official historical turns may have only a native boundary. Preserve
    # unknown provenance when neither the turn nor its boundary names a Harness.
    # Only completed turns establish prior use. Dispatched failures also
    # need handoff, while commands without native facts (e.g. /status)
    # can complete before the user has ever opened a thread.
    origins = db.execute(
        "SELECT origin, MAX(CASE WHEN status='completed' THEN turn_seq END) "
        "AS last_completed, MAX(turn_seq) AS last_turn FROM ("
        "SELECT t.turn_seq, t.status, COALESCE(json_extract(e.payload_json,'$.harness'), "
        "(SELECT json_extract(b.payload_json,'$.provider') FROM event_log b "
        "WHERE b.turn_id=t.turn_id AND b.event_type='provider.turn_boundary' "
        "ORDER BY b.seq DESC LIMIT 1)) AS origin "
        "FROM transcript_turns t JOIN event_log e ON t.turn_id=e.turn_id "
        "LEFT JOIN event_log d ON d.idempotency_key='delivery:'||t.turn_id||':dispatch' "
        "WHERE e.event_type='turn.started' AND e.seq>? AND t.session_id=? "
        "AND ((t.status='completed' AND ("
        "json_extract(d.payload_json,'$.managed_command') IS NOT 1 OR EXISTS ("
        "SELECT 1 FROM event_log p WHERE p.turn_id=t.turn_id AND "
        "p.event_type IN ('provider.session_bound','provider.turn_boundary')))) "
        "OR (t.status IN ('failed','cancelled') AND t.replaces_turn_id IS NULL "
        f"AND d.seq IS NOT NULL AND NOT {QUOTA_WITHOUT_OUTPUT_SQL})) "
        "AND NOT EXISTS (SELECT 1 FROM transcript_turns r "
        "WHERE r.session_id=t.session_id AND r.replaces_turn_id=t.turn_id "
        "AND r.status IN ('completed','running'))) GROUP BY origin",
        (cutoff, session_id),
    ).fetchall()
    latest = {
        row["origin"]: row["last_completed"]
        for row in origins
        if row["last_completed"] is not None
    }
    has_history = bool(latest)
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
    incomplete = False
    superseded = False
    if thread_id:
        boundaries = db.execute(
            "SELECT e.payload_json, t.status, EXISTS("
            "SELECT 1 FROM transcript_turns r "
            "WHERE r.session_id=t.session_id AND r.status='completed' "
            "AND r.replaces_turn_id=t.turn_id) AS superseded "
            "FROM event_log e LEFT JOIN transcript_turns t "
            "ON t.turn_id=e.turn_id AND t.session_id=? "
            "WHERE e.event_type='provider.turn_boundary' AND e.seq>? "
            "AND json_extract(e.payload_json, '$.provider')=? "
            "AND json_extract(e.payload_json, '$.external_session_id')=? "
            "ORDER BY e.seq",
            (session_id, cutoff, harness, thread_id),
        )
        for boundary in boundaries:
            superseded |= bool(boundary["superseded"])
            incomplete |= boundary["status"] != "completed"
            receipt = json.loads(boundary["payload_json"]).get(
                "boundary_id"
            )
    diverged = superseded or incomplete
    # Only an acknowledged native boundary can advance this thread's coverage.
    # A fork inherits the parent's prefix through its stored fork receipt.
    covered = 0
    if thread_id:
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
            ensure_ascii=False, separators=(",", ":"),
        ).encode()
    ).hexdigest()
    legacy_codex, legacy_fork_parent, receipt, covered = _legacy_boundary(
        db, session_id, harness, cutoff, binding_seq, binding, latest,
        diverged, receipt, covered,
    )
    history_files = (
        _history_files(db, session_id, harness, cutoff, binding, store_path)
        if thread_id and not diverged else {}
    )
    return HarnessResumeState(
        binding=binding,
        history_files=history_files,
        legacy_codex=legacy_codex,
        legacy_fork_parent=legacy_fork_parent,
        receipt=receipt,
        diverged=diverged,
        superseded=superseded,
        revision=revision,
        first_visit=bool(latest)
        and None not in latest
        and harness not in latest,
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
            "f.idempotency_key='delivery:'||t.turn_id||':fallback') "
            "LIMIT 1",
            (session_id, covered, cutoff, thread_id),
        ).fetchone()
        is not None,
        needs_handoff=any(
            row["last_turn"] > covered
            for row in origins
            if row["origin"] != harness
        ),
        replacement=json.loads(pending[0]) if pending else None,
        has_history=has_history,
    )


def _history_files(db, session_id, harness, cutoff, binding, store_path):
    """Only completed turns in this exact thread may grant snapshot access."""
    thread_id = binding["external_session_id"]
    history_files = {}
    snapshots = db.execute(
        "SELECT json_extract(e.payload_json,'$.handoff_file') "
        "FROM event_log e JOIN transcript_turns t ON e.turn_id=t.turn_id "
        "WHERE e.event_type='harness.dispatch' AND e.seq>? "
        "AND t.session_id=? AND t.status='completed' "
        "AND json_extract(e.payload_json,'$.handoff_delivery')='file' "
        "AND json_type(e.payload_json,'$.handoff_file')='array' "
        "AND json_extract(e.payload_json,'$.harness')=? "
        "AND json_extract(e.payload_json,'$.thread_id')=? "
        "AND json_extract(e.payload_json,'$.namespace')=? "
        "AND json_extract(e.payload_json,'$.cwd')=?",
        (
            cutoff, session_id, harness, thread_id,
            binding.get("namespace"), binding.get("cwd"),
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


def _legacy_boundary(
    db, session_id, harness, cutoff, binding_seq, binding, latest,
    diverged, receipt, covered,
):
    thread_id = (binding or {}).get("external_session_id")
    legacy_codex = False
    legacy_fork_parent = None
    if (
        harness == "codex"
        and thread_id
        and not binding.get("namespace")
        and set(latest) == {"codex"}
        and not diverged
    ):
        # Preview preferences and an aborted admission do not migrate the
        # chat. An actual foreign dispatch does, even if its outcome is unknown.
        old_generation = db.execute(
            "SELECT 1 FROM (SELECT payload_json FROM event_log "
            "WHERE event_type='turn.started' AND seq>? ORDER BY seq LIMIT 1) "
            "WHERE json_extract(payload_json,'$.harness') IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM event_log WHERE seq>? "
            "AND event_type='harness.dispatch' "
            "AND json_extract(payload_json,'$.harness') IS NOT 'codex')",
            (cutoff, cutoff),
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
                (cutoff, session_id, latest["codex"], binding_seq, thread_id),
            ).fetchone()
            if fork and fork[0]:
                receipt, covered = fork[0], latest["codex"]
                legacy_fork_parent = fork[1]
        legacy_codex = bool(old_generation and receipt and covered == latest["codex"])
    return legacy_codex, legacy_fork_parent, receipt, covered
