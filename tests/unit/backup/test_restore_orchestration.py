# -*- coding: utf-8 -*-
"""Tests for backup restore HTTP orchestration."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.multi_agent_manager import (
    AgentRestoringError,
    MultiAgentManager,
)
from qwenpaw.backup import orchestration
from qwenpaw.backup._utils.safe_swap import assert_directory_renamable
from qwenpaw.backup.models import (
    BackupDetail,
    BackupValidationError,
    RestoreBackupRequest,
)


def _detail() -> BackupDetail:
    return BackupDetail(
        id="backup-test",
        name="Backup",
        workspace_stats={"default": {"files": 1, "size": 1}},
    )


def test_restore_preflight_runs_before_stopping_agents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    browser_dirs: list[str] = []

    async def fake_get_backup(_backup_id: str) -> BackupDetail:
        return _detail()

    def fake_preflight(_backup_id: str, _req: RestoreBackupRequest):
        events.append("preflight")

    async def fake_stop_agent(_agent_id: str) -> bool:
        events.append("stop")
        return True

    async def fake_stop_browsers(workspace_dirs: list[str]) -> None:
        browser_dirs.extend(workspace_dirs)
        events.append("stop_browsers")

    async def fake_restore(
        _backup_id: str,
        _req: RestoreBackupRequest,
    ) -> BackupDetail:
        events.append("restore")
        return _detail()

    monkeypatch.setattr(orchestration, "get_backup", fake_get_backup)
    monkeypatch.setattr(orchestration, "preflight_restore", fake_preflight)
    monkeypatch.setattr(orchestration, "restore", fake_restore)
    monkeypatch.setattr(
        orchestration,
        "_workspace_dirs_for_agents",
        lambda _agent_ids: ["workspace/default"],
    )

    asyncio.run(
        orchestration.execute_restore(
            "backup-test",
            RestoreBackupRequest(agent_ids=["default"]),
            stop_agent_fn=fake_stop_agent,
            stop_browsers_fn=fake_stop_browsers,
        ),
    )

    assert events == ["preflight", "stop", "stop_browsers", "restore"]
    assert browser_dirs == ["workspace/default"]


def test_restore_preflight_failure_does_not_stop_agents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stopped: list[str] = []

    async def fake_get_backup(_backup_id: str) -> BackupDetail:
        return _detail()

    def fake_preflight(
        _backup_id: str,
        _req: RestoreBackupRequest,
    ) -> None:
        raise BackupValidationError(
            "backup_legacy_unsigned",
            "Backup requires explicit trust.",
        )

    async def fake_stop_agent(agent_id: str) -> bool:
        stopped.append(agent_id)
        return True

    async def fake_stop_browsers(_workspace_dirs: list[str]) -> None:
        raise AssertionError(
            "browsers should not stop after preflight failure",
        )

    async def fake_restore(
        _backup_id: str,
        _req: RestoreBackupRequest,
    ) -> BackupDetail:
        raise AssertionError("restore should not run after preflight failure")

    monkeypatch.setattr(orchestration, "get_backup", fake_get_backup)
    monkeypatch.setattr(orchestration, "preflight_restore", fake_preflight)
    monkeypatch.setattr(orchestration, "restore", fake_restore)

    with pytest.raises(BackupValidationError):
        asyncio.run(
            orchestration.execute_restore(
                "backup-test",
                RestoreBackupRequest(agent_ids=["default"]),
                stop_agent_fn=fake_stop_agent,
                stop_browsers_fn=fake_stop_browsers,
            ),
        )

    assert not stopped


def test_restore_without_agents_does_not_stop_browsers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    async def fake_get_backup(_backup_id: str) -> BackupDetail:
        return _detail()

    def fake_preflight(_backup_id: str, _req: RestoreBackupRequest):
        events.append("preflight")

    async def fake_stop_browsers(_workspace_dirs: list[str]) -> None:
        events.append("stop_browsers")

    async def fake_restore(
        _backup_id: str,
        _req: RestoreBackupRequest,
    ) -> BackupDetail:
        events.append("restore")
        return _detail()

    monkeypatch.setattr(orchestration, "get_backup", fake_get_backup)
    monkeypatch.setattr(orchestration, "preflight_restore", fake_preflight)
    monkeypatch.setattr(orchestration, "restore", fake_restore)

    asyncio.run(
        orchestration.execute_restore(
            "backup-test",
            RestoreBackupRequest(include_agents=False, agent_ids=[]),
            stop_browsers_fn=fake_stop_browsers,
        ),
    )

    assert events == ["preflight", "restore"]


def test_restore_guard_wraps_stop_and_restore_before_preload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    guard_calls: list[tuple[list[str], bool]] = []

    async def fake_get_backup(_backup_id: str) -> BackupDetail:
        return _detail()

    def fake_preflight(_backup_id: str, _req: RestoreBackupRequest):
        events.append(f"preflight")

    @contextmanager
    def fake_guard(agent_ids: list[str], all_agents: bool):
        guard_calls.append((list(agent_ids), all_agents))
        events.append(f"guard_enter")
        try:
            yield
        finally:
            events.append(f"guard_exit")

    async def fake_stop_agent(_agent_id: str) -> bool:
        events.append(f"stop")
        return True

    async def fake_stop_browsers(_workspace_dirs: list[str]) -> None:
        events.append(f"stop_browsers")

    async def fake_restore(
        _backup_id: str,
        _req: RestoreBackupRequest,
    ) -> BackupDetail:
        events.append(f"restore")
        return _detail()

    preload_done = asyncio.Event()

    async def fake_preload(_agent_id: str) -> bool:
        events.append(f"preload")
        preload_done.set()
        return True

    monkeypatch.setattr(orchestration, f"get_backup", fake_get_backup)
    monkeypatch.setattr(orchestration, f"preflight_restore", fake_preflight)
    monkeypatch.setattr(orchestration, f"restore", fake_restore)
    monkeypatch.setattr(
        orchestration,
        f"_workspace_dirs_for_agents",
        lambda _agent_ids: [f"workspace/default"],
    )

    async def _run() -> None:
        await orchestration.execute_restore(
            f"backup-test",
            RestoreBackupRequest(
                agent_ids=[f"default"],
                include_secrets=False,
                include_skill_pool=False,
            ),
            stop_agent_fn=fake_stop_agent,
            stop_browsers_fn=fake_stop_browsers,
            preload_agent_fn=fake_preload,
            restore_guard_fn=fake_guard,
        )
        await asyncio.wait_for(preload_done.wait(), timeout=2.0)

    asyncio.run(_run())

    assert guard_calls == [([f"default"], False)]
    assert events == [
        f"preflight",
        f"guard_enter",
        f"stop",
        f"stop_browsers",
        f"restore",
        f"guard_exit",
        f"preload",
    ]


def test_restore_guard_not_entered_on_preflight_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guard_entered = False

    async def fake_get_backup(_backup_id: str) -> BackupDetail:
        return _detail()

    def fake_preflight(
        _backup_id: str,
        _req: RestoreBackupRequest,
    ) -> None:
        raise BackupValidationError(
            f"backup_legacy_unsigned",
            f"Backup requires explicit trust.",
        )

    @contextmanager
    def fake_guard(_agent_ids: list[str], _all_agents: bool):
        nonlocal guard_entered
        guard_entered = True
        yield

    monkeypatch.setattr(orchestration, f"get_backup", fake_get_backup)
    monkeypatch.setattr(orchestration, f"preflight_restore", fake_preflight)

    with pytest.raises(BackupValidationError):
        asyncio.run(
            orchestration.execute_restore(
                f"backup-test",
                RestoreBackupRequest(agent_ids=[f"default"]),
                restore_guard_fn=fake_guard,
            ),
        )

    assert not guard_entered


def test_restore_guard_releases_before_preload_on_restore_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    async def fake_get_backup(_backup_id: str) -> BackupDetail:
        return _detail()

    def fake_preflight(_backup_id: str, _req: RestoreBackupRequest):
        events.append(f"preflight")

    @contextmanager
    def fake_guard(_agent_ids: list[str], _all_agents: bool):
        events.append(f"guard_enter")
        try:
            yield
        finally:
            events.append(f"guard_exit")

    async def fake_stop_agent(_agent_id: str) -> bool:
        events.append(f"stop")
        return True

    async def fake_restore(
        _backup_id: str,
        _req: RestoreBackupRequest,
    ) -> BackupDetail:
        events.append(f"restore_fail")
        raise RuntimeError(f"disk full")

    preload_done = asyncio.Event()

    async def fake_preload(_agent_id: str) -> bool:
        events.append(f"preload")
        preload_done.set()
        return True

    monkeypatch.setattr(orchestration, f"get_backup", fake_get_backup)
    monkeypatch.setattr(orchestration, f"preflight_restore", fake_preflight)
    monkeypatch.setattr(orchestration, f"restore", fake_restore)

    async def _run() -> None:
        with pytest.raises(RuntimeError, match=f"disk full"):
            await orchestration.execute_restore(
                f"backup-test",
                RestoreBackupRequest(agent_ids=[f"default"]),
                stop_agent_fn=fake_stop_agent,
                preload_agent_fn=fake_preload,
                restore_guard_fn=fake_guard,
            )
        await asyncio.wait_for(preload_done.wait(), timeout=2.0)

    asyncio.run(_run())

    assert events == [
        f"preflight",
        f"guard_enter",
        f"stop",
        f"restore_fail",
        f"guard_exit",
        f"preload",
    ]


class _CatalogWorkspace:
    """Minimal workspace holding a real TranscriptCatalog SQLite handle."""

    def __init__(self, agent_id: str, workspace_dir: Path) -> None:
        self.agent_id = agent_id
        self.workspace_dir = workspace_dir
        self.cron_start_paused = False
        self.cron_manager = None
        self.driver_manager = None
        self.channel_manager = None
        self.history_store = None
        self._catalog: TranscriptCatalog | None = None
        self.start_count = 0

    def set_manager(self, _manager) -> None:
        return None

    async def start(self) -> None:
        self.start_count += 1
        self._catalog = TranscriptCatalog(
            self.workspace_dir,
            recover_on_open=False,
        )

    async def stop(
        self,
        *,
        final: bool = True,
        preserve_reused: bool = False,
    ) -> None:
        _ = (final, preserve_reused)
        if self._catalog is not None:
            self._catalog.close()
            self._catalog = None


def test_concurrent_requests_cannot_restart_agent_during_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: concurrent requests must not reopen SQLite during swap."""
    workspace_dir = tmp_path / f"ws_default"
    workspace_dir.mkdir()
    profile = SimpleNamespace(workspace_dir=str(workspace_dir), enabled=True)
    fake_config = SimpleNamespace(
        agents=SimpleNamespace(profiles={f"default": profile}),
    )

    mgr = MultiAgentManager()
    created: list[_CatalogWorkspace] = []

    def create_workspace(
        agent_id: str,
        workspace_dir: str,
    ) -> _CatalogWorkspace:
        ws = _CatalogWorkspace(agent_id, Path(workspace_dir))
        created.append(ws)
        return ws

    mgr._create_workspace = (
        create_workspace  # pylint: disable=protected-access
    )
    monkeypatch.setattr(
        f"qwenpaw.app.multi_agent_manager.load_config",
        lambda: fake_config,
    )

    restore_entered = asyncio.Event()
    allow_restore_finish = asyncio.Event()

    async def fake_get_backup(_backup_id: str) -> BackupDetail:
        return _detail()

    def fake_preflight(_backup_id: str, _req: RestoreBackupRequest):
        return _detail()

    async def fake_restore(
        _backup_id: str,
        _req: RestoreBackupRequest,
    ) -> BackupDetail:
        restore_entered.set()
        await allow_restore_finish.wait()
        # On Windows this fails with WinError 5/32 if TranscriptCatalog
        # was reopened by any concurrent request.
        assert_directory_renamable(workspace_dir)
        return _detail()

    monkeypatch.setattr(orchestration, f"get_backup", fake_get_backup)
    monkeypatch.setattr(orchestration, f"preflight_restore", fake_preflight)
    monkeypatch.setattr(orchestration, f"restore", fake_restore)
    monkeypatch.setattr(
        orchestration,
        f"_workspace_dirs_for_agents",
        lambda _agent_ids: [str(workspace_dir)],
    )

    async def _run() -> None:
        # Start the agent so transcript_catalog.db is open before restore.
        initial_ws = await mgr.get_agent(f"default")
        assert len(created) == 1

        restore_task = asyncio.create_task(
            orchestration.execute_restore(
                f"backup-test",
                RestoreBackupRequest(agent_ids=[f"default"]),
                stop_agent_fn=mgr.stop_agent,
                preload_agent_fn=mgr.preload_agent,
                list_running_agent_ids_fn=mgr.list_active_agent_ids,
                restore_guard_fn=lambda ids, all_agents: mgr.restore_guard(
                    ids,
                    all_agents=all_agents,
                ),
            ),
        )
        await asyncio.wait_for(restore_entered.wait(), timeout=2.0)

        # Concurrent requests, reloads, and scheduled startups must all be
        # blocked while file restoration is running.
        with pytest.raises(AgentRestoringError):
            await mgr.get_agent(f"default")
        with pytest.raises(AgentRestoringError):
            await mgr.reload_agent(f"default")
        assert await mgr.schedule_agent_startup(f"default") is False
        assert f"default" not in mgr.agents
        assert len(created) == 1

        allow_restore_finish.set()
        await restore_task

        # Wait for post-restore background preload to restart the agent.
        for _ in range(50):
            if f"default" in mgr.agents:
                break
            await asyncio.sleep(0.01)

        restarted_ws = await mgr.get_agent(f"default")
        assert restarted_ws is not initial_ws
        assert len(created) == 2
        await mgr.stop_agent(f"default")

    asyncio.run(_run())


def test_global_restore_blocks_unloaded_agents_and_stops_active(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Secrets/skill-pool restores must block even unloaded agents."""
    ws_default = tmp_path / f"ws_default"
    ws_other = tmp_path / f"ws_other"
    ws_default.mkdir()
    ws_other.mkdir()
    fake_config = SimpleNamespace(
        agents=SimpleNamespace(
            profiles={
                f"default": SimpleNamespace(
                    workspace_dir=str(ws_default),
                    enabled=True,
                ),
                f"other": SimpleNamespace(
                    workspace_dir=str(ws_other),
                    enabled=True,
                ),
            },
        ),
    )
    mgr = MultiAgentManager()
    mgr._create_workspace = (  # pylint: disable=protected-access
        lambda agent_id, workspace_dir: _CatalogWorkspace(
            agent_id,
            Path(workspace_dir),
        )
    )
    monkeypatch.setattr(
        f"qwenpaw.app.multi_agent_manager.load_config",
        lambda: fake_config,
    )

    restore_entered = asyncio.Event()
    allow_restore_finish = asyncio.Event()

    async def fake_get_backup(_backup_id: str) -> BackupDetail:
        return _detail()

    def fake_preflight(_backup_id: str, _req: RestoreBackupRequest):
        return _detail()

    async def fake_restore(
        _backup_id: str,
        _req: RestoreBackupRequest,
    ) -> BackupDetail:
        restore_entered.set()
        await allow_restore_finish.wait()
        return _detail()

    monkeypatch.setattr(orchestration, f"get_backup", fake_get_backup)
    monkeypatch.setattr(orchestration, f"preflight_restore", fake_preflight)
    monkeypatch.setattr(orchestration, f"restore", fake_restore)

    async def _run() -> None:
        await mgr.get_agent(f"default")
        assert f"other" not in mgr.agents

        restore_task = asyncio.create_task(
            orchestration.execute_restore(
                f"backup-test",
                RestoreBackupRequest(
                    include_agents=False,
                    agent_ids=[],
                    include_secrets=True,
                ),
                stop_agent_fn=mgr.stop_agent,
                list_running_agent_ids_fn=mgr.list_active_agent_ids,
                restore_guard_fn=lambda ids, all_agents: mgr.restore_guard(
                    ids,
                    all_agents=all_agents,
                ),
            ),
        )
        await asyncio.wait_for(restore_entered.wait(), timeout=2.0)

        assert f"default" not in mgr.agents
        with pytest.raises(AgentRestoringError):
            await mgr.get_agent(f"other")
        assert await mgr.schedule_agent_startup(f"other") is False

        allow_restore_finish.set()
        await restore_task

        ws = await mgr.get_agent(f"other")
        assert ws.agent_id == f"other"
        await mgr.stop_agent(f"other")

    asyncio.run(_run())
