# -*- coding: utf-8 -*-
"""Unit tests for ``qwenpaw.app.chats.manager.ChatManager``.

Uses the real :class:`JsonChatRepository` backed by ``tmp_path`` so the
tests cover the integrated CRUD path without mocking the repo away.
"""

# pylint: disable=protected-access,redefined-outer-name,unused-argument
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.chats.models import (
    ChatGroupKind,
    ChatSpec,
    ChatUpdate,
    CRON_CHAT_GROUP_ID,
    DEFAULT_CHAT_GROUP_ID,
    SessionSource,
    SUBAGENT_CHAT_GROUP_ID,
)
from qwenpaw.app.chats.repo import (
    JsonChatRepository,
)
from qwenpaw.app.channels.schema import DEFAULT_CHANNEL


@pytest.fixture
def repo_path(tmp_path: Path) -> Path:
    return tmp_path / "chats.json"


@pytest.fixture
def manager(repo_path: Path) -> ChatManager:
    return ChatManager(repo=JsonChatRepository(repo_path))


def _make_spec(
    *,
    chat_id: str | None = None,
    session_id: str = "console:u1",
    user_id: str = "u1",
    name: str = "New Chat",
    source: SessionSource = SessionSource.chat,
) -> ChatSpec:
    kwargs = {
        "session_id": session_id,
        "user_id": user_id,
        "name": name,
        "source": source,
    }
    if chat_id is not None:
        kwargs["id"] = chat_id
    return ChatSpec(**kwargs)


# ---------------------------------------------------------------------------
# create / get / list
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("automatic", [False, True])
async def test_invalid_provider_binding_does_not_publish_chat(
    manager,
    automatic,
):
    existing = await manager.create_chat(_make_spec(name="Keep me"))
    with patch(
        "qwenpaw.app.chats.manager.register_storage_id",
        return_value="db:42",
    ):
        with pytest.raises(ValidationError):
            if automatic:
                await manager.get_or_create_chat(session_id="new", user_id="u")
            else:
                await manager.create_chat(_make_spec(session_id="new"))
    assert await manager.list_chats() == [existing]


@pytest.mark.asyncio
@pytest.mark.parametrize("automatic", [False, True])
async def test_registration_alias_preserves_existing_title(manager, automatic):
    original = await manager.create_chat(
        _make_spec(session_id="session", user_id="", name="Saved title"),
    )
    if automatic:
        registered = await manager.get_or_create_chat(
            session_id="session",
            user_id="session",
        )
    else:
        registered = await manager.create_chat(
            _make_spec(session_id="session", user_id="session"),
        )
    assert registered == original
    assert await manager.list_chats() == [original]


@pytest.mark.asyncio
async def test_get_chat_returns_none_for_missing(manager: ChatManager):
    assert await manager.get_chat("does-not-exist") is None


@pytest.mark.asyncio
async def test_create_and_get_chat_round_trip(manager: ChatManager):
    spec = _make_spec(name="Hello")

    created = await manager.create_chat(spec)

    assert created.id == spec.id
    fetched = await manager.get_chat(spec.id)
    assert fetched is not None
    assert fetched.name == "Hello"
    assert fetched.session_id == "console:u1"

    children = await asyncio.gather(
        *(
            manager.create_chat(
                _make_spec(session_id=f"fork-{index}").model_copy(
                    update={"parent_chat_id": created.id},
                ),
            )
            for index in range(2)
        ),
    )
    assert [chat.name for chat in children] == ["Hello (1)", "Hello (2)"]
    nested = await manager.create_chat(
        _make_spec(session_id="nested").model_copy(
            update={"parent_chat_id": children[0].id},
        ),
    )
    assert nested.name == "Hello (3)"
    assert (await manager.get_chat(nested.id)).name == "Hello (3)"

    renamed = await manager.patch_chat(
        children[0].id,
        ChatUpdate(name="Hello"),
    )
    assert renamed.fork_name_root_id == renamed.id
    fresh = await manager.create_chat(
        _make_spec(session_id="fresh-series").model_copy(
            update={"parent_chat_id": renamed.id},
        ),
    )
    assert fresh.name == "Hello (1)"
    assert fresh.parent_chat_id == renamed.id
    assert fresh.fork_name_root_id == renamed.id
    unchanged = await manager.patch_chat(
        fresh.id,
        ChatUpdate(name=fresh.name),
    )
    assert unchanged.fork_name_root_id == renamed.id
    next_fork = await manager.create_chat(
        _make_spec(session_id="fresh-next").model_copy(
            update={"parent_chat_id": fresh.id},
        ),
    )
    assert next_fork.name == "Hello (2)"
    assert (await manager.get_chat(nested.id)).fork_name_root_id == created.id


@pytest.mark.asyncio
async def test_create_chat_rejects_unknown_group(manager: ChatManager):
    spec = _make_spec()
    spec.group_id = "missing"

    with pytest.raises(ValueError, match="Unknown chat group: missing"):
        await manager.create_chat(spec)


@pytest.mark.asyncio
async def test_list_chats_filters_by_user_and_channel(manager: ChatManager):
    await manager.create_chat(
        _make_spec(session_id="console:alice", user_id="alice"),
    )
    await manager.create_chat(
        _make_spec(session_id="console:bob", user_id="bob"),
    )
    await manager.create_chat(
        _make_spec(session_id="discord:alice", user_id="alice"),
    )
    # Patch the discord chat onto a different channel.
    discord = (await manager.list_chats(user_id="alice"))[-1]
    discord.channel = "discord"
    await manager._repo.upsert_chat(discord)

    alice_all = await manager.list_chats(user_id="alice")
    alice_console = await manager.list_chats(
        user_id="alice",
        channel=DEFAULT_CHANNEL,
    )

    assert {c.user_id for c in alice_all} == {"alice"}
    assert len(alice_all) == 2
    assert all(c.channel == DEFAULT_CHANNEL for c in alice_console)
    assert len(alice_console) == 1


@pytest.mark.asyncio
async def test_count_chats(manager: ChatManager):
    for i in range(3):
        await manager.create_chat(_make_spec(session_id=f"s{i}"))

    assert await manager.count_chats() == 3


# ---------------------------------------------------------------------------
# get_or_create_chat
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("database_first", [False, True])
async def test_get_or_create_chat_creates_when_missing(
    manager: ChatManager,
    repo_path: Path,
    database_first: bool,
):
    storage_id = None
    if database_first:
        catalog = TranscriptCatalog(repo_path.parent)
        identity = dict(
            session_id="console:new",
            user_id="new-user",
            channel="console",
        )
        catalog.write_runtime_state(**identity, state={})
        storage_id = catalog.storage_id_for(**identity)
        catalog.close()
    spec = await manager.get_or_create_chat(
        session_id="console:new",
        user_id="new-user",
        name="auto-registered",
    )

    assert spec.session_id == "console:new"
    assert spec.user_id == "new-user"
    assert spec.name == "auto-registered"
    assert spec.source == SessionSource.chat
    assert spec.storage_id == spec.id
    if storage_id is not None:
        assert spec.id == storage_id

    # Sanity: a follow-up call returns the SAME spec (idempotent).
    again = await manager.get_or_create_chat(
        session_id="console:new",
        user_id="new-user",
    )
    assert again.id == spec.id


@pytest.mark.asyncio
async def test_get_or_create_chat_invalid_source_falls_back_to_chat(
    manager: ChatManager,
):
    spec = await manager.get_or_create_chat(
        session_id="console:x",
        user_id="u",
        source="totally-bogus",
    )

    assert spec.source == SessionSource.chat


@pytest.mark.asyncio
async def test_subagent_chat_keeps_relationship_and_default_group(
    manager: ChatManager,
):
    spec = await manager.get_or_create_chat(
        session_id="sub-worker",
        user_id="u",
        source=SessionSource.subagent,
        parent_session_id="parent-session",
        root_session_id="root-session",
    )

    assert spec.source == SessionSource.subagent
    assert spec.group_id == SUBAGENT_CHAT_GROUP_ID
    assert spec.parent_session_id == "parent-session"
    assert spec.root_session_id == "root-session"


@pytest.mark.asyncio
async def test_cron_chat_uses_fixed_cron_group(manager: ChatManager):
    spec = await manager.get_or_create_chat(
        session_id="cron-worker",
        user_id="u",
        source=SessionSource.cron,
    )

    assert spec.source == SessionSource.cron
    assert spec.group_id == CRON_CHAT_GROUP_ID


@pytest.mark.asyncio
async def test_chat_groups_support_rename_reorder_move_and_delete(
    manager: ChatManager,
):
    work = await manager.create_group("Work")
    research = await manager.create_group("Research")
    assert work.kind == ChatGroupKind.custom

    renamed = await manager.update_group(work.id, name="Projects")
    assert renamed is not None
    assert renamed.name == "Projects"

    pinned = await manager.update_group(work.id, pinned=True)
    assert pinned is not None
    assert pinned.pinned is True

    reordered = await manager.reorder_groups(
        [
            research.id,
            work.id,
            DEFAULT_CHAT_GROUP_ID,
            CRON_CHAT_GROUP_ID,
            SUBAGENT_CHAT_GROUP_ID,
        ],
    )
    assert [group.id for group in reordered] == [
        work.id,
        research.id,
        DEFAULT_CHAT_GROUP_ID,
        CRON_CHAT_GROUP_ID,
        SUBAGENT_CHAT_GROUP_ID,
    ]

    subagent = await manager.get_or_create_chat(
        session_id="sub-worker",
        user_id="u",
        source=SessionSource.subagent,
    )
    moved = await manager.patch_chat(
        subagent.id,
        ChatUpdate(group_id=work.id),
    )
    assert moved is not None
    assert moved.source == SessionSource.subagent
    assert moved.group_id == work.id

    assert await manager.delete_group(work.id) is True
    restored = await manager.get_chat(subagent.id)
    assert restored is not None
    assert restored.group_id == SUBAGENT_CHAT_GROUP_ID


@pytest.mark.asyncio
async def test_system_chat_groups_cannot_be_deleted(manager: ChatManager):
    with pytest.raises(ValueError, match="cannot be deleted"):
        await manager.delete_group(DEFAULT_CHAT_GROUP_ID)


@pytest.mark.asyncio
async def test_source_groups_are_immutable_and_must_remain_last(
    manager: ChatManager,
):
    work = await manager.create_group("Work")

    with pytest.raises(ValueError, match="cannot be changed"):
        await manager.update_group(SUBAGENT_CHAT_GROUP_ID, pinned=True)
    with pytest.raises(ValueError, match="cannot be changed"):
        await manager.update_group(CRON_CHAT_GROUP_ID, pinned=True)

    with pytest.raises(ValueError, match="must remain at the end"):
        await manager.reorder_groups(
            [
                DEFAULT_CHAT_GROUP_ID,
                SUBAGENT_CHAT_GROUP_ID,
                work.id,
                CRON_CHAT_GROUP_ID,
            ],
        )


@pytest.mark.asyncio
async def test_set_project_dir_persists_and_clears_controlled_meta(
    manager: ChatManager,
):
    spec = await manager.create_chat(_make_spec(name="Project session"))

    updated = await manager.set_project_dir(spec.id, "/project/session")

    assert updated is not None
    assert updated.meta["runtime_context"]["project_dir"] == (
        "/project/session"
    )
    persisted = await manager.get_chat(spec.id)
    assert persisted is not None
    assert persisted.meta["runtime_context"]["project_dir"] == (
        "/project/session"
    )

    cleared = await manager.set_project_dir(spec.id, None)

    assert cleared is not None
    assert "runtime_context" not in cleared.meta


# ---------------------------------------------------------------------------
# patch_chat / patch_chat_if_name_matches
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_patch_chat_merges_partial_updates(manager: ChatManager):
    spec = await manager.create_chat(_make_spec(name="before"))
    before_updated = spec.updated_at

    patched = await manager.patch_chat(
        spec.id,
        ChatUpdate(name="after", pinned=True),
    )

    assert patched is not None
    assert patched.name == "after"
    assert patched.pinned is True
    # patch_chat refreshes updated_at.
    assert patched.updated_at >= before_updated


@pytest.mark.asyncio
async def test_move_chat_preserves_updated_at(manager: ChatManager):
    work = await manager.create_group("Work")
    spec = await manager.create_chat(_make_spec())

    moved = await manager.patch_chat(
        spec.id,
        ChatUpdate(group_id=work.id),
    )

    assert moved is not None
    assert moved.group_id == work.id
    assert moved.updated_at == spec.updated_at


@pytest.mark.asyncio
async def test_patch_chat_missing_returns_none(manager: ChatManager):
    result = await manager.patch_chat("ghost", ChatUpdate(name="x"))

    assert result is None


@pytest.mark.asyncio
async def test_patch_chat_if_name_matches_applies_when_name_matches(
    manager: ChatManager,
):
    spec = await manager.create_chat(_make_spec(name="Old Title"))

    updated = await manager.patch_chat_if_name_matches(
        spec.id,
        expected_name="Old Title",
        patch=ChatUpdate(name="Auto Title"),
    )

    assert updated is not None
    assert updated.name == "Auto Title"


@pytest.mark.asyncio
async def test_patch_chat_if_name_matches_skips_on_mismatch(
    manager: ChatManager,
):
    # Simulate the race the CAS helper exists to prevent: user renamed
    # the chat between read and write, so background title generation
    # must NOT overwrite the new name.
    spec = await manager.create_chat(_make_spec(name="User Chosen"))

    result = await manager.patch_chat_if_name_matches(
        spec.id,
        expected_name="Old Default",  # stale expectation
        patch=ChatUpdate(name="Bogus Auto Title"),
    )

    assert result is None
    refreshed = await manager.get_chat(spec.id)
    assert refreshed.name == "User Chosen"


@pytest.mark.asyncio
async def test_patch_chat_if_name_matches_missing_returns_none(
    manager: ChatManager,
):
    result = await manager.patch_chat_if_name_matches(
        "ghost",
        expected_name="x",
        patch=ChatUpdate(name="y"),
    )

    assert result is None


@pytest.mark.asyncio
async def test_touch_chat_refreshes_updated_at(manager: ChatManager):
    spec = await manager.create_chat(_make_spec())
    before = spec.updated_at

    touched = await manager.touch_chat(spec.id)

    assert touched is not None
    assert touched.updated_at >= before


@pytest.mark.asyncio
async def test_mark_chat_finished_persists_newest_completion(
    manager: ChatManager,
):
    spec = await manager.create_chat(_make_spec())
    first = spec.updated_at.replace(microsecond=100)
    second = spec.updated_at.replace(microsecond=200)

    marked = await manager.mark_chat_finished(spec.id, second)
    stale = await manager.mark_chat_finished(spec.id, first)

    assert marked is not None
    assert marked.last_finished_at == second
    assert stale is not None
    assert stale.last_finished_at == second


# ---------------------------------------------------------------------------
# delete
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_chats_returns_true_when_existing(manager: ChatManager):
    spec_a = await manager.create_chat(_make_spec(session_id="a"))
    spec_b = await manager.create_chat(_make_spec(session_id="b"))

    assert await manager.delete_chats([spec_a.id]) is True

    remaining = await manager.list_chats()
    assert [c.id for c in remaining] == [spec_b.id]


@pytest.mark.asyncio
async def test_delete_chats_returns_false_when_missing(manager: ChatManager):
    assert await manager.delete_chats(["nope"]) is False


# ---------------------------------------------------------------------------
# get_chat_id_by_session
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stop_and_touch_normalize_self_user_without_crossing_users(
    manager: ChatManager,
):
    from qwenpaw.app.task_tracker import TaskTracker
    from qwenpaw.runtime.commands.control.stop_handler import (
        StopCommandHandler,
    )

    session_id = "console:shared"
    chat = await manager.create_chat(
        _make_spec(session_id=session_id, user_id=""),
    )
    other = await manager.create_chat(
        _make_spec(session_id=session_id, user_id="other"),
    )
    running = await manager.get_or_create_chat(
        session_id=session_id,
        user_id=session_id,
        channel=DEFAULT_CHANNEL,
    )
    assert running.id == chat.id
    touched = await manager.touch_chat_by_session(
        session_id,
        DEFAULT_CHANNEL,
        user_id=session_id,
    )
    assert touched.id == chat.id
    assert (
        await manager.get_chat_id_by_session(
            session_id,
            DEFAULT_CHANNEL,
            user_id="other",
        )
        == other.id
    )
    assert (
        await manager.get_chat_id_by_session(
            session_id,
            DEFAULT_CHANNEL,
            user_id="unknown",
        )
        is None
    )

    tracker = TaskTracker()

    async def stream(_):
        await asyncio.Event().wait()
        yield ""

    context = SimpleNamespace(
        args={},
        session_id=session_id,
        user_id=session_id,
        channel=SimpleNamespace(channel=DEFAULT_CHANNEL),
        workspace=SimpleNamespace(
            chat_manager=manager,
            task_tracker=tracker,
            channel_manager=SimpleNamespace(
                clear_queue=AsyncMock(return_value=0),
            ),
        ),
    )
    try:
        await tracker.attach_or_start(running.id, None, stream)
        await tracker.attach_or_start(other.id, None, stream)
        result = await StopCommandHandler().handle(context)
        assert "Task Stopped" in result
        assert await tracker.list_active_tasks() == [other.id]
    finally:
        await tracker.request_stop(running.id)
        await tracker.request_stop(other.id)


@pytest.mark.asyncio
async def test_get_chat_id_by_session_returns_none_when_no_match(
    manager: ChatManager,
):
    assert (
        await manager.get_chat_id_by_session("missing", DEFAULT_CHANNEL)
        is None
    )


@pytest.mark.asyncio
async def test_get_chat_id_by_session_returns_most_recent_match(
    manager: ChatManager,
):
    old = await manager.create_chat(
        _make_spec(session_id="console:dup", name="old"),
    )
    # Seed historical duplicate records; new creates are idempotent.
    new = _make_spec(session_id="console:dup", name="new")
    await manager._repo.upsert_chat(new)
    # Force ``new`` to be the most recent.
    await manager.patch_chat(new.id, ChatUpdate(name="new+1"))

    chat_id = await manager.get_chat_id_by_session(
        "console:dup",
        DEFAULT_CHANNEL,
    )

    assert chat_id == new.id
    assert chat_id != old.id


@pytest.mark.asyncio
async def test_touch_chat_by_session_uses_one_load_and_one_save(
    manager: ChatManager,
):
    old = await manager.create_chat(
        _make_spec(session_id="console:dup", name="old"),
    )
    latest = _make_spec(session_id="console:dup", name="latest")
    await manager._repo.upsert_chat(latest)
    latest = await manager.patch_chat(
        latest.id,
        ChatUpdate(name="latest+1"),
    )
    assert latest is not None
    before = latest.updated_at

    with (
        patch.object(
            manager._repo,
            "load",
            wraps=manager._repo.load,
        ) as load,
        patch.object(
            manager._repo,
            "save",
            wraps=manager._repo.save,
        ) as save,
    ):
        touched = await manager.touch_chat_by_session(
            "console:dup",
            DEFAULT_CHANNEL,
        )

    assert touched is not None
    assert touched.id == latest.id
    assert touched.id != old.id
    assert touched.updated_at >= before
    load.assert_awaited_once()
    save.assert_awaited_once()


@pytest.mark.asyncio
async def test_touch_chat_by_session_empty_user_disables_filter(
    manager: ChatManager,
):
    """An empty user keeps the established no-filter lookup behavior."""
    await manager.create_chat(
        _make_spec(
            session_id="console:shared",
            user_id="u1",
            name="older",
        ),
    )
    latest = await manager.create_chat(
        _make_spec(
            session_id="console:shared",
            user_id="u2",
            name="latest",
        ),
    )
    latest = await manager.patch_chat(
        latest.id,
        ChatUpdate(name="latest+1"),
    )
    assert latest is not None

    touched = await manager.touch_chat_by_session(
        "console:shared",
        DEFAULT_CHANNEL,
        user_id="",
    )

    assert touched is not None
    assert touched.id == latest.id


# ---------------------------------------------------------------------------
# Lock serializes concurrent writes.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_writes_are_serialized(manager: ChatManager):
    # If the lock works, all 10 concurrent creates land without losing
    # any spec on disk.  The bug it prevents is two writes loading the
    # same file snapshot in parallel and clobbering each other.
    specs = [_make_spec(session_id=f"sess-{i}") for i in range(10)]

    await asyncio.gather(*(manager.create_chat(s) for s in specs))

    all_ids = {c.id for c in await manager.list_chats()}
    assert all_ids == {s.id for s in specs}
