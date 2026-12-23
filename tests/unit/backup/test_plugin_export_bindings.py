# -*- coding: utf-8 -*-
"""Portable plugin exports must include the host's durable chat bindings."""

import zipfile

import pytest

from qwenpaw.app.chats.models import ChatSpec, ChatsFile
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.backup._ops.create_helpers import _export_plugin_sessions
from qwenpaw.backup._ops.restore import _stage_agents
from qwenpaw.exceptions import BackupValidationError


@pytest.mark.parametrize("omitted", [False, True])
def test_export_and_restore_require_normalized_plugin_bindings(
    tmp_path,
    omitted,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    chat = ChatSpec(id="chat", session_id="session", user_id="")
    (workspace / "chats.json").write_text(
        ChatsFile(chats=[chat]).model_dump_json(),
    )
    source = TranscriptCatalog(tmp_path / "provider")
    if not omitted:
        source.register_session(
            session_id="session",
            user_id="session",
            channel="console",
            storage_id="chat",
        )
    export = tmp_path / "export"
    try:
        if omitted:
            with pytest.raises(RuntimeError, match="missing a durable"):
                _export_plugin_sessions(workspace, source, export)
        else:
            _export_plugin_sessions(workspace, source, export)
    finally:
        source.close()

    archive = tmp_path / "backup.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for path in export.rglob("*"):
            if path.is_file():
                zf.write(path, f"data/workspaces/a/{path.relative_to(export)}")
    destination = tmp_path / "destination"
    destination.mkdir()
    (destination / "keep").write_text("original")
    with zipfile.ZipFile(archive) as zf:

        def stage():
            _stage_agents(
                zf,
                ["a"],
                {"a"},
                {"a": (destination, False)},
                [],
                {},
                [],
                sqlite_session_exports=["a"],
            )

        if omitted:
            with pytest.raises(
                BackupValidationError,
                match="missing a durable",
            ):
                stage()
            assert not destination.with_name(
                "destination.restore_tmp",
            ).exists()
        else:
            stage()
    assert (destination / "keep").read_text() == "original"
