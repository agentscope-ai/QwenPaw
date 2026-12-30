# -*- coding: utf-8 -*-
"""Command-level tests for checkpoint basics."""

# pylint: disable=redefined-outer-name

from __future__ import annotations

import asyncio
import os
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.sessions import SessionRegistry
from qwenpaw.app.sessions.runtime import RunRequest
from qwenpaw.checkpoints import policy as checkpoint_policy
from qwenpaw.runtime.commands.control.checkpoint_handler import (
    CheckpointCommandHandler,
)
from qwenpaw.checkpoints.service import CheckpointService
from qwenpaw.checkpoints.policy import (
    ref_session_key,
    session_key,
)
from qwenpaw.checkpoints.models import CheckpointError
from qwenpaw.checkpoints.runtime import RUNTIME
from qwenpaw.checkpoints.repository import CheckpointRepository

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="checkpoint tests require git",
)

SESSION_ID = "session-1"
USER_ID = "user"
CHANNEL = "console"


class _Workspace:
    def __init__(self, workspace_dir: Path) -> None:
        self.workspace_dir = workspace_dir


@pytest.fixture(autouse=True)
async def _clear_checkpoint_registry():
    await RUNTIME.flush_and_close_all()
    yield
    await RUNTIME.flush_and_close_all()


@pytest.fixture
def workspace(tmp_path: Path) -> _Workspace:
    return _Workspace(tmp_path)


def _context(workspace: _Workspace, raw: str) -> SimpleNamespace:
    return SimpleNamespace(
        workspace=workspace,
        session_id=SESSION_ID,
        user_id=USER_ID,
        channel=CHANNEL,
        args={"_raw_args": raw},
    )


async def _run(workspace: _Workspace, raw: str) -> str:
    return await CheckpointCommandHandler().handle(_context(workspace, raw))


def _write_session(
    workspace_dir: Path,
    text: str,
    *,
    session_id: str = SESSION_ID,
) -> Path:
    catalog = TranscriptCatalog(workspace_dir)
    catalog.replace_runtime_state(
        session_id=session_id,
        user_id=USER_ID,
        channel=CHANNEL,
        state={
            "agent": {
                "state": {
                    "context": [
                        {
                            "id": f"msg-{text}",
                            "role": "user",
                            "content": [{"type": "text", "text": text}],
                        },
                    ],
                },
            },
        },
        context_generation=0,
        current_usage=None,
    )
    catalog.close()
    return workspace_dir


def _session_text(workspace_dir: Path, session_id: str = SESSION_ID) -> str:
    catalog = TranscriptCatalog(workspace_dir)
    snapshot = catalog.read_runtime_state(
        session_id=session_id,
        user_id=USER_ID,
        channel=CHANNEL,
    )
    catalog.close()
    assert snapshot is not None
    content = snapshot.state["agent"]["state"]["context"][-1]["content"]
    return "\n".join(block["text"] for block in content)


def _engine(workspace: _Workspace):
    return RUNTIME.get_for_workspace(workspace)


def test_session_key_is_unambiguous_and_bounded() -> None:
    left = session_key(channel="a-b", user_id="c", session_id="d")
    right = session_key(channel="a", user_id="b-c", session_id="d")
    punctuation = session_key(channel="a:b", user_id="c", session_id="d")
    repeated = session_key(channel="a--b", user_id="c", session_id="d")
    long_key = session_key(
        channel="频" * 300,
        user_id="user" * 300,
        session_id="session" * 300,
    )

    assert len({left, right, punctuation, repeated}) == 4
    assert len(long_key.encode("ascii")) <= 89
    assert long_key.rsplit("-", 1)[-1].isalnum()
    assert len(long_key.rsplit("-", 1)[-1]) == 64


def test_shadow_git_preserves_crlf_despite_user_git_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_config = tmp_path / "user.gitconfig"
    global_config.write_text("[core]\n\tautocrlf = true\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    (tmp_path / ".gitattributes").write_text(
        "*.txt text eol=lf\n",
        encoding="utf-8",
    )
    source = tmp_path / "sample.txt"
    expected = b"first\r\nsecond\r\n"
    source.write_bytes(expected)

    repository = CheckpointRepository(tmp_path)
    tree = repository.write_workspace_tree()

    assert repository.read_blob(tree, "sample.txt") == expected
    source.write_bytes(b"changed\n")
    restored, deleted = repository.restore_tree_paths(tree, {"sample.txt"})
    assert restored == ["sample.txt"]
    assert deleted == []
    assert source.read_bytes() == expected


@pytest.mark.asyncio
async def test_shadow_git_creates_snapshot_with_long_ref_path(tmp_path):
    workspace = tmp_path / ("w" * max(1, 175 - len(str(tmp_path))))
    workspace.mkdir()
    (workspace / "sample.txt").write_text("before", encoding="utf-8")
    session_id = "long-session" * 10
    _write_session(workspace, "before", session_id=session_id)
    engine = CheckpointService(workspace)
    ref = await engine.make_snapshot(
        kind="snap",
        session_id=session_id,
        user_id=USER_ID,
        channel=CHANNEL,
        name="windows-long-path",
    )
    assert len(str(engine.repository.git_dir / (ref + ".lock"))) > 260
    assert engine.repository.ref_exists(ref)


def test_config_fields_are_validated_lazily(tmp_path: Path) -> None:
    engine = CheckpointService(tmp_path)
    config = engine.repository.config_file
    previous_mtime_ns = config.stat().st_mtime_ns
    text = config.read_text(encoding="utf-8")
    config.write_text(
        text.replace("gc_keep_count = 20", 'gc_keep_count = "invalid"'),
        encoding="utf-8",
    )
    # Advance by one second so coarse timestamp resolution cannot hide the
    # change from the lazy mtime-based reload.
    stat = config.stat()
    os.utime(
        config,
        ns=(
            stat.st_atime_ns,
            max(stat.st_mtime_ns, previous_mtime_ns + 1_000_000_000),
        ),
    )

    assert engine.auto_enabled is False
    with pytest.raises(CheckpointError, match="gc.gc_keep_count"):
        _ = engine.gc_keep_count


@pytest.mark.asyncio
async def test_gc_settings_are_persisted_without_overwriting_other_sections(
    tmp_path: Path,
) -> None:
    engine = CheckpointService(tmp_path)
    await engine.set_auto_enabled(True)

    result = await engine.set_gc_settings(
        gc_keep_count=42,
        gc_keep_days=9,
        pre_restore_retention_days=5,
    )

    assert result == {
        "gc_keep_count": 42,
        "gc_keep_days": 9,
        "pre_restore_retention_days": 5,
    }
    assert engine.auto_enabled is True
    config = engine.repository.config_file.read_text(encoding="utf-8")
    assert "gc_keep_count = 42" in config
    assert "gc_keep_days = 9" in config
    assert "pre_restore_retention_days = 5" in config
    assert "enabled = true" in config


@pytest.mark.asyncio
async def test_concurrent_config_updates_preserve_both_sections(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = CheckpointService(tmp_path)
    first_write_started = threading.Event()
    release_first_write = threading.Event()
    original_write = checkpoint_policy.write_text_atomic
    call_count = 0
    count_lock = threading.Lock()

    def delayed_first_write(path, content, **kwargs) -> None:
        nonlocal call_count
        with count_lock:
            call_count += 1
            is_first = call_count == 1
        if is_first:
            first_write_started.set()
            assert release_first_write.wait(timeout=5)
        original_write(path, content, **kwargs)

    monkeypatch.setattr(
        checkpoint_policy,
        "write_text_atomic",
        delayed_first_write,
    )
    auto_task = asyncio.create_task(engine.set_auto_enabled(True))
    assert await asyncio.to_thread(first_write_started.wait, 5)
    gc_task = asyncio.create_task(
        engine.set_gc_settings(
            gc_keep_count=33,
            gc_keep_days=11,
            pre_restore_retention_days=4,
        ),
    )
    await asyncio.sleep(0.05)
    release_first_write.set()
    await asyncio.gather(auto_task, gc_task)

    assert await engine.auto_settings() == (True, 1.5)
    assert await engine.gc_settings() == {
        "gc_keep_count": 33,
        "gc_keep_days": 11,
        "pre_restore_retention_days": 4,
    }


@pytest.mark.asyncio
async def test_first_service_initialization_does_not_block_event_loop(
    workspace: _Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = threading.Event()
    release = threading.Event()
    original_init = CheckpointRepository.__init__

    def slow_init(self, workspace_dir) -> None:
        started.set()
        if not release.wait(timeout=5):
            raise RuntimeError("test initialization release timed out")
        original_init(self, workspace_dir)

    monkeypatch.setattr(CheckpointRepository, "__init__", slow_init)
    init_task = asyncio.create_task(
        RUNTIME.get_for_workspace_async(workspace),
    )
    assert await asyncio.to_thread(started.wait, 5)
    second_init_task = asyncio.create_task(
        RUNTIME.get_for_workspace_async(workspace),
    )

    heartbeats = 0
    for _ in range(5):
        await asyncio.sleep(0.01)
        heartbeats += 1

    assert heartbeats == 5
    assert not init_task.done()
    assert not second_init_task.done()
    release.set()
    service = await init_task
    second_service = await second_init_task
    assert second_service is service
    assert service.workspace_dir == workspace.workspace_dir.resolve()


@pytest.mark.asyncio
async def test_auto_command_reports_toggles_and_validates_args(
    workspace: _Workspace,
) -> None:
    status = await _run(workspace, "auto")
    assert "**Auto checkpoint: disabled**" in status

    enabled = await _run(workspace, "auto on")
    assert "**Auto checkpoint enabled**" in enabled
    assert _engine(workspace).auto_enabled is True

    disabled = await _run(workspace, "auto off")
    assert "**Auto checkpoint disabled**" in disabled
    assert _engine(workspace).auto_enabled is False

    with pytest.raises(CheckpointError, match="auto \\[on\\|off\\]"):
        await _run(workspace, "auto maybe")


@pytest.mark.asyncio
async def test_snapshot_and_timeline_cover_named_checkpoint(
    workspace: _Workspace,
) -> None:
    _write_session(workspace.workspace_dir, "first query")

    created = await _run(workspace, "snapshot manual save")
    assert "**Snapshot created**" in created
    assert "manual-save" in created

    timeline = await _run(workspace, "timeline --limit=5")
    assert "**Checkpoint timeline**" in timeline
    assert "snapshot" in timeline
    assert "manual-save" in timeline
    assert "first query" in timeline
    assert "Restore by number" in timeline

    with pytest.raises(CheckpointError, match="Unknown option"):
        await _run(workspace, "timeline --unknown")


@pytest.mark.asyncio
async def test_snapshot_accepts_windows_reserved_device_name(
    workspace: _Workspace,
) -> None:
    _write_session(workspace.workspace_dir, "reserved snapshot name")

    created = await _run(workspace, "snapshot CON.txt")

    assert "**Snapshot created**" in created
    assert "ref-CON.txt" in created


@pytest.mark.asyncio
async def test_restore_command_validates_and_preserves_file_selection(
    workspace: _Workspace,
) -> None:
    confirmation = await _run(
        workspace,
        ('restore abcdef1 --include-files --files "docs/a b.md" src/app.py'),
    )
    assert "**Confirmation required**" in confirmation
    assert '--files "docs/a b.md"' in confirmation
    assert '--files "src/app.py"' in confirmation

    selection_required = await _run(
        workspace,
        "restore abcdef1 --include-files",
    )
    assert "**File selection required**" in selection_required
    assert "--include-files --dry-run" in selection_required
    assert "--files <path...> --confirm" in selection_required

    with pytest.raises(CheckpointError, match="together with"):
        await _run(workspace, "restore abcdef1 --files src/app.py")
    with pytest.raises(CheckpointError, match="requires at least one"):
        await _run(
            workspace,
            "restore abcdef1 --include-files --files --dry-run",
        )
    with pytest.raises(CheckpointError, match="requires `--files`"):
        await _run(
            workspace,
            "restore abcdef1 --include-files --confirm",
        )


@pytest.mark.asyncio
async def test_control_restore_waits_for_active_agent(
    workspace: _Workspace,
) -> None:
    engine = _engine(workspace)
    session_path = _write_session(workspace.workspace_dir, "before")
    ref = await engine.make_auto_checkpoint(
        session_id=SESSION_ID,
        user_id=USER_ID,
        channel=CHANNEL,
        query="before",
    )
    target = engine.repository.run_git("rev-parse", ref)
    _write_session(workspace.workspace_dir, "after")
    tracker = SessionRegistry()
    workspace.sessions = tracker
    agent_started = asyncio.Event()
    release_agent = asyncio.Event()
    restore_started = asyncio.Event()
    restore_finished = asyncio.Event()
    restore_result: list[str] = []

    async def running_agent(_payload):
        agent_started.set()
        await release_agent.wait()
        yield "agent finished"

    async def restore_command(_payload):
        restore_started.set()
        restore_result.append(
            await _run(
                workspace,
                f"restore {target[:12]} --confirm",
            ),
        )
        restore_finished.set()
        yield "restore finished"

    agent_queue = tracker.start_if_idle(
        "running-agent",
        RunRequest(None, running_agent, owner=object()),
    ).events.subscribe()
    await asyncio.wait_for(agent_started.wait(), timeout=1)
    restore_queue = tracker.start_if_idle(
        "restore-command",
        RunRequest(None, restore_command, owner=object()),
    ).events.subscribe()
    await asyncio.wait_for(restore_started.wait(), timeout=1)
    for _ in range(100):
        if not engine.query_gate.is_set():
            break
        await asyncio.sleep(0.01)

    assert _session_text(session_path) == "after"
    assert not restore_finished.is_set()
    assert not engine.query_gate.is_set()

    release_agent.set()
    await asyncio.wait_for(restore_finished.wait(), timeout=30)
    async for _ in agent_queue.events():
        pass
    async for _ in restore_queue.events():
        pass

    assert "**Restore complete**" in restore_result[0]
    assert _session_text(session_path) == "before"
    assert engine.query_gate.is_set()
    assert not engine.maintenance_lock.locked()
    assert not engine.lock.locked()
    assert await tracker.snapshot_active_tasks() == {}


@pytest.mark.asyncio
async def test_gc_requires_confirmation_and_compacts_auto_checkpoints(
    workspace: _Workspace,
) -> None:
    engine = _engine(workspace)
    for index in range(3):
        _write_session(workspace.workspace_dir, f"query {index}")
        await engine.make_auto_checkpoint(
            session_id=SESSION_ID,
            user_id=USER_ID,
            channel=CHANNEL,
            query=f"query {index}",
        )
    _write_session(workspace.workspace_dir, "manual")
    await engine.snapshot(
        session_id=SESSION_ID,
        user_id=USER_ID,
        channel=CHANNEL,
        message="keep me",
    )

    confirmation = await _run(workspace, "gc --compact")
    assert "**Confirmation required**" in confirmation
    assert "/checkpoint gc --compact --dry-run" in confirmation

    preview = await _run(workspace, "gc --compact --dry-run")
    assert "**Checkpoint cleanup preview**" in preview
    assert "Would remove" in preview

    before = await engine.timeline(
        session_id=SESSION_ID,
        user_id=USER_ID,
        channel=CHANNEL,
        include_all=True,
    )
    assert sum(entry.kind == "auto" for entry in before) == 3

    applied = await _run(workspace, "gc --compact --confirm")
    assert "**Checkpoint cleanup complete**" in applied
    assert engine._compaction is not None
    await asyncio.to_thread(engine._compaction.join, 10)
    assert not engine._compacting

    after = await engine.timeline(
        session_id=SESSION_ID,
        user_id=USER_ID,
        channel=CHANNEL,
        include_all=True,
    )
    assert sum(entry.kind == "auto" for entry in after) == 0
    assert any(
        entry.kind == "snap" and entry.name == "keep-me" for entry in after
    )


@pytest.mark.asyncio
async def test_workspace_gc_applies_keep_count_per_session(
    tmp_path: Path,
) -> None:
    engine = CheckpointService(tmp_path)
    session_ids = ("session-a", "session-b")
    expected_keys = {
        session_key(
            channel=CHANNEL,
            user_id=USER_ID,
            session_id=session_id,
        )
        for session_id in session_ids
    }
    for session_id in session_ids:
        for index in range(3):
            query = f"{session_id}-{index}"
            _write_session(
                tmp_path,
                query,
                session_id=session_id,
            )
            await engine.make_auto_checkpoint(
                session_id=session_id,
                user_id=USER_ID,
                channel=CHANNEL,
                query=query,
            )

    retained = await engine.gc(
        session_id="console",
        user_id="console",
        channel="console",
        all_sessions=True,
        dry_run=True,
        keep_count=2,
        keep_days=0,
    )
    retained_by_session = {
        key: [ref for ref in retained.kept_refs if ref_session_key(ref) == key]
        for key in expected_keys
    }
    deleted_by_session = {
        key: [
            ref for ref in retained.deleted_refs if ref_session_key(ref) == key
        ]
        for key in expected_keys
    }

    assert {key: len(refs) for key, refs in retained_by_session.items()} == {
        key: 2 for key in expected_keys
    }
    assert {key: len(refs) for key, refs in deleted_by_session.items()} == {
        key: 1 for key in expected_keys
    }

    compacted = await engine.gc(
        session_id="console",
        user_id="console",
        channel="console",
        all_sessions=True,
        compact=True,
        dry_run=True,
    )
    assert {
        key: sum(ref_session_key(ref) == key for ref in compacted.kept_refs)
        for key in expected_keys
    } == {key: 1 for key in expected_keys}
    assert {
        key: sum(ref_session_key(ref) == key for ref in compacted.deleted_refs)
        for key in expected_keys
    } == {key: 2 for key in expected_keys}


@pytest.mark.asyncio
async def test_session_gc_only_computes_current_session_head(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = CheckpointService(tmp_path)
    for session_id in ("session-a", "session-b"):
        _write_session(tmp_path, session_id, session_id=session_id)
        await engine.make_auto_checkpoint(
            session_id=session_id,
            user_id=USER_ID,
            channel=CHANNEL,
            query=session_id,
        )

    current_key = session_key(
        channel=CHANNEL,
        user_id=USER_ID,
        session_id="session-a",
    )
    computed_keys: list[str] = []
    original_head_for_records = getattr(engine, "_head_for_records")

    def recording_head_for_records(key, records):
        computed_keys.append(key)
        return original_head_for_records(key, records)

    monkeypatch.setattr(
        engine,
        "_head_for_records",
        recording_head_for_records,
    )
    await engine.gc(
        session_id="session-a",
        user_id=USER_ID,
        channel=CHANNEL,
        dry_run=True,
        keep_count=0,
        keep_days=0,
    )

    assert computed_keys == [current_key]


@pytest.mark.asyncio
async def test_reset_requires_confirm_and_reinitializes_checkpoint_store(
    workspace: _Workspace,
) -> None:
    _write_session(workspace.workspace_dir, "before reset")
    await _run(workspace, "auto on")
    await _run(workspace, "snapshot reset target")
    assert _engine(workspace).auto_enabled is True

    prompt = await _run(workspace, "reset")
    assert "**Reset checkpoint data?**" in prompt
    assert "reset --confirm" in prompt

    reset = await _run(workspace, "reset --confirm")
    assert "**Checkpoint data reset**" in reset
    assert _engine(workspace).auto_enabled is False

    timeline = await _run(workspace, "timeline")
    assert "No checkpoints found for this session" in timeline


@pytest.mark.asyncio
async def test_snapshot_reuses_index_and_timeline_batches_git_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = CheckpointService(tmp_path)
    _write_session(tmp_path, "first")
    await engine.make_auto_checkpoint(
        session_id=SESSION_ID,
        user_id=USER_ID,
        channel=CHANNEL,
        query="first",
    )

    calls: list[tuple[str, ...]] = []
    original_run_git = engine.repository.run_git

    def recording_run_git(
        *args: str,
        input_text: str | None = None,
        input_bytes: bytes | None = None,
    ) -> str:
        calls.append(args)
        return original_run_git(
            *args,
            input_text=input_text,
            input_bytes=input_bytes,
        )

    monkeypatch.setattr(engine.repository, "run_git", recording_run_git)
    _write_session(tmp_path, "second")
    await engine.make_auto_checkpoint(
        session_id=SESSION_ID,
        user_id=USER_ID,
        channel=CHANNEL,
        query="second",
    )
    assert not any(call[:2] == ("read-tree", "--empty") for call in calls)

    calls.clear()
    entries = await engine.timeline(
        session_id=SESSION_ID,
        user_id=USER_ID,
        channel=CHANNEL,
    )
    assert len(entries) == 2
    assert sum(call[0] == "for-each-ref" for call in calls) == 1
    assert not any(call[0] in {"log", "show"} for call in calls)


@pytest.mark.asyncio
async def test_retention_gc_runs_bounded_auto_gc_only_after_deleting_refs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = CheckpointService(tmp_path)
    _write_session(tmp_path, "permanent")
    await engine.snapshot(
        session_id=SESSION_ID,
        user_id=USER_ID,
        channel=CHANNEL,
        message="permanent",
    )
    calls: list[tuple[str, ...]] = []
    original_run_git = engine.repository.run_git

    def recording_run_git(
        *args: str,
        input_text: str | None = None,
        input_bytes: bytes | None = None,
    ) -> str:
        calls.append(args)
        return original_run_git(
            *args,
            input_text=input_text,
            input_bytes=input_bytes,
        )

    monkeypatch.setattr(engine.repository, "run_git", recording_run_git)
    result = await engine.gc(
        session_id=SESSION_ID,
        user_id=USER_ID,
        channel=CHANNEL,
    )
    assert result.deleted_refs == ()
    assert not any("gc" in call for call in calls)

    identity = dict(session_id=SESSION_ID, user_id=USER_ID, channel=CHANNEL)
    for query in ("expired", "head"):
        await engine.make_auto_checkpoint(query=query, **identity)
    config = engine.repository.config_file
    config.write_text("[gc]\npack_threads = 0\n", encoding="utf-8")
    engine.policy.reload(force=True)
    with pytest.raises(CheckpointError, match="gc.pack_threads"):
        await engine.gc(keep_count=0, keep_days=0, **identity)

    # Older workspaces have no packing options. The expired ref still exists.
    config.write_text("[gc]\n", encoding="utf-8")
    engine.policy.reload(force=True)
    calls.clear()
    result = await engine.gc(keep_count=0, keep_days=0, **identity)
    assert len(result.deleted_refs) == 1
    assert [call for call in calls if "gc" in call] == [
        (
            "-c",
            "pack.threads=1",
            "-c",
            "pack.windowMemory=128m",
            "gc",
            "--auto",
        ),
    ]


@pytest.mark.asyncio
async def test_compact_gc_reclaims_expired_packed_garbage_in_background(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = CheckpointService(tmp_path)
    git = engine.repository.run_git
    engine.repository.config_file.write_text(
        "[gc]\npack_threads = 2\npack_window_memory_mb = 64\n",
        encoding="utf-8",
    )
    engine.policy.reload(force=True)
    identity = dict(session_id=SESSION_ID, user_id=USER_ID, channel=CHANNEL)
    expired = git("hash-object", "-w", "--stdin", input_text="expired")
    git("update-ref", "refs/test/expired", expired)
    git("repack", "-a", "-d")
    git("update-ref", "-d", "refs/test/expired")
    month_ago = time.time() - 30 * 86_400
    for pack in (engine.repository.git_dir / "objects/pack").glob("*.pack"):
        os.utime(pack, (month_ago, month_ago))
    recent = git("hash-object", "-w", "--stdin", input_text="recent")

    started, release = threading.Event(), threading.Event()
    calls = []

    def slow_git(*args, **kwargs):
        if "gc" in args:
            calls.append((args, kwargs))
            started.set()
            assert release.wait(10)
        return git(*args, **kwargs)

    monkeypatch.setattr(engine.repository, "run_git", slow_git)
    await engine.gc(compact=True, dry_run=True, **identity)
    assert engine._compaction is None
    try:
        result = await engine.gc(compact=True, **identity)
        assert not result.deleted_refs
        assert await asyncio.to_thread(started.wait, 5)
        assert await engine.graph_entries() == []
        await engine.gc(compact=True, **identity)
        with pytest.raises(CheckpointError, match="compaction"):
            await engine.reset()
    finally:
        release.set()
        assert engine._compaction is not None
        await asyncio.to_thread(engine._compaction.join, 10)
    assert not engine._compacting
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args == (
        "-c",
        "pack.threads=2",
        "-c",
        "pack.windowMemory=64m",
        "gc",
    )
    assert kwargs["timeout"] is None
    objects = git(
        "cat-file",
        "--batch-all-objects",
        "--batch-check=%(objectname)",
    )
    assert {expired, recent} & set(objects.split()) == {recent}
    git("fsck", "--full", "--strict")


def test_gc_preserves_stricter_shadow_git_limits(tmp_path: Path) -> None:
    engine = CheckpointService(tmp_path)
    git = engine.repository.run_git
    git("config", "pack.threads", "0")
    git("config", "pack.windowMemory", "32m")
    assert engine._gc_command() == ("-c", "pack.threads=1", "gc")


_GC_CALL = {
    "session_id": SESSION_ID,
    "user_id": USER_ID,
    "channel": CHANNEL,
}


async def _seed_auto_checkpoints(
    engine: CheckpointService,
    tmp_path: Path,
    count: int,
) -> None:
    for index in range(count):
        _write_session(tmp_path, f"query {index}")
        await engine.make_auto_checkpoint(
            **_GC_CALL,
            query=f"query {index}",
        )


def _record_git_calls(
    monkeypatch: pytest.MonkeyPatch,
    repository: CheckpointRepository,
) -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []
    original_run_git = repository.run_git

    def recording_run_git(
        *args: str,
        input_text: str | None = None,
        input_bytes: bytes | None = None,
    ) -> str:
        calls.append(args)
        return original_run_git(
            *args,
            input_text=input_text,
            input_bytes=input_bytes,
        )

    monkeypatch.setattr(repository, "run_git", recording_run_git)
    return calls


def test_repository_size_kb_sums_loose_packed_and_garbage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = CheckpointRepository(tmp_path)

    def fake_run_git(*args: str, **kwargs: object) -> str:
        return (
            "count: 2\n"
            "size: 2048\n"
            "in-pack: 3\n"
            "size-pack: 5120\n"
            "packs: 1\n"
            "size-garbage: 9999\n"
        )

    monkeypatch.setattr(repository, "run_git", fake_run_git)
    assert repository.repository_size_kb() == 17167


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("over_limit", "expect_gc"),
    [(True, False), (False, True)],
)
async def test_automatic_gc_respects_repo_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    over_limit: bool,
    expect_gc: bool,
) -> None:
    engine = CheckpointService(tmp_path)
    await _seed_auto_checkpoints(engine, tmp_path, 2)
    calls = _record_git_calls(monkeypatch, engine.repository)
    limit_kb = engine.gc_auto_max_repo_mb * 1024
    monkeypatch.setattr(
        engine.repository,
        "repository_size_kb",
        lambda: limit_kb + (1 if over_limit else 0),
    )
    result = await engine.gc(
        **_GC_CALL,
        keep_count=1,
        keep_days=0,
        automatic=True,
    )
    assert result.deleted_refs
    assert any(call[0] == "update-ref" for call in calls)
    if expect_gc:
        assert any(call[-2:] == ("gc", "--auto") for call in calls)
    else:
        assert not any("gc" in call for call in calls)


@pytest.mark.asyncio
async def test_manual_gc_ignores_auto_repo_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = CheckpointService(tmp_path)
    await _seed_auto_checkpoints(engine, tmp_path, 2)
    calls = _record_git_calls(monkeypatch, engine.repository)
    limit_kb = engine.gc_auto_max_repo_mb * 1024
    monkeypatch.setattr(
        engine.repository,
        "repository_size_kb",
        lambda: limit_kb + 1,
    )
    await engine.gc(**_GC_CALL, keep_count=1, keep_days=0)
    assert any(call[-2:] == ("gc", "--auto") for call in calls)


@pytest.mark.asyncio
async def test_invalid_gc_config_is_rejected_before_refs_are_deleted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = CheckpointService(tmp_path)
    await _seed_auto_checkpoints(engine, tmp_path, 2)
    config = engine.repository.config_file
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "auto_max_repo_mb = 2048",
            "auto_max_repo_mb = 0",
        ),
        encoding="utf-8",
    )
    engine.policy.reload(force=True)
    calls = _record_git_calls(monkeypatch, engine.repository)
    with pytest.raises(CheckpointError, match=r"gc\.auto_max_repo_mb"):
        await engine.gc(
            **_GC_CALL,
            keep_count=1,
            keep_days=0,
            automatic=True,
        )
    assert not any(call[0] == "update-ref" for call in calls)


@pytest.mark.asyncio
async def test_maintenance_status_reports_repository_size_and_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = CheckpointService(tmp_path)
    size = [4096 * 1024]
    monkeypatch.setattr(
        engine.repository,
        "repository_size_kb",
        lambda: size[0],
    )
    assert await engine.maintenance_status() == {
        "maintenance_recommended": True,
        "repository_size_mb": 4096,
    }
    async with engine.maintenance_lock:
        task = asyncio.create_task(engine.maintenance_status())
        await asyncio.sleep(0)
        assert not task.done()
    assert await task == {
        "maintenance_recommended": True,
        "repository_size_mb": 4096,
    }
    limit_kb = engine.gc_auto_max_repo_mb * 1024
    size[0] = limit_kb
    assert await engine.maintenance_status() == {
        "maintenance_recommended": False,
        "repository_size_mb": engine.gc_auto_max_repo_mb,
    }
    size[0] = limit_kb + 1
    assert await engine.maintenance_status() == {
        "maintenance_recommended": True,
        "repository_size_mb": engine.gc_auto_max_repo_mb + 1,
    }


@pytest.mark.asyncio
async def test_automatic_gc_can_be_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = CheckpointService(tmp_path)
    await _seed_auto_checkpoints(engine, tmp_path, 2)
    config = engine.repository.config_file
    previous_mtime_ns = config.stat().st_mtime_ns
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "auto_enabled = true",
            "auto_enabled = false",
        ),
        encoding="utf-8",
    )
    stat = config.stat()
    os.utime(
        config,
        ns=(
            stat.st_atime_ns,
            max(stat.st_mtime_ns, previous_mtime_ns + 1_000_000_000),
        ),
    )
    calls = _record_git_calls(monkeypatch, engine.repository)
    result = await engine.gc(
        **_GC_CALL,
        keep_count=1,
        keep_days=0,
        automatic=True,
    )
    assert result.deleted_refs
    assert engine.repository.ref_exists(result.deleted_refs[0]) is False
    assert any(call[0] == "update-ref" for call in calls)
    assert not any("gc" in call for call in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "default", "invalid"),
    [
        ("auto_enabled", "true", '"invalid"'),
        ("auto_max_repo_mb", "2048", "0"),
    ],
)
async def test_gc_auto_settings_reject_invalid_config(
    tmp_path: Path,
    key: str,
    default: str,
    invalid: str,
) -> None:
    engine = CheckpointService(tmp_path)
    config = engine.repository.config_file
    text = config.read_text(encoding="utf-8")
    assert f"{key} = {default}" in text
    config.write_text(
        text.replace(f"{key} = {default}", f"{key} = {invalid}", 1),
        encoding="utf-8",
    )
    rescued = CheckpointService(tmp_path)
    with pytest.raises(CheckpointError, match=rf"gc\.{key}"):
        await rescued.maintenance_status()


@pytest.mark.asyncio
async def test_runtime_auto_snapshot_passes_automatic_gc_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = SimpleNamespace(
        workspace_dir=tmp_path,
        auto_settings=AsyncMock(return_value=(True, 0.01)),
        make_auto_checkpoint=AsyncMock(return_value="refs/auto/key/1"),
        gc=AsyncMock(),
    )
    key = str(tmp_path)
    monkeypatch.setattr(
        RUNTIME,
        "get_for_workspace_async",
        AsyncMock(return_value=service),
    )
    monkeypatch.setitem(RUNTIME._services, key, service)
    monkeypatch.setitem(
        RUNTIME._last_auto_gc,
        key,
        time.monotonic() - 1000.0,
    )
    captured: dict[str, object] = {}

    def capture_schedule(_key: str, factory, delay: float | None = None):
        captured["factory"] = factory

    monkeypatch.setattr(RUNTIME.debouncer, "schedule", capture_schedule)
    await RUNTIME.schedule_auto_snapshot(
        SimpleNamespace(workspace_dir=tmp_path),
        **_GC_CALL,
        query_text="hello",
    )
    factory = captured["factory"]
    assert callable(factory)
    await factory()
    service.gc.assert_awaited_once_with(
        **_GC_CALL,
        automatic=True,
    )


@pytest.mark.asyncio
async def test_delete_sessions_removes_only_target_refs_and_head(
    tmp_path: Path,
) -> None:
    engine = CheckpointService(tmp_path)
    _write_session(tmp_path, "target")
    target_ref = await engine.make_snapshot(
        kind="snap",
        session_id=SESSION_ID,
        user_id=USER_ID,
        channel=CHANNEL,
        name="target",
        message="target",
    )
    _write_session(tmp_path, "other", session_id="session-2")
    other_ref = await engine.make_snapshot(
        kind="snap",
        session_id="session-2",
        user_id=USER_ID,
        channel=CHANNEL,
        name="other",
        message="other",
    )

    deleted = await engine.delete_sessions(
        [(SESSION_ID, USER_ID, CHANNEL)],
    )

    assert deleted == (target_ref,)
    assert engine.repository.ref_exists(target_ref) is False
    assert engine.repository.ref_exists(other_ref) is True
    assert (
        engine.repository.get_session_head(
            session_key(
                channel=CHANNEL,
                user_id=USER_ID,
                session_id=SESSION_ID,
            ),
        )
        is None
    )
    assert (
        await engine.timeline(
            session_id=SESSION_ID,
            user_id=USER_ID,
            channel=CHANNEL,
        )
        == []
    )


@pytest.mark.asyncio
async def test_delete_session_cancels_pending_auto_snapshot(
    workspace: _Workspace,
) -> None:
    _write_session(workspace.workspace_dir, "pending")
    engine = _engine(workspace)
    created = False

    async def delayed_snapshot() -> None:
        nonlocal created
        created = True
        await engine.make_auto_checkpoint(
            session_id=SESSION_ID,
            user_id=USER_ID,
            channel=CHANNEL,
        )

    key = session_key(
        channel=CHANNEL,
        user_id=USER_ID,
        session_id=SESSION_ID,
    )
    RUNTIME.debouncer.schedule(
        f"{engine.workspace_dir}:{key}",
        delayed_snapshot,
        delay=0.01,
    )

    await RUNTIME.delete_session_checkpoints(
        workspace,
        [(SESSION_ID, USER_ID, CHANNEL)],
    )
    await asyncio.sleep(0.03)

    assert created is False
    assert (
        await engine.timeline(
            session_id=SESSION_ID,
            user_id=USER_ID,
            channel=CHANNEL,
        )
        == []
    )


@pytest.mark.asyncio
async def test_delete_session_does_not_create_unused_checkpoint_store(
    workspace: _Workspace,
) -> None:
    deleted = await RUNTIME.delete_session_checkpoints(
        workspace,
        [(SESSION_ID, USER_ID, CHANNEL)],
    )

    assert deleted == ()
    assert not (workspace.workspace_dir / "checkpoints").exists()
