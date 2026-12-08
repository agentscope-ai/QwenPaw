# -*- coding: utf-8 -*-
"""Selected storage uses plugin ownership and survives portable backup."""

import json
from types import SimpleNamespace
import zipfile

import pytest

from qwenpaw.app.chats.storage_factory import (
    create_transcript_catalog,
    prepare_storage,
    resolve_recall_path,
    resolve_storage_id,
)
from qwenpaw.config.config import SessionStorageConfig
from qwenpaw.exceptions import ConfigurationException
from qwenpaw.plugins.session_storage import SessionStorageInUseError
from qwenpaw.plugins.testing import PluginTestHost
from qwenpaw.schemas import Message, TextContent

from .sdk_author_fixture import make_plugin


SOURCE = """
from pathlib import Path
from qwenpaw.plugins.session_storage import SESSION_STORAGE, SessionStorageSpec
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog


class Storage:
    def __init__(self, context):
        self.context = context
        self.directory = Path(context.options["directory"])
        self.inner = TranscriptCatalog(
            self.directory,
            recover_on_open=context.recover_on_open,
            recover_orphaned_turns=context.recover_orphaned_turns,
        )

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def export_workspace_snapshot(self, destination):
        self.inner.export_workspace_snapshot(destination)
        chats = self.context.workspace_dir / "chats.json"
        if chats.exists():
            (destination / "chats.json").write_bytes(chats.read_bytes())

    def close(self):
        if (self.directory / "fail-close").exists():
            raise RuntimeError("close failed")
        self.inner.close()


class Plugin:
    def register(self, ctx):
        ctx.register_extension(SESSION_STORAGE, SessionStorageSpec(
            "external", Storage,
            config_schema={
                "type": "object",
                "properties": {"directory": {"type": "string"}},
                "required": ["directory"],
                "additionalProperties": False,
            },
        ))


plugin = Plugin()
"""


def _plugin(tmp_path):
    root = make_plugin(tmp_path, SOURCE, ["extensions"])
    path = root / "plugin.json"
    manifest = json.loads(path.read_bytes())
    manifest["extensions"] = [
        {"point": "qwenpaw.session_storage", "id": "external"},
    ]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return root


def test_missing_provider_does_not_open_sqlite(tmp_path):
    selection = SessionStorageConfig(backend="missing/store")
    with pytest.raises(ConfigurationException, match="not available"):
        create_transcript_catalog(tmp_path, config=selection)
    assert not (tmp_path / "transcript_catalog.db").exists()


async def test_plugin_selection_history_checkpoint_backup_and_close(tmp_path):
    from qwenpaw.app.chats.history_store import TranscriptHistoryStore
    from qwenpaw.app.chats.models import ChatSpec
    from qwenpaw.backup._ops.create_helpers import add_agent_workspaces

    async with PluginTestHost(tmp_path / "host") as host:
        await host.load(_plugin(tmp_path))
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        selection = SessionStorageConfig(
            backend="extension-contract/external",
            options={"directory": str(tmp_path / "external")},
        )
        (workspace / "agent.json").write_text(
            json.dumps(
                {
                    "id": "test",
                    "name": "Test",
                    "session_storage": selection.model_dump(),
                },
            ),
        )
        await prepare_storage(selection)
        store = create_transcript_catalog(workspace)
        registry = host._loader.registry
        live = SimpleNamespace(workspace_dir=workspace, transcript_store=store)
        registry.projector.track_workspace(live)
        identity = dict(
            session_id="session",
            user_id="user",
            channel="console",
        )
        try:
            message = Message(
                id="message",
                role="user",
                content=[TextContent(text="saved")],
            ).completed()
            store.start_turn(**identity, turn_id="turn")
            store.commit_turn(
                **identity,
                turn_id="turn",
                status="completed",
                messages=[(message, 0)],
                runtime={"state": {"answer": 42}},
            )
            page = TranscriptHistoryStore(store).get_page(**identity)
            assert page is not None
            assert page.messages[0].id == "message"
            assert store.read_runtime_state(**identity).state == {"answer": 42}
            storage_id = resolve_storage_id(workspace, **identity)
            recall = resolve_recall_path(workspace, **identity)
            assert recall.parent == tmp_path / "external" / "transcripts"
            assert not (workspace / "transcript_catalog.db").exists()
            # Checkpoint interchange remains portable across implementations.
            checkpoint = store.export_session_database(**identity)
            store.replace_runtime_state(
                **identity,
                state={"answer": 0},
                context_generation=1,
                current_usage=None,
            )
            store.restore_session_database(checkpoint, **identity)
            assert store.read_runtime_state(**identity).state == {"answer": 42}
            chat = ChatSpec(**identity, storage_id=storage_id, name="Test")
            (workspace / "chats.json").write_text(
                json.dumps(
                    {
                        "chats": [chat.model_dump(mode="json")],
                    },
                ),
            )
            archive = tmp_path / "backup.zip"
            with zipfile.ZipFile(archive, "w") as target:
                assert add_agent_workspaces(target, [("test", live)])
            with zipfile.ZipFile(archive) as source:
                source.extractall(tmp_path / "restore")
            restored_dir = (
                tmp_path / "restore" / "data" / "workspaces" / "test"
            )
            restored = create_transcript_catalog(restored_dir)
            try:
                assert (
                    restored.get_page(**identity).messages[0].id == "message"
                )
                assert restored.read_runtime_state(**identity).state == {
                    "answer": 42,
                }
                assert restored.selection.backend == "sqlite"
            finally:
                restored.close()
            with pytest.raises(SessionStorageInUseError):
                await host.unload("extension-contract")
            marker = tmp_path / "external" / "fail-close"
            marker.touch()
            with pytest.raises(RuntimeError, match="close failed"):
                store.close()
            with pytest.raises(SessionStorageInUseError):
                registry.assert_session_storages_not_in_use(
                    "extension-contract",
                )
            marker.unlink()
        finally:
            (tmp_path / "external" / "fail-close").unlink(missing_ok=True)
            store.close()
            registry.projector.forget_workspace(live)
        assert (await host.unload("extension-contract")).clean


async def test_provider_options_rejected_without_secret_echo(tmp_path):
    async with PluginTestHost(tmp_path / "host") as host:
        await host.load(_plugin(tmp_path))
        selection = SessionStorageConfig(
            backend="extension-contract/external",
            options={"directory": 123, "password": "do-not-echo"},
        )
        with pytest.raises(
            ConfigurationException,
            match="Invalid options",
        ) as error:
            create_transcript_catalog(tmp_path / "workspace", config=selection)
        assert "do-not-echo" not in str(error.value)
        assert not host._loader.registry.session_storages


async def test_storage_extensions_load_before_workspace_startup(tmp_path):
    from qwenpaw.plugins.session_storage import SESSION_STORAGE

    async with PluginTestHost(tmp_path / "host") as host:
        root = _plugin(tmp_path)
        host._loader.plugin_dirs = [root.parent]
        await host._loader.load_all_plugins(
            types=["channel", "memory", "hub"],
            extension_points=(SESSION_STORAGE.id,),
            activate=False,
        )
        assert host._loader.registry.get_extensions(SESSION_STORAGE)


async def test_workspace_reuses_selected_storage_and_rejects_switch(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.app.workspace.workspace import Workspace
    from qwenpaw.config.config import AgentProfileConfig
    from qwenpaw.plugins.lifecycle import UnloadMode

    async with PluginTestHost(tmp_path / "host") as host:
        await host.load(_plugin(tmp_path))
        profile = AgentProfileConfig(
            id="test",
            name="Test",
            session_storage=SessionStorageConfig(
                backend="extension-contract/external",
                options={"directory": str(tmp_path / "external")},
            ),
        )
        monkeypatch.setattr(
            "qwenpaw.app.workspace.workspace.load_agent_config",
            lambda agent_id: profile.model_copy(deep=True),
        )
        first = Workspace("test", str(tmp_path / "workspace"))
        manager = first._service_manager
        await manager._start_service(manager.descriptors["transcript_store"])
        store = first.transcript_store
        replacement = Workspace("test", str(tmp_path / "workspace"))
        next_manager = replacement._service_manager
        try:
            await manager.stop_all()
            await next_manager.set_reusable("transcript_store", store)
            await next_manager._start_service(
                next_manager.descriptors["transcript_store"],
            )
            assert replacement.transcript_store is store
            profile.session_storage = SessionStorageConfig()
            switched = Workspace("test", str(tmp_path / "workspace"))
            await switched._service_manager.set_reusable(
                "transcript_store",
                store,
            )
            with pytest.raises(ConfigurationException, match="stopping"):
                await switched._service_manager._start_service(
                    switched._service_manager.descriptors["transcript_store"],
                )
            # App shutdown disposes plugin hooks before draining workspaces.
            report = await host._loader.lifecycle.unload(
                "extension-contract",
                UnloadMode.SHUTDOWN,
            )
            assert report.clean
            assert not store.has_session(
                session_id="absent",
                user_id="user",
                channel="console",
            )
        finally:
            await next_manager.stop_all(final=True)
            await manager.stop_all(final=True)
        assert not host._loader.registry.session_storages
        # SHUTDOWN retains declarations for process exit; this test host also
        # performs UNLOAD on exit, so release declarations after storage closes.
        host._loader.registry.unregister_plugin("extension-contract")
