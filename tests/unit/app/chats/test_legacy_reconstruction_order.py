# -*- coding: utf-8 -*-
"""Ordering of overlapping legacy JSON context and retained recall."""

from pathlib import Path
import json
import sqlite3

import pytest

from qwenpaw.app.chats import legacy_reconstruction as legacy
from qwenpaw.schemas import Message
from qwenpaw.agents.context.scroll.history import HistoryStore
from qwenpaw.agents.context.types import LogEntry
from qwenpaw.app.chats.session import DatabaseSession
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog


def _message(original_id: str, suffix: str = "") -> Message:
    return Message(
        id=original_id + suffix,
        metadata={"original_id": original_id},
    )


@pytest.mark.parametrize(
    ("recall_ids", "fallback_ids", "expected"),
    [
        (
            ["recent1", "recent2"],
            ["old1", "old2", "recent1", "recent2"],
            ["old1", "old2", "recent1", "recent2"],
        ),
        (
            ["a", "recall-only", "b"],
            ["a", "middle", "b", "tail"],
            ["a", "recall-only", "middle", "b", "tail"],
        ),
        (["a", "b"], ["b", "a"], ["a", "b"]),
        (["recall"], ["fallback"], ["recall", "fallback"]),
    ],
)
def test_overlap_anchors_keep_uncovered_groups_in_order(
    monkeypatch,
    recall_ids,
    fallback_ids,
    expected,
):
    monkeypatch.setattr(legacy, "_rows", lambda *_: [{}])
    monkeypatch.setattr(
        legacy,
        "_message_rows",
        lambda *_: [({"id": key}, {}) for key in recall_ids],
    )
    monkeypatch.setattr(legacy.Msg, "model_validate", lambda raw: raw)
    monkeypatch.setattr(
        legacy,
        "agentscope_msg_to_message",
        lambda raw: [_message(item["id"]) for item in raw],
    )
    result = legacy.read_legacy_timeline(
        path=Path("unused"),
        session_id="s",
        state={},
        fallback=[_message(key) for key in fallback_ids],
    )
    assert [msg.metadata["original_id"] for msg in result] == expected


@pytest.mark.asyncio
async def test_migration_imports_old_json_turns_before_retained_recall(
    tmp_path,
):
    """Exercise JSON, recall SQLite, migration and persisted turn ordering."""
    legacy_dir = tmp_path / "sessions"
    legacy_dir.mkdir()
    context = [
        {
            "id": f"m{i}",
            "name": "user",
            "role": "user",
            "content": [{"type": "text", "text": f"turn {i}"}],
        }
        for i in range(4)
    ]
    state = {"agent": {"state": {"context": context}}}
    (legacy_dir / "session.json").write_text(
        json.dumps(state),
        encoding="utf-8",
    )
    history = HistoryStore(tmp_path / "history.db")
    try:
        for message in context[2:]:
            history.append(
                session_id="session",
                entry=LogEntry(
                    kind="context_msg",
                    role="user",
                    content=message["content"][0]["text"],
                    blocks=message["content"],
                ),
                dedup_key=message["id"],
            )
    finally:
        history.close()
    catalog = TranscriptCatalog(tmp_path)
    session = DatabaseSession(catalog=catalog, legacy_save_dir=str(legacy_dir))
    identity = {"session_id": "session", "user_id": "", "channel": ""}
    try:
        assert await session.ensure_legacy_migrated(**identity)
        storage_id = catalog.storage_id_for(**identity)
        with sqlite3.connect(
            tmp_path / "transcripts" / f"{storage_id}.db",
        ) as db:
            rows = db.execute(
                "SELECT m.envelope_json FROM transcript_messages m "
                "JOIN transcript_turns t ON t.session_id=m.session_id "
                "AND t.turn_id=m.turn_id ORDER BY t.turn_seq, m.ordinal",
            ).fetchall()
        assert [
            json.loads(row[0])["metadata"]["original_id"] for row in rows
        ] == [
            "m0",
            "m1",
            "m2",
            "m3",
        ]
    finally:
        catalog.close()
