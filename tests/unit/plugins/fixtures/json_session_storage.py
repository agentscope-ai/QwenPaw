# -*- coding: utf-8 -*-
"""Focused SDK author fixture, not a production backend.

JSON owns live bindings, completed turns and runtime. SQLite is used only by
the public snapshot adapter during export. Unexercised features fail explicitly
instead of silently claiming support; this fixture validates the portable
write/read/export/restore boundary, not the full production storage contract.
"""

import json
from copy import deepcopy
from pathlib import Path
from threading import RLock

from qwenpaw.plugins.session_storage import (
    SESSION_STORAGE,
    RuntimeSnapshot,
    SessionStorageError,
    SessionStorageSpec,
    TranscriptMessage,
    TranscriptPage,
    open_sqlite_snapshot,
    session_storage_identity,
)


class JsonStorage:
    def __init__(self, context):
        self.path = Path(context.workspace_dir) / "provider.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self.rows = (
            json.loads(self.path.read_text()) if self.path.exists() else {}
        )

    @staticmethod
    def _key(identity):
        return json.dumps(session_storage_identity(**identity))

    def _publish(self, rows):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(rows), encoding="utf-8")
        temporary.replace(self.path)
        self.rows = rows

    def register_session(self, *, storage_id, **identity):
        key = self._key(identity)
        with self.lock:
            if key not in self.rows:
                if any(
                    row["storage_id"] == storage_id
                    for row in self.rows.values()
                ):
                    raise SessionStorageError(
                        "storage ID already belongs to another session",
                    )
                rows = deepcopy(self.rows)
                rows[key] = {
                    "storage_id": storage_id,
                    "identity": identity,
                    "turns": {},
                }
                self._publish(rows)
            return self.rows[key]["storage_id"]

    def storage_id_for(self, **identity):
        with self.lock:
            return self.rows[self._key(identity)]["storage_id"]

    def has_session(self, **identity):
        with self.lock:
            return self._key(identity) in self.rows

    def start_turn(
        self,
        *,
        turn_id,
        replaces_turn_id=None,
        created_at=None,
        **identity,
    ):
        if replaces_turn_id is not None:
            raise SessionStorageError(
                "fixture does not implement turn replacement",
            )
        with self.lock:
            rows = deepcopy(self.rows)
            turns = rows[self._key(identity)]["turns"]
            if turn_id not in turns:
                turns[turn_id] = {"created_at": created_at, "commit": None}
                self._publish(rows)

    def commit_turn(
        self,
        *,
        turn_id,
        status,
        messages,
        runtime=None,
        usage=None,
        error=None,
        finished_at=None,
        **identity,
    ):
        if status != "completed" or usage is not None or error is not None:
            raise SessionStorageError(
                "fixture only implements completed turns without usage",
            )
        if runtime is not None and set(runtime) != {"state"}:
            raise SessionStorageError(
                "fixture only implements ordinary runtime state",
            )
        commit = {
            "status": status,
            "messages": [
                [message.model_dump(mode="json"), ordinal]
                for message, ordinal in messages
            ],
            "runtime": deepcopy(runtime),
            "finished_at": finished_at,
        }
        with self.lock:
            rows = deepcopy(self.rows)
            turn = rows[self._key(identity)]["turns"][turn_id]
            if turn["commit"] is not None:
                if turn["commit"] != commit:
                    raise SessionStorageError("conflicting turn retry")
                return
            turn["commit"] = commit
            self._publish(rows)

    def get_page(
        self,
        *,
        before=None,
        after_message_id=None,
        before_message_id=None,
        limit=5,
        max_bytes=2 * 1024 * 1024,
        max_content_blocks=40,
        **identity,
    ):
        if before or after_message_id or before_message_id:
            raise SessionStorageError(
                "fixture does not implement paginated reads",
            )
        with self.lock:
            row = deepcopy(self.rows.get(self._key(identity)))
        if row is None:
            return None
        turns = list(row["turns"].values())
        if len(turns) > limit:
            raise SessionStorageError("fixture history exceeds one page")
        messages = [
            TranscriptMessage.model_validate(message)
            for turn in turns
            if turn["commit"] is not None
            for message, _ in sorted(
                turn["commit"]["messages"],
                key=lambda item: item[1],
            )
        ]
        if (
            sum(
                len(message.model_dump_json().encode()) for message in messages
            )
            > max_bytes
            or sum(len(message.content) for message in messages)
            > max_content_blocks
        ):
            raise SessionStorageError("fixture history exceeds page bounds")
        return TranscriptPage(messages, None, False, len(turns))

    def read_runtime_state(self, **identity):
        with self.lock:
            row = deepcopy(self.rows.get(self._key(identity)))
        if row is not None:
            for turn in reversed(list(row["turns"].values())):
                commit = turn["commit"]
                if commit is not None and commit["runtime"] is not None:
                    return RuntimeSnapshot(commit["runtime"]["state"], 0, None)
        return None

    def export_workspace_snapshot(self, destination):
        with self.lock:
            rows = deepcopy(self.rows)
        if any(
            turn["commit"] is None
            for row in rows.values()
            for turn in row["turns"].values()
        ):
            raise SessionStorageError("fixture cannot export running turns")
        with open_sqlite_snapshot(destination) as snapshot:
            for row in rows.values():
                identity = row["identity"]
                snapshot.register_session(
                    storage_id=row["storage_id"],
                    **identity,
                )
                for turn_id, turn in row["turns"].items():
                    snapshot.start_turn(
                        **identity,
                        turn_id=turn_id,
                        created_at=turn["created_at"],
                    )
                    commit = deepcopy(turn["commit"])
                    commit["messages"] = [
                        (TranscriptMessage.model_validate(message), ordinal)
                        for message, ordinal in commit["messages"]
                    ]
                    snapshot.commit_turn(**identity, turn_id=turn_id, **commit)

    def close(self):
        """All writes commit synchronously; no connections remain open."""

    def _unsupported(self, *args, **kwargs):
        raise SessionStorageError("operation outside the focused JSON fixture")

    # Explicit failures keep untested features visible and missing future API
    # additions detectable. No dynamic forwarding to a built-in backend.
    get_user_message_text = _unsupported
    get_user_message_page = _unsupported
    import_legacy_messages = _unsupported
    upsert_message = _unsupported
    fail_turn = _unsupported
    find_turn_for_message = _unsupported
    accept_steer = _unsupported
    apply_steers = _unsupported
    fail_steers = _unsupported
    recall_path = _unsupported
    legacy_migration_complete = _unsupported
    recover_startup_state = _unsupported
    recording_lease = _unsupported
    read_provider_state = _unsupported
    read_legacy_turn_blocks = _unsupported
    record_provider_fact = _unsupported
    ensure_session_database = _unsupported
    ensure_empty_session_database = _unsupported
    is_empty_session = _unsupported
    read_current_usage = _unsupported
    record_legacy_migration = _unsupported
    reset_incomplete_migration = _unsupported
    has_incomplete_legacy_migration = _unsupported
    write_runtime_state = _unsupported
    turn_context_exists = _unsupported
    update_runtime_state = _unsupported
    set_current_usage = _unsupported
    export_session_database = _unsupported
    restore_session_database = _unsupported
    history_steers = _unsupported
    can_fork_turn = _unsupported
    list_steers = _unsupported
    read_replay_page = _unsupported
    attach_turn_usage = _unsupported
    clone_session = _unsupported
    fork_at_turn = _unsupported
    session_message_payloads = _unsupported
    session_runtime_payloads = _unsupported
    delete_session = _unsupported
    stage_session_deletion = _unsupported
    restore_staged_session_deletion = _unsupported
    commit_staged_session_deletion = _unsupported
    begin_deletion_operation = _unsupported
    has_pending_session_deletion = _unsupported
    cleanup_deletion_target = _unsupported
    mark_deletion_mapping_deleted = _unsupported
    record_deletion_cleanup_failure = _unsupported
    finish_deletion_operation = _unsupported
    pending_deletion_operations = _unsupported
    has_pending_deletion = _unsupported
    begin_pending_fork = _unsupported
    mark_pending_fork_calling = _unsupported
    mark_pending_fork_bound = _unsupported
    finish_pending_fork = _unsupported
    pending_forks = _unsupported
    pending_fork_for = _unsupported


class Plugin:
    def register(self, ctx):
        ctx.register_extension(
            SESSION_STORAGE,
            SessionStorageSpec("json", JsonStorage),
        )


plugin = Plugin()
