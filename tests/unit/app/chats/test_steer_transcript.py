# -*- coding: utf-8 -*-
"""Steer ownership, atomic application and replay contracts."""

from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.schemas import Message, TextContent


@pytest.mark.parametrize(
    "invalid",
    ["retired", "components", "commit", "running", "cancelled"],
)
def test_plain_fork_hint_rejects_unready_boundary(tmp_path, invalid):
    identity = dict(session_id="s", user_id="u", channel="console")
    with closing(TranscriptStore(tmp_path / "hint.db")) as store:
        store.start_turn(**identity, turn_id="first")
        store.write_runtime_state(
            **identity,
            turn_id="first",
            state={"agent": {"state": {}}},
        )
        store.finish_turn(
            session_id="s",
            turn_id="first",
            status="cancelled" if invalid == "cancelled" else "completed",
        )
        revision = store._conn.execute(
            "SELECT revision_id FROM turn_context_revision",
        ).fetchone()[0]
        if invalid == "retired":
            store._append_fact(
                event_type="migration.state_retired",
                payload={"revision_id": revision},
                idempotency_key=f"migration:retired:{revision}",
                recorded_at="2026-12-09T00:00:00Z",
            )
        elif invalid == "components":
            store._conn.execute("DELETE FROM revision_components")
        elif invalid == "commit":
            store._conn.execute(
                "DELETE FROM event_log WHERE event_type='runtime.committed'",
            )
        elif invalid == "running":
            store._conn.execute(
                "UPDATE transcript_turns SET status='running'",
            )
        store._conn.commit()
        assert not store.can_fork_turn(**identity, turn_id="first")


def test_plain_fork_hint_does_not_bypass_actual_fork_validation(tmp_path):
    identity = dict(session_id="s", user_id="u", channel="console")
    with closing(TranscriptStore(tmp_path / "source.db")) as store:
        store.start_turn(**identity, turn_id="t")
        store.write_runtime_state(
            **identity,
            turn_id="t",
            state={"agent": {"scroll": {}}},
        )
        store.finish_turn(session_id="s", turn_id="t", status="completed")
        store._conn.execute(
            "UPDATE content_objects SET payload=? WHERE codec=?",
            (b"{}", "agent-delta-v1"),
        )
        store._conn.commit()
        assert store.can_fork_turn(**identity, turn_id="t")
        with closing(TranscriptStore(tmp_path / "child.db")) as child:
            with pytest.raises(ValueError, match="hash mismatch"):
                child.fork_completed_turn_from(
                    source_path=store.path,
                    source_session_id="s",
                    source_chat_id="chat",
                    turn_id="t",
                    target_session_id="child",
                    target_user_id="u",
                    target_channel="console",
                )
            assert (
                child._conn.execute(
                    "SELECT COUNT(*) FROM session_runtime",
                ).fetchone()[0]
                == 0
            )


def test_steer_receipt_survives_reopen_and_replays_once(tmp_path):
    path = tmp_path / "chat.db"
    store = TranscriptStore(path)
    store.start_turn(
        session_id="s",
        user_id="u",
        channel="console",
        turn_id="t",
    )
    store.upsert_message(
        session_id="s",
        turn_id="t",
        ordinal=0,
        message=Message(
            id="initial",
            role="user",
            content=[TextContent(text="ordinary input")],
        ).completed(),
    )
    receipt = store.accept_steer(
        session_id="s",
        turn_id="t",
        client_message_id="c",
        content=[{"type": "text", "text": "fix"}],
    )
    assert receipt["status"] == "accepted"
    accepted_at = receipt["created_at"]
    accepted_iso = datetime.fromtimestamp(
        accepted_at,
        timezone.utc,
    ).isoformat()
    assert (
        store.accept_steer(
            session_id="s",
            turn_id="t",
            client_message_id="c",
            content=[{"type": "text", "text": "fix"}],
        )
        == receipt
    )
    with pytest.raises(ValueError, match="conflict"):
        store.accept_steer(
            session_id="s",
            turn_id="t",
            client_message_id="c",
            content=[{"type": "text", "text": "other"}],
        )
    msg = Message(
        id=receipt["user_message_id"],
        role="user",
        content=[TextContent(text="fix")],
        sequence_number=7,
        metadata={"input_kind": "steer", "client_message_id": "c"},
    ).completed()
    with patch(
        "qwenpaw.app.chats.transcript._utc_now",
        return_value="2099-01-01T00:00:00+00:00",
    ):
        store.apply_steers(
            session_id="s",
            turn_id="t",
            messages=[(msg, 2)],
            step_index=1,
        )
    assert msg.metadata["timestamp"] == accepted_iso
    store.close()
    store = TranscriptStore(path)
    store.rebuild_projections()
    receipts = store.list_steers(session_id="s", turn_id="t")
    assert [(r["status"], r["revision"]) for r in receipts] == [("applied", 2)]
    assert (
        store.read_replay_page(
            session_id="s",
            turn_id="t",
            through=6,
            after=-1,
        )
        == []
    )
    page = store.read_replay_page(
        session_id="s",
        turn_id="t",
        through=7,
        after=-1,
    )
    recovered = store.list_steers(
        session_id="s",
        latest=True,
        include_messages=True,
    )[0]["message"]
    assert receipts[0]["created_at"] == accepted_at
    assert recovered["metadata"]["timestamp"] == accepted_iso
    assert recovered["id"] == msg.id
    assert recovered["content"][0]["text"] == "fix"
    history = store.get_page(
        session_id="s",
        user_id="u",
        channel="console",
    ).messages
    assert history[1].metadata["timestamp"] == accepted_iso
    assert (
        store._conn.execute(
            "SELECT created_at FROM transcript_messages WHERE message_id = ?",
            (msg.id,),
        ).fetchone()[0]
        == accepted_iso
    )
    assert history[0].metadata["qwenpaw_turn_state"] == {
        "status": "running",
    }
    assert store.history_steers(
        session_id="s",
        messages=history[:1],
    ) == {"t": []}
    assert (
        store.history_steers(
            session_id="s",
            messages=history[1:],
        )["t"][
            0
        ]["client_message_id"]
        == "c"
    )
    assert len(page) == 1
    assert '"fix"' in page[0][1]
    store.upsert_message(
        session_id="s",
        turn_id="t",
        ordinal=3,
        message=Message(
            id="tail",
            role="assistant",
            sequence_number=8,
            content=[TextContent(text="partial reply")],
        ).completed(),
    )
    for status in ("running", "cancelled"):
        if status == "cancelled":
            store.finish_turn(
                session_id="s",
                turn_id="t",
                status=status,
            )
        tail = store.get_page(
            session_id="s",
            user_id="u",
            channel="console",
            max_content_blocks=1,
        )
        assert tail.has_more
        expected_id = msg.id if status == "running" else "tail"
        assert [m.id for m in tail.messages] == [expected_id]
        expected = "canceled" if status == "cancelled" else "running"
        assert (
            tail.messages[0].metadata["qwenpaw_turn_state"]["status"]
            == expected
        )
    store.close()


def test_steer_apply_rolls_back_batch_on_invalid_message(tmp_path):
    store = TranscriptStore(tmp_path / "chat.db")
    store.start_turn(
        session_id="s",
        user_id="u",
        channel="console",
        turn_id="t",
    )
    receipt = store.accept_steer(
        session_id="s",
        turn_id="t",
        client_message_id="c",
        content=[{"type": "text", "text": "fix"}],
    )
    msg = Message(
        id=receipt["user_message_id"],
        role="user",
        content=[TextContent(text="fix")],
    ).completed()
    bad = Message(id="unknown", role="user", content=[]).completed()
    with pytest.raises(ValueError):
        store.apply_steers(
            session_id="s",
            turn_id="t",
            messages=[(msg, 1), (bad, 2)],
            step_index=1,
        )
    assert (
        store.list_steers(session_id="s", turn_id="t")[0]["status"]
        == "accepted"
    )
    assert (
        store.read_replay_page(
            session_id="s",
            turn_id="t",
            through=99,
            after=-1,
        )
        == []
    )
    store.recover_running_turns()
    assert (
        store.list_steers(session_id="s", turn_id="t")[0]["status"] == "failed"
    )
    assert store.list_steers(session_id="s")[0]["reason"] == "invocation_lost"
    assert (
        store.list_steers(session_id="s")[0]["created_at"]
        == receipt["created_at"]
    )
    store.close()


def test_display_rows_are_stored_together_or_not_at_all(tmp_path):
    identity = {"session_id": "s", "user_id": "u", "channel": "console"}
    with closing(TranscriptStore(tmp_path / "s.db")) as store:
        for turn in ("t", "other"):
            store.start_turn(**identity, turn_id=turn)
        good, taken = (
            Message(
                id=ident,
                role="user",
                content=[TextContent(text=ident)],
            ).completed()
            for ident in ("good", "taken")
        )
        store.record_rows(
            **identity,
            turn_id="other",
            messages=[(taken, 0)],
        )
        with pytest.raises(ValueError, match="another turn"):
            store.record_rows(
                **identity,
                turn_id="t",
                messages=[(good, 0), (taken, 1)],
            )
        owner = store.find_turn_for_message(session_id="s", message_id="good")
        assert owner is None


def test_a_receipt_comes_with_the_page_that_has_its_row(tmp_path):
    """Speech has a row before a run takes it, and may never be taken."""
    identity = {"session_id": "s", "user_id": "u", "channel": "console"}

    def row(ident, role="user", **metadata):
        content = [TextContent(text=ident)]
        message = Message(id=ident, role=role, content=content)
        message.metadata = metadata
        return message.completed()

    with closing(TranscriptStore(tmp_path / "s.db")) as store:
        store.start_turn(**identity, turn_id="t")
        said = row("said", input_kind="steer", display_only=True)
        store.record_rows(**identity, turn_id="t", messages=[(said, 0)])
        for client, shown in (("spoken", "said"), ("typed", "")):
            store.accept_steer(
                session_id="s",
                turn_id="t",
                client_message_id=client,
                content=[{"type": "text", "text": client}],
                user_message_id=shown,
            )
        store.upsert_message(
            session_id="s",
            turn_id="t",
            ordinal=1,
            message=row("answer", "assistant"),
        )
        store.fail_steers(session_id="s", turn_id="t", reason="cancelled")
        store.finish_turn(session_id="s", turn_id="t", status="cancelled")
        head, tail = store.get_page(**identity).messages

        def receipts(*messages):
            found = store.history_steers(session_id="s", messages=messages)
            return [
                (r["client_message_id"], r["status"], r["reason"])
                for r in found["t"]
            ]

        failed = [
            (name, "failed", "cancelled") for name in ("spoken", "typed")
        ]
        assert receipts(head) == failed[:1]
        # What has no row is shown where the turn ends, and only that.
        assert receipts(tail) == failed[1:]
        assert receipts(head, tail) == failed


@pytest.mark.parametrize("with_marker", [False, True])
def test_an_applied_input_is_checked_whatever_its_metadata_says(
    tmp_path,
    with_marker,
):
    identity = {"session_id": "s", "user_id": "u", "channel": "console"}
    with closing(TranscriptStore(tmp_path / "s.db")) as store:
        store.start_turn(**identity, turn_id="t")
        receipt = store.accept_steer(
            session_id="s",
            turn_id="t",
            client_message_id="c",
            content=[{"type": "text", "text": "fix"}],
        )
        msg = Message(
            id=receipt["user_message_id"],
            role="user",
            content=[TextContent(text="fix")],
            metadata={"input_kind": "steer", "display_only": True},
        ).completed()
        store.apply_steers(
            session_id="s",
            turn_id="t",
            messages=[(msg, 0)],
            step_index=1,
        )
        marker = {"turn_id": "t", "message_ids": [msg.id]}
        state = {
            "middle_context": (
                {"qwenpaw_steer_boundary": marker} if with_marker else {}
            ),
            "context": [msg.model_dump(mode="json")],
        }
        store.write_runtime_state(
            **identity,
            turn_id="t",
            state={"agent": {"state": state}},
        )
        store.finish_turn(session_id="s", turn_id="t", status="completed")
        allowed = store.can_fork_turn(session_id="s", turn_id="t")
        assert allowed is with_marker


@pytest.mark.parametrize(
    "with_marker, in_context",
    [(False, True), (True, False), (True, True)],
)
@pytest.mark.parametrize(
    "status, snapshot",
    [
        ("completed", "valid"),
        ("cancelled", "valid"),
        ("cancelled", "missing_marker"),
        ("cancelled", "open_tool"),
    ],
)
def test_fork_requires_applied_runtime_marker(
    tmp_path,
    with_marker,
    in_context,
    status,
    snapshot,
):
    store = TranscriptStore(tmp_path / "s.db")
    store.start_turn(
        session_id="s",
        user_id="u",
        channel="console",
        turn_id="t",
    )
    receipt = store.accept_steer(
        session_id="s",
        turn_id="t",
        client_message_id="c",
        content=[{"type": "text", "text": "fix"}],
    )
    msg = Message(
        id=receipt["user_message_id"],
        role="user",
        content=[TextContent(text="fix")],
        metadata={"input_kind": "steer", "steer_scope": "parent"},
    ).completed()
    store.apply_steers(
        session_id="s",
        turn_id="t",
        messages=[(msg, 1)],
        step_index=1,
    )
    state = {
        "agent": {
            "state": {
                "middle_context": {},
                "context": [msg.model_dump(mode="json")] if in_context else [],
            },
        },
    }
    if status == "cancelled":
        state["agent"]["state"]["context"].append(
            {
                "role": "user",
                "content": [{"type": "text", "text": "initial"}],
                "metadata": {
                    "qwenpaw_client_message_id": "t",
                    "qwenpaw_turn_state": {"status": "canceled"},
                },
            },
        )
    if snapshot == "missing_marker":
        state["agent"]["state"]["context"][-1]["metadata"].pop(
            "qwenpaw_turn_state",
        )
    elif snapshot == "open_tool":
        state["agent"]["state"]["context"].append(
            {
                "role": "assistant",
                "content": [{"type": "tool_call", "id": "open"}],
            },
        )
    if with_marker:
        state["agent"]["state"]["middle_context"]["qwenpaw_steer_boundary"] = {
            "turn_id": "t",
            "message_ids": [msg.id],
        }
    store.write_runtime_state(
        session_id="s",
        user_id="u",
        channel="console",
        state=state,
        turn_id="t",
    )
    assert not store.can_fork_turn(session_id="s", turn_id="t")
    store.finish_turn(session_id="s", turn_id="t", status=status)
    allowed = with_marker and in_context and snapshot == "valid"
    assert store.can_fork_turn(session_id="s", turn_id="t") is allowed
    child = TranscriptStore(tmp_path / "child.db")
    kwargs = dict(
        source_path=store.path,
        source_session_id="s",
        source_chat_id="chat",
        turn_id="t",
        target_session_id="child",
        target_user_id="u",
        target_channel="console",
    )
    if allowed:
        child.fork_completed_turn_from(**kwargs)
        assert child.list_steers(session_id="child") == []
        state = child.read_runtime_state(
            session_id="child",
            user_id="u",
            channel="console",
        )
        assert state.state["agent"]["state"]["context"][0]["id"] == msg.id
        copied = child._conn.execute(
            "SELECT envelope_json FROM transcript_messages",
        ).fetchone()[0]
        assert '"steer"' in copied
        assert "steer_scope" not in copied
    else:
        with pytest.raises(ValueError, match="consistent runtime"):
            child.fork_completed_turn_from(**kwargs)
    child.close()
    store.close()
