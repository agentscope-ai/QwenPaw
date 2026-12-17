# -*- coding: utf-8 -*-
from __future__ import annotations

import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from qwenpaw.backup._ops import create as create_module
from qwenpaw.backup._ops import create_helpers
from qwenpaw.backup._ops.create import BackupCancelled
from qwenpaw.backup._ops.create_helpers import add_agent_workspaces
from qwenpaw.backup._utils.signing import digest, verify_signature
from qwenpaw.backup.models import BackupMeta, BackupScope


def test_successful_create_atomically_publishes_archive(
    tmp_path,
    monkeypatch,
):
    destination = tmp_path / "backup.zip"
    meta = BackupMeta(
        name="complete",
        scope=BackupScope(
            include_agents=False,
            include_global_config=True,
            include_secrets=False,
            include_skill_pool=False,
        ),
    )
    events: list[dict] = []
    (tmp_path / "config.json").write_bytes(b"{}")
    monkeypatch.setattr(create_helpers, "WORKING_DIR", tmp_path)
    monkeypatch.setattr(create_helpers, "CONFIG_FILE", "config.json")
    monkeypatch.setattr(digest, "get_signing_key", lambda: b"test-key")

    writes = []
    original_open = zipfile.ZipFile.open

    def track_open(archive, member, mode="r", *args, **kwargs):
        if mode == "w":
            writes.append(getattr(member, "filename", member))
        return original_open(archive, member, mode, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", track_open)

    monkeypatch.setattr(create_module, "BACKUP_DIR", tmp_path)
    monkeypatch.setattr(create_module, "zip_path", lambda _id: destination)
    monkeypatch.setattr(
        create_module,
        "load_config",
        lambda: SimpleNamespace(agents=SimpleNamespace(profiles={})),
    )

    result = create_module.create_backup(
        meta,
        [],
        events.append,
        threading.Event(),
    )

    assert result.id == meta.id
    assert destination.is_file()
    assert not destination.with_suffix(".tmp").exists()
    assert writes.count("data/config.json") == 1
    with zipfile.ZipFile(destination) as archive:
        assert archive.read("data/config.json") == b"{}"
        assert archive.namelist().count("meta.json") == 1
        stored = BackupMeta.model_validate_json(archive.read("meta.json"))
        assert stored == result
        assert verify_signature(archive, stored)
    assert events[-1] == {"type": "saving", "percent": 90}


def test_workspace_cancel_is_checked_between_files(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "a.txt").write_text("a", encoding="utf-8")
    (workspace / "b.txt").write_text("b", encoding="utf-8")
    stop_event = threading.Event()
    written: list[str] = []

    class RecordingZip:
        compression = zipfile.ZIP_DEFLATED

        def open(self, info, mode):
            # One recorded entry per completed member, matching the old
            # zf.write-per-file seam.
            class _Sink:
                def __enter__(self):
                    return self

                def write(self, _data):
                    pass

                def __exit__(self, *_exc):
                    written.append(info.filename)
                    stop_event.set()
                    return False

            return _Sink()

    completed = add_agent_workspaces(
        RecordingZip(),
        [("agent-1", SimpleNamespace(workspace_dir=str(workspace)))],
        stop_event=stop_event,
    )

    assert completed is False
    assert len(written) == 1


def test_cancelled_create_removes_temp_and_final_archive(
    tmp_path,
    monkeypatch,
):
    destination = tmp_path / "backup.zip"
    stop_event = threading.Event()
    meta = BackupMeta(
        name="cancelled",
        scope=BackupScope(
            include_agents=False,
            include_global_config=False,
            include_secrets=False,
            include_skill_pool=False,
        ),
    )

    monkeypatch.setattr(create_module, "BACKUP_DIR", tmp_path)
    monkeypatch.setattr(create_module, "zip_path", lambda _id: destination)
    monkeypatch.setattr(
        create_module,
        "load_config",
        lambda: SimpleNamespace(agents=SimpleNamespace(profiles={})),
    )

    def cancel_during_collection(*_args, **_kwargs):
        stop_event.set()
        return []

    monkeypatch.setattr(
        create_module,
        "add_files_to_zip",
        cancel_during_collection,
    )

    with pytest.raises(BackupCancelled):
        create_module.create_backup(meta, [], lambda _event: None, stop_event)

    assert not destination.exists()
    assert not destination.with_suffix(".tmp").exists()


@pytest.mark.parametrize("phase", ["signing", "publication"])
def test_cancelled_during_finalization_removes_temp_and_final_archive(
    tmp_path,
    monkeypatch,
    phase,
):
    destination = tmp_path / "backup.zip"
    stop_event = threading.Event()
    meta = BackupMeta(
        name="cancelled-during-signing",
        scope=BackupScope(
            include_agents=False,
            include_global_config=False,
            include_secrets=False,
            include_skill_pool=False,
        ),
    )

    monkeypatch.setattr(create_module, "BACKUP_DIR", tmp_path)
    monkeypatch.setattr(create_module, "zip_path", lambda _id: destination)
    monkeypatch.setattr(
        create_module,
        "load_config",
        lambda: SimpleNamespace(agents=SimpleNamespace(profiles={})),
    )

    def sign(_archive, _meta):
        if phase == "signing":
            stop_event.set()
        return "test-signature"

    replace = Path.replace

    def publish(source, target):
        assert phase == "publication"
        replace(source, target)
        stop_event.set()

    monkeypatch.setattr(create_module, "compute_signature", sign)
    monkeypatch.setattr(Path, "replace", publish)

    with pytest.raises(BackupCancelled):
        create_module.create_backup(meta, [], lambda _event: None, stop_event)

    assert not destination.exists()
    assert not destination.with_suffix(".tmp").exists()
