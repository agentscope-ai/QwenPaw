# -*- coding: utf-8 -*-
"""Regression tests for context identity at completed turn boundaries."""

import asyncio
import json
import sqlite3
from copy import deepcopy
from contextlib import closing
from types import SimpleNamespace
from typing import Any

import pytest
from agentscope.state import AgentState

from qwenpaw.app.chats import context_revisions
from qwenpaw.app.chats.context_revisions import (
    _OBJECT_FETCH_CHUNK,
    _read_context,
    _read_object,
    _write_context,
    _write_object,
)
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.transcript_schema import initialize_database
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.app.chats.session import DatabaseSession
from qwenpaw.hooks.session.session_hook import SessionSaveHook
from qwenpaw._session_signals import SESSION_SAVE_SUCCEEDED_KEY
from qwenpaw.runtime.runtime import Runtime
from qwenpaw.runtime.builtin_commands import _save_agent_state
from qwenpaw.schemas import AgentRequest, AgentResponse

IDENTITY = {
    "session_id": "session",
    "user_id": "user",
    "channel": "console",
}


def _saved_context(path, turn_id) -> dict[str, Any] | None:
    store = TranscriptStore(path)
    try:
        snapshot = store.read_turn_context(**IDENTITY, turn_id=turn_id)
        return snapshot.state if snapshot else None
    finally:
        store.close()


def test_turn_context_survives_clear_and_later_saves(tmp_path):
    path = tmp_path / "session.db"
    store = TranscriptStore(path)
    try:
        store.start_turn(**IDENTITY, turn_id="first")
        store.write_runtime_state(
            **IDENTITY,
            turn_id="first",
            state={"agent": {"summary": "first context"}},
        )
        assert _saved_context(path, "first") is None
        store.finish_turn(
            session_id="session",
            turn_id="first",
            status="completed",
        )
        store.write_runtime_state(
            **IDENTITY,
            state={"agent": {}},
            reset_context=True,
        )
        store.start_turn(**IDENTITY, turn_id="second")
        store.write_runtime_state(
            **IDENTITY,
            turn_id="second",
            state={"agent": {"new": True}},
        )
        store.finish_turn(
            session_id="session",
            turn_id="second",
            status="completed",
        )
        assert _saved_context(path, "first") == {
            "agent": {"summary": "first context"},
        }
        assert _saved_context(path, "second") == {"agent": {"new": True}}
    finally:
        store.close()


def test_missing_turn_snapshot_does_not_reuse_current_context(tmp_path):
    path = tmp_path / "session.db"
    store = TranscriptStore(path)
    try:
        store.write_runtime_state(**IDENTITY, state={"agent": {"old": True}})
        store.start_turn(**IDENTITY, turn_id="unsaved")
        store.finish_turn(
            session_id="session",
            turn_id="unsaved",
            status="completed",
        )
        assert _saved_context(path, "unsaved") is None
        with pytest.raises(ValueError, match="running turn"):
            store.write_runtime_state(
                **IDENTITY,
                turn_id="unsaved",
                state={"agent": {}},
            )
        snapshot = store.read_runtime_state(**IDENTITY)
        assert snapshot.state == {"agent": {"old": True}}
    finally:
        store.close()


def test_context_prefixes_and_same_turn_revisions_are_append_only(tmp_path):
    path = tmp_path / "session.db"
    store = TranscriptStore(path)
    try:
        first = {"role": "user", "content": "first"}
        second = {"role": "assistant", "content": "second"}
        store.start_turn(**IDENTITY, turn_id="one")
        store.write_runtime_state(
            **IDENTITY,
            turn_id="one",
            state={"agent": {"state": {"context": [first]}}},
        )
        store.write_runtime_state(
            **IDENTITY,
            turn_id="one",
            state={"agent": {"state": {"context": [first, second]}}},
        )
        store.finish_turn(
            session_id="session",
            turn_id="one",
            status="completed",
        )
        with closing(sqlite3.connect(path)) as connection, connection:
            assert (
                connection.execute(
                    "SELECT COUNT(*) FROM context_revisions",
                ).fetchone()[0]
                == 2
            )
            assert (
                connection.execute(
                    "SELECT COUNT(*) FROM context_nodes",
                ).fetchone()[0]
                == 2
            )
            assert (
                connection.execute(
                    "SELECT COUNT(*) FROM content_objects "
                    "WHERE codec = 'context-item-v1'",
                ).fetchone()[0]
                == 2
            )
        assert _saved_context(path, "one") == {
            "agent": {"state": {"context": [first, second]}},
        }
    finally:
        store.close()


def test_unsupported_development_schema_is_not_modified(tmp_path):
    path = tmp_path / "session.db"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE old_layout (value TEXT)")
        connection.execute("INSERT INTO old_layout VALUES ('preserve')")
    with pytest.raises(ValueError, match="unsupported conversation"):
        TranscriptStore(path)
    with closing(sqlite3.connect(path)) as connection, connection:
        assert connection.execute("SELECT * FROM old_layout").fetchone() == (
            "preserve",
        )
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'",
            ).fetchone()[0]
            == 1
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    ["completed", "cancelled", "failed", "clear"],
)
async def test_real_session_hook_commits_context_with_terminal(
    tmp_path,
    outcome,
):
    catalog = TranscriptCatalog(tmp_path)
    session = DatabaseSession(
        catalog=catalog,
        legacy_save_dir=str(tmp_path / "sessions"),
    )
    request = AgentRequest(**IDENTITY, input=[])
    recorder = TranscriptRecorder(store=catalog, request=request)
    ctx = SimpleNamespace(
        request=request,
        workspace=SimpleNamespace(session=session),
        agent=SimpleNamespace(state_dict=lambda: {"summary": "saved"}),
        agent_config=SimpleNamespace(session_persistence=True),
        session_id="session",
        mode_state={},
        extras={},
    )
    try:
        await recorder.start()
        if outcome == "clear":
            await _save_agent_state(ctx, AgentState(), reset_context=True)
        elif outcome in {"cancelled", "failed"}:
            ctx.error = (
                asyncio.CancelledError()
                if outcome == "cancelled"
                else RuntimeError("interrupted")
            )
            runtime = Runtime(workspace=ctx.workspace, app_services=None)
            # pylint: disable-next=protected-access
            await runtime._try_save_on_cancel(ctx)
        else:
            await SessionSaveHook().run(ctx)
            assert ctx.extras[SESSION_SAVE_SUCCEEDED_KEY] is False
        if outcome != "clear":
            assert catalog.read_runtime_state(**IDENTITY) is None
        response = AgentResponse(
            status="completed" if outcome == "clear" else outcome,
        )
        await recorder.observe(response)
        path = next((tmp_path / "transcripts").rglob("*.db"))
        state = _saved_context(
            path,
            request.request_context["_qwenpaw_transcript_turn_id"],
        )
        assert isinstance(state, dict)
        agent = state.get("agent")
        assert isinstance(agent, dict)
        if outcome == "clear":
            agent_state = agent.get("state")
            assert isinstance(agent_state, dict)
            assert agent_state.get("context") == []
        else:
            assert agent.get("summary") == "saved"
        assert catalog.clone_session(
            source_session_id="session",
            source_user_id="user",
            source_channel="console",
            target_session_id="fork",
            target_user_id="user",
            target_channel="console",
        )
        target = {**IDENTITY, "session_id": "fork"}
        assert catalog.read_runtime_state(**target).state == state
    finally:
        catalog.close()


def _revision_database(tmp_path):
    connection = sqlite3.connect(tmp_path / "chain.db")
    connection.row_factory = sqlite3.Row
    initialize_database(connection)
    return connection


def _chain_descriptor(connection, context):
    reference = _write_context(connection, context)
    _codec, descriptor = _read_object(connection, reference)
    return descriptor


def test_read_context_resolves_chain_in_few_statements(tmp_path):
    """A long chain must not cost one round trip per node."""
    connection = _revision_database(tmp_path)
    with closing(connection):
        context = [
            {"role": "user", "content": f"message {index}"}
            for index in range(250)
        ]
        descriptor = _chain_descriptor(connection, context)
        statements = []
        connection.set_trace_callback(statements.append)
        try:
            assert _read_context(connection, descriptor) == context
        finally:
            connection.set_trace_callback(None)
        # one recursive walk + batched object fetches
        assert (
            len(statements)
            <= 2
            + (len(context) + _OBJECT_FETCH_CHUNK - 1) // _OBJECT_FETCH_CHUNK
        )


def test_read_context_keeps_order_with_shared_items(tmp_path):
    """Identical and repeated payloads keep their positional order."""
    connection = _revision_database(tmp_path)
    with closing(connection):
        context = [
            {"role": "user", "content": "same"},
            {"role": "assistant", "content": "same"},
            {"role": "user", "content": "same"},
        ]
        descriptor = _chain_descriptor(connection, context)
        assert _read_context(connection, descriptor) == context


def test_read_context_reports_missing_node(tmp_path):
    connection = _revision_database(tmp_path)
    with closing(connection):
        context = [
            {"role": "user", "content": str(index)} for index in range(5)
        ]
        descriptor = _chain_descriptor(connection, context)
        connection.execute(
            "DELETE FROM context_nodes WHERE length = 3",
        )
        connection.commit()
        with pytest.raises(ValueError, match="context node is missing"):
            _read_context(connection, descriptor)


def test_read_context_reports_length_mismatch(tmp_path):
    connection = _revision_database(tmp_path)
    with closing(connection):
        context = [{"role": "user", "content": "one"}]
        descriptor = _chain_descriptor(connection, context)
        with pytest.raises(ValueError, match="chain length mismatch"):
            _read_context(connection, {**descriptor, "length": 2})


def test_read_context_reports_missing_object(tmp_path):
    connection = _revision_database(tmp_path)
    with closing(connection):
        context = [{"role": "user", "content": "one"}]
        descriptor = _chain_descriptor(connection, context)
        connection.execute("DELETE FROM content_objects")
        connection.commit()
        with pytest.raises(ValueError, match="revision object is missing"):
            _read_context(connection, descriptor)


def test_turn_context_exists_matches_read_turn_context(tmp_path):
    """The cheap probe agrees with the full read used by migrations."""
    path = tmp_path / "session.db"
    store = TranscriptStore(path)
    try:
        state = {
            "agent": {
                "state": {
                    "context": [
                        {"role": "user", "content": "one"},
                        {"role": "assistant", "content": "two"},
                    ],
                },
            },
        }
        store.start_turn(**IDENTITY, turn_id="legacy:1")
        store.write_runtime_state(
            **IDENTITY,
            turn_id="legacy:1",
            state=state,
            migration_approximate=True,
        )
        store.finish_turn(
            session_id="session",
            turn_id="legacy:1",
            status="completed",
        )
        assert store.turn_context_exists(
            **IDENTITY,
            turn_id="legacy:1",
        ) == (
            store.read_turn_context(**IDENTITY, turn_id="legacy:1") is not None
        )
        assert (
            store.turn_context_exists(**IDENTITY, turn_id="legacy:9") is False
        )
        assert (
            store.read_turn_context(
                **IDENTITY,
                turn_id="legacy:1",
            ).state
            == state
        )
    finally:
        store.close()


def _write_full_agent(connection, agent, **kwargs):
    return _write_object(connection, value=agent)


@pytest.mark.parametrize("legacy_base", [False, True])
@pytest.mark.parametrize("field", ["config", "scroll", "seen"])
def test_agent_numeric_keys_survive_append_rebuild_and_fork(
    tmp_path,
    monkeypatch,
    legacy_base,
    field,
):
    path = tmp_path / "numeric.db"
    states = []
    with closing(TranscriptStore(path)) as store:
        for index, values in enumerate(
            ({2: "two", 10: "ten"}, {10: "changed", 3: "three"}),
        ):
            agent = {"config": {}, "scroll": {}, "state": {"context": []}}
            if field == "seen":
                agent["state"]["middle_context"] = {
                    "qwenpaw_auto_memory_turn_state": {"seen": values},
                }
            else:
                agent[field] = {"by_step": values}
            state = {"agent": agent}
            states.append(json.loads(json.dumps(state)))
            store.start_turn(**IDENTITY, turn_id=str(index))
            with monkeypatch.context() as patch:
                if legacy_base and index == 0:
                    patch.setattr(
                        context_revisions,
                        "write_agent",
                        _write_full_agent,
                    )
                store.write_runtime_state(
                    **IDENTITY,
                    turn_id=str(index),
                    state=state,
                )
            store.finish_turn(
                session_id="session",
                turn_id=str(index),
                status="completed",
            )
            store.rebuild_projections()
            assert store.read_runtime_state(**IDENTITY).state == states[-1]
            if index == 0:
                originals = store._conn.execute(
                    "SELECT * FROM content_objects",
                ).fetchall()
        for row in originals:
            assert (
                store._conn.execute(
                    "SELECT * FROM content_objects WHERE content_hash = ?",
                    (row[0],),
                ).fetchone()
                == row
            )
        for index, expected in enumerate(states):
            assert _saved_context(path, str(index)) == expected
            with closing(TranscriptStore(tmp_path / f"child-{index}.db")) as c:
                c.fork_completed_turn_from(
                    source_path=path,
                    source_session_id="session",
                    source_chat_id="source",
                    turn_id=str(index),
                    target_session_id="session",
                    target_user_id="user",
                    target_channel="console",
                )
                c.rebuild_projections()
                assert c.read_runtime_state(**IDENTITY).state == expected


@pytest.mark.parametrize("legacy_base", [False, True])
def test_agent_delta_preserves_each_boundary_and_shares_config(
    tmp_path,
    monkeypatch,
    legacy_base,
):
    path = tmp_path / "delta.db"
    first = {
        "agent": {
            "config": {"model": "test"},
            "scroll": {"seq": {"a": 1}, "ids": ["a", "c"]},
            "state": {
                "context": [],
                "middle_context": {
                    "qwenpaw_auto_memory_turn_state": {
                        "seen": {"a": True},
                        "search": {"turn_marker": "one"},
                    },
                },
                "reply_context": {"reply_id": "one"},
            },
        },
    }
    second = deepcopy(first)
    second["agent"]["scroll"] = {
        "seq": {"a": 2, "b": 3},
        "ids": ["b", "c"],
    }
    memory = second["agent"]["state"]["middle_context"]
    memory["qwenpaw_auto_memory_turn_state"]["seen"] = {"b": None}
    memory["qwenpaw_auto_memory_turn_state"]["search"]["turn_marker"] = None
    del second["agent"]["state"]["reply_context"]["reply_id"]
    with closing(TranscriptStore(path)) as store:
        for turn, state in [("one", first), ("two", second)]:
            store.start_turn(**IDENTITY, turn_id=turn)
            with monkeypatch.context() as patch:
                if legacy_base and turn == "one":
                    patch.setattr(
                        context_revisions,
                        "write_agent",
                        _write_full_agent,
                    )
                store.write_runtime_state(
                    **IDENTITY,
                    turn_id=turn,
                    state=state,
                )
            store.finish_turn(
                session_id="session",
                turn_id=turn,
                status="completed",
            )
        assert _saved_context(path, "one") == first
        assert _saved_context(path, "two") == second
        rows = store._conn.execute(
            "SELECT c.content_hash FROM revision_components c "
            "JOIN context_revisions r USING(session_id, revision_id) "
            "WHERE c.component_key = 'agent' ORDER BY r.rowid",
        ).fetchall()
        codec, a = _read_object(store._conn, rows[0][0])
        assert codec == ("json-v1" if legacy_base else "agent-delta-v1")
        _, b = _read_object(store._conn, rows[1][0])
        assert b["parent"] == rows[0][0]
        if not legacy_base:
            assert a["shared"] == b["shared"]
        else:
            assert _read_object(store._conn, rows[0][0]) == (codec, a)
        store.write_runtime_state(**IDENTITY, state=second)
        latest = store._conn.execute(
            "SELECT content_hash FROM revision_components "
            "JOIN current_context_revision USING(session_id, revision_id) "
            "WHERE component_key = 'agent'",
        ).fetchone()[0]
        assert latest == rows[1][0]
        changed = deepcopy(second)
        changed["agent"]["config"]["model"] = "changed"
        store.write_runtime_state(**IDENTITY, state=changed)
        store.rebuild_projections()
        assert store.read_runtime_state(**IDENTITY).state == changed
        assert _saved_context(path, "one") == first
        assert _saved_context(path, "two") == second


@pytest.mark.parametrize("legacy_base", [False, True])
def test_agent_delta_linear_append_without_write_replay(
    tmp_path,
    monkeypatch,
    legacy_base,
):
    path = tmp_path / "linear.db"

    def no_replay(*args, **kwargs):
        raise AssertionError("normal write replayed the agent chain")

    with closing(TranscriptStore(path)) as store:
        if legacy_base:
            with monkeypatch.context() as patch:
                patch.setattr(
                    context_revisions,
                    "write_agent",
                    _write_full_agent,
                )
                store.write_runtime_state(
                    **IDENTITY,
                    state={"agent": {"scroll": {"ids": []}}},
                )
        sizes = []
        with monkeypatch.context() as patch:
            patch.setattr(context_revisions, "read_agent", no_replay)
            for index in range(80):
                store.write_runtime_state(
                    **IDENTITY,
                    state={
                        "agent": {
                            "scroll": {
                                "ids": [f"{n:04}" for n in range(index)],
                            },
                        },
                    },
                )
                if index in (39, 79):
                    sizes.append(
                        store._conn.execute(
                            "SELECT SUM(byte_length) FROM content_objects "
                            "WHERE codec LIKE 'agent-%'",
                        ).fetchone()[0],
                    )
        assert sizes[1] < sizes[0] * 2.2
        store.rebuild_projections()
        assert store.read_runtime_state(**IDENTITY).state["agent"] == {
            "scroll": {"ids": [f"{n:04}" for n in range(79)]},
        }


@pytest.mark.parametrize(
    "agent",
    [
        pytest.param(None),
        pytest.param({}),
        pytest.param({"scroll": None}),
        pytest.param(
            {
                "state": {"middle_context": None, "reply_context": []},
            },
        ),
    ],
)
@pytest.mark.parametrize("legacy_base", [False, True])
def test_agent_delta_preserves_absent_and_non_mapping_fields(
    tmp_path,
    agent,
    monkeypatch,
    legacy_base,
):
    with closing(TranscriptStore(tmp_path / "shape.db")) as store:
        for index, state in enumerate(
            ({"agent": agent}, {"agent": {}}, {"agent": agent}),
        ):
            with monkeypatch.context() as patch:
                if legacy_base and index == 0:
                    patch.setattr(
                        context_revisions,
                        "write_agent",
                        _write_full_agent,
                    )
                store.write_runtime_state(**IDENTITY, state=state)
            revision = store._conn.execute(
                "SELECT revision_id FROM current_context_revision",
            ).fetchone()[0]
            assert (
                context_revisions.read_revision_state(
                    store._conn,
                    session_id="session",
                    revision_id=revision,
                )
                == state
            )


@pytest.mark.parametrize("legacy_base", [False, True])
def test_agent_delta_missing_parent_fails_and_fork_is_independent(
    tmp_path,
    monkeypatch,
    legacy_base,
):
    source_path = tmp_path / "source.db"
    states = [
        {"agent": {"scroll": {"ids": ["a"]}}},
        {
            "agent": {"scroll": {"ids": ["a", "b"]}},
        },
    ]
    with closing(TranscriptStore(source_path)) as source:
        for index, state in enumerate(states):
            turn = str(index)
            source.start_turn(**IDENTITY, turn_id=turn)
            with monkeypatch.context() as patch:
                if legacy_base and index == 0:
                    patch.setattr(
                        context_revisions,
                        "write_agent",
                        _write_full_agent,
                    )
                source.write_runtime_state(
                    **IDENTITY,
                    turn_id=turn,
                    state=state,
                )
            source.finish_turn(
                session_id="session",
                turn_id=turn,
                status="completed",
            )
    child_path = tmp_path / "child.db"
    with closing(TranscriptStore(child_path)) as child:
        child.fork_completed_turn_from(
            source_path=source_path,
            source_session_id="session",
            source_chat_id="source",
            turn_id="1",
            target_session_id="session",
            target_user_id="user",
            target_channel="console",
        )
        source_path.unlink()
        child.rebuild_projections()
        for index, state in enumerate(states):
            assert (
                child.read_turn_context(
                    **IDENTITY,
                    turn_id=str(index),
                ).state
                == state
            )
        child.write_runtime_state(**IDENTITY, state={"agent": {}})
        root = child._conn.execute(
            "SELECT c.content_hash FROM revision_components c "
            "JOIN current_context_revision USING(session_id, revision_id) "
            "WHERE component_key = 'agent'",
        ).fetchone()[0]
        _, descriptor = _read_object(child._conn, root)
        child._conn.execute(
            "DELETE FROM content_objects WHERE content_hash = ?",
            (descriptor["scroll"],),
        )
        with pytest.raises(ValueError, match="missing"):
            child.rebuild_projections()


@pytest.mark.parametrize("legacy_base", [False, True])
def test_agent_delta_corruption_rejects_write_without_runtime_change(
    tmp_path,
    monkeypatch,
    legacy_base,
):
    with closing(TranscriptStore(tmp_path / "corrupt.db")) as store:
        original = {"agent": {"scroll": {"ids": ["a"]}}}
        with monkeypatch.context() as patch:
            if legacy_base:
                patch.setattr(
                    context_revisions,
                    "write_agent",
                    _write_full_agent,
                )
            store.write_runtime_state(**IDENTITY, state=original)
        store._conn.execute(
            "UPDATE content_objects SET payload = ? " "WHERE codec = ?",
            (b"{}", "json-v1" if legacy_base else "agent-delta-v1"),
        )
        store._conn.commit()
        with pytest.raises(ValueError, match="hash mismatch"):
            store.write_runtime_state(**IDENTITY, state={"agent": {}})
        assert store.read_runtime_state(**IDENTITY).state == original
        assert (
            store._conn.execute(
                "SELECT COUNT(*) FROM context_revisions",
            ).fetchone()[0]
            == 1
        )


def test_full_agent_base_reuse_and_mismatch_roll_back(tmp_path, monkeypatch):
    path = tmp_path / "full-base.db"
    state = {"agent": {"scroll": {"ids": ["old"]}}}
    with closing(TranscriptStore(path)) as store:
        with monkeypatch.context() as patch:
            patch.setattr(context_revisions, "write_agent", _write_full_agent)
            store.write_runtime_state(**IDENTITY, state=state)
        objects = store._conn.execute(
            "SELECT * FROM content_objects",
        ).fetchall()
        store.write_runtime_state(**IDENTITY, state=state)
        assert (
            store._conn.execute(
                "SELECT * FROM content_objects",
            ).fetchall()
            == objects
        )
        store.rebuild_projections()
        assert store.read_runtime_state(**IDENTITY).state == state
        # Simulate a damaged runtime/current-revision pairing.
        store._conn.execute("UPDATE session_runtime SET state_json = '{}'")
        store._conn.commit()
        revisions = store._conn.execute(
            "SELECT * FROM context_revisions",
        ).fetchall()
        with pytest.raises(ValueError, match="does not match previous"):
            store.write_runtime_state(**IDENTITY, state=state)
        assert (
            store._conn.execute(
                "SELECT * FROM context_revisions",
            ).fetchall()
            == revisions
        )
        assert store.read_runtime_state(**IDENTITY).state == {}
        assert (
            store._conn.execute(
                "SELECT * FROM content_objects",
            ).fetchall()
            == objects
        )


def test_full_base_writer_lock_and_partial_failure(tmp_path, monkeypatch):
    path = tmp_path / "locked.db"
    before = {"agent": {"scroll": {"ids": ["a"]}}}
    after = {"agent": {"scroll": {"ids": ["a", "b"]}}}
    with closing(TranscriptStore(path)) as first, closing(
        TranscriptStore(path),
    ) as second:
        second._conn.execute("PRAGMA busy_timeout=0")
        with monkeypatch.context() as patch:
            patch.setattr(context_revisions, "write_agent", _write_full_agent)
            first.write_runtime_state(**IDENTITY, state=before)
        original_write = context_revisions.write_agent
        calls = []

        def interrupted(connection, agent, **kwargs):
            result = original_write(connection, agent, **kwargs)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                second.write_runtime_state(**IDENTITY, state=after)
            calls.append(result)
            raise RuntimeError("interrupted after agent objects")

        objects = first._conn.execute(
            "SELECT * FROM content_objects",
        ).fetchall()
        with monkeypatch.context() as patch:
            patch.setattr(context_revisions, "write_agent", interrupted)
            with pytest.raises(RuntimeError, match="interrupted"):
                first.write_runtime_state(**IDENTITY, state=after)
        assert calls
        assert first.read_runtime_state(**IDENTITY).state == before
        assert (
            first._conn.execute(
                "SELECT * FROM content_objects",
            ).fetchall()
            == objects
        )
        second.write_runtime_state(**IDENTITY, state=after)
        first.write_runtime_state(**IDENTITY, state=before)
        first.rebuild_projections()
        assert first.read_runtime_state(**IDENTITY).state == before


def test_agent_root_rejects_other_valid_object_codec(tmp_path):
    with closing(TranscriptStore(tmp_path / "codec.db")) as store:
        store.write_runtime_state(**IDENTITY, state={"agent": {}})
        wrong = _write_object(
            store._conn,
            value={},
            codec="context-item-v1",
        )
        store._conn.execute(
            "UPDATE revision_components SET content_hash = ? "
            "WHERE component_key = 'agent'",
            (wrong,),
        )
        store._conn.commit()
        with pytest.raises(ValueError, match="invalid agent object codec"):
            store.rebuild_projections()
        with pytest.raises(ValueError, match="invalid agent object codec"):
            store.write_runtime_state(**IDENTITY, state={"agent": {}})
