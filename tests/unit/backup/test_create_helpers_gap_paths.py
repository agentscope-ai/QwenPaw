# -*- coding: utf-8 -*-
"""Gap-path tests for backup create_helpers.

Complements ``test_create.py`` by covering the secrets / skill-pool /
global-config archive helpers and the scope-based ``add_files_to_zip``
orchestrator.
"""
# pylint: disable=protected-access,redefined-outer-name
from __future__ import annotations

import os
import threading
import time
import zipfile
import json
from pathlib import Path
from types import SimpleNamespace
import pytest


from qwenpaw.backup._ops import create_helpers as ch
from qwenpaw.backup._utils.constants import (
    PREFIX_CONFIG,
    PREFIX_SECRETS,
    PREFIX_SKILL_POOL,
    PREFIX_WORKSPACES,
)


def _zip(tmp_path: Path) -> zipfile.ZipFile:
    return zipfile.ZipFile(tmp_path / "backup.zip", "w")


def _meta(**overrides) -> SimpleNamespace:
    scope = {
        "include_agents": True,
        "include_global_config": False,
        "include_secrets": False,
        "include_skill_pool": False,
    }
    scope.update(overrides)
    return SimpleNamespace(
        scope=SimpleNamespace(**scope),
        sqlite_session_exports=[],
    )


# ---------------------------------------------------------------------------
# add_agent_workspaces
# ---------------------------------------------------------------------------


class TestAddAgentWorkspaces:
    @pytest.mark.parametrize(
        "broken",
        [
            b'{"session_storage":',
            b'{"session_storage":{"backend":"my/plugin","options":[]}}',
        ],
    )
    def test_ambiguous_agent_config_rejects_backup(
        self,
        tmp_path,
        broken,
    ):
        from qwenpaw.exceptions import ConfigurationException
        from qwenpaw.agents.context.scroll.history import HistoryStore

        ws = tmp_path / "agent-ws"
        ws.mkdir()
        (ws / "agent.json").write_bytes(broken)
        history = HistoryStore(ws / "history.db")
        history.close()
        other = tmp_path / "other"
        other.mkdir()
        (other / "note.txt").write_text("other workspace", encoding="utf-8")

        with _zip(tmp_path) as zf:
            with pytest.raises(ConfigurationException):
                ch.add_agent_workspaces(
                    zf,
                    [
                        ("agent-1", SimpleNamespace(workspace_dir=ws)),
                        ("agent-2", SimpleNamespace(workspace_dir=other)),
                    ],
                )
            assert zf.namelist() == []
        assert (ws / "agent.json").read_bytes() == broken

    def test_live_selection_mismatch_rejects_backup(
        self,
        tmp_path,
        monkeypatch,
    ):
        from qwenpaw.config.config import SessionStorageConfig
        from qwenpaw.exceptions import ConfigurationException

        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "agent.json").write_text(
            json.dumps(
                {
                    "session_storage": {
                        "backend": "my/plugin",
                        "options": {"password": "dummy-secret"},
                    },
                },
            ),
        )
        monkeypatch.setattr(
            "qwenpaw.app.chats.storage_factory.live_session_storage",
            lambda _: SimpleNamespace(selection=SessionStorageConfig()),
        )
        with _zip(tmp_path) as zf:
            with pytest.raises(ConfigurationException, match="differs"):
                ch.add_agent_workspaces(
                    zf,
                    [("a", SimpleNamespace(workspace_dir=ws))],
                )
            assert zf.namelist() == []

    def test_archive_removes_storage_credentials(self, tmp_path, monkeypatch):
        from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
        from qwenpaw.config.config import SessionStorageConfig

        ws = tmp_path / "ws"
        ws.mkdir()
        selection = SessionStorageConfig(
            backend="my/plugin",
            options={"password": "dummy-secret"},
        )
        (ws / "agent.json").write_text(
            json.dumps({"session_storage": selection.model_dump()}),
        )
        catalog = TranscriptCatalog(tmp_path / "external")
        monkeypatch.setattr(
            "qwenpaw.app.chats.storage_factory.live_session_storage",
            lambda _: SimpleNamespace(
                selection=selection,
                export_workspace_snapshot=catalog.export_workspace_snapshot,
            ),
        )
        try:
            with _zip(tmp_path) as zf:
                ch.add_agent_workspaces(
                    zf,
                    [("a", SimpleNamespace(workspace_dir=ws))],
                )
                content = zf.read(f"{PREFIX_WORKSPACES}a/agent.json")
                assert b"dummy-secret" not in content
                assert json.loads(content)["session_storage"] == {
                    "backend": "sqlite",
                    "options": {},
                }
        finally:
            catalog.close()

    def test_adds_workspace_files(self, tmp_path):
        ws = tmp_path / "agent-ws"
        ws.mkdir()
        (ws / "a.txt").write_text("1", encoding="utf-8")
        sub = ws / "sub"
        sub.mkdir()
        (sub / "b.txt").write_text("2", encoding="utf-8")

        with _zip(tmp_path) as zf:
            ok = ch.add_agent_workspaces(
                zf,
                [("agent-1", SimpleNamespace(workspace_dir=ws))],
            )
            names = set(zf.namelist())

        assert ok is True
        assert f"{PREFIX_WORKSPACES}agent-1/a.txt" in names
        assert f"{PREFIX_WORKSPACES}agent-1/sub/b.txt" in names

    def test_missing_workspace_dir_skipped(self, tmp_path):
        with _zip(tmp_path) as zf:
            ok = ch.add_agent_workspaces(
                zf,
                [("ghost", SimpleNamespace(workspace_dir=tmp_path / "none"))],
            )
        assert ok is True

    def test_progress_callback_invoked(self, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        calls = []
        with _zip(tmp_path) as zf:
            ch.add_agent_workspaces(
                zf,
                [("a1", SimpleNamespace(workspace_dir=ws))],
                progress_callback=lambda i, total, aid: calls.append(
                    (i, total, aid),
                ),
            )
        assert calls == [(0, 1, "a1")]

    def test_stop_event_before_start_returns_false(self, tmp_path):
        stop = threading.Event()
        stop.set()
        ws = tmp_path / "ws"
        ws.mkdir()
        with _zip(tmp_path) as zf:
            ok = ch.add_agent_workspaces(
                zf,
                [("a1", SimpleNamespace(workspace_dir=ws))],
                stop_event=stop,
            )
        assert ok is False

    def test_unreadable_file_skipped_not_fatal(self, tmp_path, monkeypatch):
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "good.txt").write_text("x", encoding="utf-8")
        locked = ws / "locked.bin"
        locked.write_text("y", encoding="utf-8")

        monkeypatch.setattr(
            ch,
            "stage_workspace_files",
            lambda *_args: (
                {str(ws / "good.txt"): str(ws / "good.txt")},
                set(),
            ),
        )

        with _zip(tmp_path) as zf:
            ok = ch.add_agent_workspaces(
                zf,
                [("a1", SimpleNamespace(workspace_dir=ws))],
            )
            names = set(zf.namelist())

        assert ok is True
        assert f"{PREFIX_WORKSPACES}a1/good.txt" in names
        assert f"{PREFIX_WORKSPACES}a1/locked.bin" not in names


# ---------------------------------------------------------------------------
# add_global_config
# ---------------------------------------------------------------------------


class TestAddGlobalConfig:
    def test_adds_config_when_present(self, tmp_path, monkeypatch):
        cfg = tmp_path / "config.json"
        cfg.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(ch, "WORKING_DIR", tmp_path)
        monkeypatch.setattr(ch, "CONFIG_FILE", "config.json")
        with _zip(tmp_path) as zf:
            ch.add_global_config(zf)
            assert PREFIX_CONFIG in zf.namelist()

    def test_missing_config_no_entry(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ch, "WORKING_DIR", tmp_path)
        monkeypatch.setattr(ch, "CONFIG_FILE", "absent.json")
        with _zip(tmp_path) as zf:
            ch.add_global_config(zf)
            assert zf.namelist() == []


# ---------------------------------------------------------------------------
# add_secrets
# ---------------------------------------------------------------------------


class TestAddSecrets:
    def test_missing_dir_returns_true(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ch, "SECRET_DIR", tmp_path / "no-secrets")
        with _zip(tmp_path) as zf:
            assert ch.add_secrets(zf) is True
            assert zf.namelist() == []

    def test_adds_secret_files_recursively(self, tmp_path, monkeypatch):
        secret_dir = tmp_path / "secrets"
        secret_dir.mkdir()
        (secret_dir / "a.yaml").write_text("k", encoding="utf-8")
        nested = secret_dir / "nested"
        nested.mkdir()
        (nested / "b.yaml").write_text("k2", encoding="utf-8")
        monkeypatch.setattr(ch, "SECRET_DIR", secret_dir)

        with _zip(tmp_path) as zf:
            assert ch.add_secrets(zf) is True
            names = set(zf.namelist())

        assert f"{PREFIX_SECRETS}a.yaml" in names
        assert f"{PREFIX_SECRETS}nested/b.yaml" in names

    def test_stop_event_cancels(self, tmp_path, monkeypatch):
        secret_dir = tmp_path / "secrets"
        secret_dir.mkdir()
        (secret_dir / "a.yaml").write_text("k", encoding="utf-8")
        monkeypatch.setattr(ch, "SECRET_DIR", secret_dir)
        stop = threading.Event()
        stop.set()
        with _zip(tmp_path) as zf:
            assert ch.add_secrets(zf, stop_event=stop) is False


# ---------------------------------------------------------------------------
# add_skill_pool
# ---------------------------------------------------------------------------


class TestAddSkillPool:
    def test_missing_pool_returns_true(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "qwenpaw.agents.skill_system.store.get_skill_pool_dir",
            lambda: tmp_path / "no-pool",
        )
        with _zip(tmp_path) as zf:
            assert ch.add_skill_pool(zf) is True
            assert zf.namelist() == []

    def test_adds_pool_files(self, tmp_path, monkeypatch):
        pool = tmp_path / "skill_pool"
        skill = pool / "demo"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            "---\nname: demo\n---\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "qwenpaw.agents.skill_system.store.get_skill_pool_dir",
            lambda: pool,
        )

        with _zip(tmp_path) as zf:
            assert ch.add_skill_pool(zf) is True
            names = set(zf.namelist())

        assert f"{PREFIX_SKILL_POOL}demo/SKILL.md" in names

    def test_clamps_pre_1980_mtime_and_keeps_contents(
        self,
        tmp_path,
        monkeypatch,
    ):
        """A pre-1980 mtime must not abort the backup (#9026).

        The ZIP format cannot represent dates before 1980, so the archive
        member records the clamped epoch stamp while the file bytes stay
        untouched; files with ordinary timestamps keep their own mtime.
        """
        pool = tmp_path / "skill_pool"
        skill = pool / "demo"
        skill.mkdir(parents=True)
        historical = skill / "old-note.md"
        historical.write_text("historical", encoding="utf-8")
        os.utime(historical, (175_000_000, 175_000_000))  # mid-1975
        fresh = skill / "SKILL.md"
        fresh.write_text("---\nname: demo\n---\n", encoding="utf-8")
        monkeypatch.setattr(
            "qwenpaw.agents.skill_system.store.get_skill_pool_dir",
            lambda: pool,
        )

        with _zip(tmp_path) as zf:
            assert ch.add_skill_pool(zf) is True

        with zipfile.ZipFile(tmp_path / "backup.zip") as zf:
            old_info = zf.getinfo(f"{PREFIX_SKILL_POOL}demo/old-note.md")
            assert old_info.date_time == (1980, 1, 1, 0, 0, 0)
            assert zf.read(old_info.filename) == historical.read_bytes()
            fresh_info = zf.getinfo(f"{PREFIX_SKILL_POOL}demo/SKILL.md")
            # In-range mtimes are recorded as-is; NTFS tick precision can
            # shift the truncated second by one between stats, so accept
            # the immediate neighbourhood — anything at or below the ZIP
            # epoch would mean the clamp fired on a fresh file.
            expected = time.localtime(fresh.stat().st_mtime)[:6]
            assert fresh_info.date_time[:5] == expected[:5]
            assert abs(fresh_info.date_time[5] - expected[5]) <= 1
            assert zf.read(fresh_info.filename) == fresh.read_bytes()

    def test_clamps_far_future_mtime_to_the_zip_ceiling(
        self,
        tmp_path,
        monkeypatch,
    ):
        """The DOS header tops out at 2107; later dates clamp to it (#9026).

        A year-2200 mtime used to escape as ``struct.error`` from the same
        ``zf.write`` path as the pre-1980 case.
        """
        pool = tmp_path / "skill_pool"
        pool.mkdir()
        futuristic = pool / "from-the-future.md"
        futuristic.write_text("placeholder", encoding="utf-8")
        os.utime(futuristic, (7_258_118_400, 7_258_118_400))  # year 2200
        monkeypatch.setattr(
            "qwenpaw.agents.skill_system.store.get_skill_pool_dir",
            lambda: pool,
        )

        with _zip(tmp_path) as zf:
            assert ch.add_skill_pool(zf) is True

        with zipfile.ZipFile(tmp_path / "backup.zip") as zf:
            info = zf.getinfo(
                f"{PREFIX_SKILL_POOL}from-the-future.md",
            )
            assert info.date_time == ch._ZIP_MAX_TIME
            assert zf.read(info.filename) == b"placeholder"

    def test_stop_event_cancels(self, tmp_path, monkeypatch):
        pool = tmp_path / "skill_pool"
        pool.mkdir()
        (pool / "f.txt").write_text("x", encoding="utf-8")
        monkeypatch.setattr(
            "qwenpaw.agents.skill_system.store.get_skill_pool_dir",
            lambda: pool,
        )
        stop = threading.Event()
        stop.set()
        with _zip(tmp_path) as zf:
            assert ch.add_skill_pool(zf, stop_event=stop) is False


# ---------------------------------------------------------------------------
# add_files_to_zip
# ---------------------------------------------------------------------------


class TestAddFilesToZip:
    def test_no_agents_returns_empty_list(self, tmp_path):
        meta = _meta(include_agents=False)
        with _zip(tmp_path) as zf:
            result = ch.add_files_to_zip(zf, meta, valid_agents=[])
        assert result == []

    def test_agents_backed_up_returns_ids(self, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "a.txt").write_text("1", encoding="utf-8")
        meta = _meta(include_agents=True)
        agents = [("agent-1", SimpleNamespace(workspace_dir=ws))]
        with _zip(tmp_path) as zf:
            result = ch.add_files_to_zip(zf, meta, valid_agents=agents)
        assert result == ["agent-1"]

    def test_cancelled_agents_returns_empty(self, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        stop = threading.Event()
        stop.set()
        meta = _meta(include_agents=True)
        agents = [("agent-1", SimpleNamespace(workspace_dir=ws))]
        with _zip(tmp_path) as zf:
            result = ch.add_files_to_zip(
                zf,
                meta,
                stop_event=stop,
                valid_agents=agents,
            )
        assert result == []
