# -*- coding: utf-8 -*-
"""A public-SDK-only provider exercises the portable storage boundary."""

import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.app.chats.storage_factory import (
    create_transcript_catalog,
    prepare_storage,
)
from qwenpaw.backup._ops.create_helpers import add_files_to_zip
from qwenpaw.backup._ops.restore import _stage_agents
from qwenpaw.backup._utils.safe_swap import commit_tmp
from qwenpaw.backup.models import BackupMeta, BackupScope
from qwenpaw.config.config import SessionStorageConfig
from qwenpaw.plugins.compliance import check_plugin
from qwenpaw.plugins.session_storage import open_sqlite_snapshot
from qwenpaw.plugins.testing import PluginTestHost
from qwenpaw.schemas import Message, TextContent

from .sdk_author_fixture import make_plugin


async def test_public_sdk_json_provider_portable_roundtrip(tmp_path):
    source = (
        Path(__file__).parent / "fixtures" / "json_session_storage.py"
    ).read_text()
    root = make_plugin(tmp_path, source, ["extensions"], sdk_version="1.2")
    manifest_path = root / "plugin.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["extensions"] = [
        {"point": "qwenpaw.session_storage", "id": "json"},
    ]
    manifest_path.write_text(json.dumps(manifest))
    report = check_plugin(root)
    assert report.ok, report.findings

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    selection = SessionStorageConfig(backend="extension-contract/json")
    (workspace / "agent.json").write_text(
        json.dumps(
            {
                "id": "test",
                "name": "Test",
                "session_storage": selection.model_dump(),
            },
        ),
    )
    identity = dict(session_id="session", user_id="session", channel="console")
    async with PluginTestHost(tmp_path / "host") as host:
        await host.load(root)
        await prepare_storage(selection)
        store = create_transcript_catalog(workspace)
        live = SimpleNamespace(workspace_dir=workspace, transcript_store=store)
        registry = host._loader.registry
        registry.projector.track_workspace(live)
        try:
            manager = ChatManager(
                repo=JsonChatRepository(workspace / "chats.json"),
            )
            chat = await manager.create_chat(
                ChatSpec(session_id="session", user_id=""),
            )
            for index in range(2):
                message = Message(
                    id=f"message-{index}",
                    role="user",
                    content=[TextContent(text=f"saved-{index}")],
                ).completed()
                store.start_turn(**identity, turn_id=f"turn-{index}")
                store.commit_turn(
                    **identity,
                    turn_id=f"turn-{index}",
                    status="completed",
                    messages=[(message, 0)],
                    runtime={"state": {"answer": index}},
                )
            store.close()
            store = create_transcript_catalog(workspace)
            live.transcript_store = store
            assert store.storage_id_for(**identity) == chat.storage_id
            assert [
                (m.id, m.content[0].text)
                for m in store.get_page(**identity).messages
            ] == [
                ("message-0", "saved-0"),
                ("message-1", "saved-1"),
            ]
            assert store.read_runtime_state(**identity).state == {"answer": 1}
            assert not list(workspace.rglob("*.db"))

            metadata = BackupMeta(
                name="independent",
                scope=BackupScope(
                    include_global_config=False,
                    include_skill_pool=False,
                ),
            )
            archive = tmp_path / "backup.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                add_files_to_zip(zf, metadata, valid_agents=[("test", live)])
            assert metadata.sqlite_session_exports == ["test"]
        finally:
            store.close()
            registry.projector.forget_workspace(live)
        assert (await host.unload("extension-contract")).clean

    # Restore with no provider process or source data available.
    (workspace / "provider.json").unlink()
    destination = tmp_path / "restored"
    with zipfile.ZipFile(archive) as zf:
        _stage_agents(
            zf,
            ["test"],
            {"test"},
            {"test": (destination, True)},
            [],
            {},
            [],
            sqlite_session_exports=metadata.sqlite_session_exports,
        )
    commit_tmp(destination)
    (destination / "provider.json").unlink(missing_ok=True)
    assert json.loads((destination / "agent.json").read_text())[
        "session_storage"
    ] == {
        "backend": "sqlite",
        "options": {},
    }
    with open_sqlite_snapshot(destination) as restored:
        assert restored.storage_id_for(**identity) == chat.storage_id
        assert [
            (m.id, m.content[0].text)
            for m in restored.get_page(**identity).messages
        ] == [
            ("message-0", "saved-0"),
            ("message-1", "saved-1"),
        ]
        assert restored.read_runtime_state(**identity).state == {"answer": 1}
