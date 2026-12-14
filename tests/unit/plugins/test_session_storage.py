# -*- coding: utf-8 -*-
"""Selected storage uses plugin ownership and survives portable backup."""

import json
import asyncio
import threading
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock
import zipfile

import pytest

from qwenpaw.app.chats.storage_factory import (
    create_transcript_catalog,
    prepare_storage,
    resolve_recall_path,
    resolve_storage_id,
    storage_config,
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


def _plugin(tmp_path, source=SOURCE):
    root = make_plugin(tmp_path, source, ["extensions"], sdk_version="1.2")
    path = root / "plugin.json"
    manifest = json.loads(path.read_bytes())
    manifest["extensions"] = [
        {"point": "qwenpaw.session_storage", "id": "external"},
    ]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return root


@pytest.mark.parametrize("close_failure", [None, "raises", "returns_false"])
async def test_provider_rejects_inherited_commit_stub_and_closes(
    tmp_path,
    close_failure,
):
    # Inherit just the protocol's commit stub; the remaining methods use the
    # fixture's real implementation, so validation must name only commit_turn.
    source = (
        SOURCE.replace(
            "SESSION_STORAGE, SessionStorageSpec\n",
            "SESSION_STORAGE, SessionStorageSpec, SessionStorage\n",
        )
        .replace(
            "class Storage:",
            "class MissingCommit:\n"
            "    commit_turn = SessionStorage.commit_turn\n\n"
            "class Storage(MissingCommit):",
        )
        .replace(
            "        self.inner.close()",
            "        self.inner.close()\n"
            "        (self.directory / 'closed').touch()",
        )
    )
    if close_failure == "returns_false":
        source = source.replace(
            'raise RuntimeError("close failed")',
            "return False",
        )
    async with PluginTestHost(tmp_path / "host") as host:
        await host.load(_plugin(tmp_path, source))
        selection = SessionStorageConfig(
            backend="extension-contract/external",
            options={"directory": str(tmp_path / "external")},
        )
        await prepare_storage(selection)
        if close_failure:
            external = tmp_path / "external"
            external.mkdir()
            failure_marker = external / "fail-close"
            failure_marker.touch()
            with pytest.raises(RuntimeError, match="close"):
                create_transcript_catalog(
                    tmp_path / "workspace",
                    config=selection,
                )
            (retained,) = host._loader.registry.session_storages.values()
            with pytest.raises(SessionStorageInUseError):
                await host.unload("extension-contract")
            failure_marker.unlink()
            retained.close()
            assert not host._loader.registry.session_storages
        with pytest.raises(
            ConfigurationException,
            match="incomplete API",
        ) as error:
            create_transcript_catalog(
                tmp_path / "workspace",
                config=selection,
            ).close()
        assert str(error.value).endswith("commit_turn")
        assert (tmp_path / "external" / "closed").exists()
        assert not host._loader.registry.session_storages


def test_public_storage_identity_preserves_host_aliases():
    from qwenpaw.plugins.session_storage import session_storage_identity

    assert session_storage_identity("s1", "", "console") == (
        session_storage_identity("s1", "s1", "console")
    )
    assert session_storage_identity("s1", "other", "console") != (
        session_storage_identity("s1", "", "console")
    )


@pytest.mark.parametrize(
    "raw",
    [
        '{"session_storage":',
        "[]",
        '{"session_storage":{"backend":"invalid-secret-value"}}',
    ],
)
async def test_invalid_storage_config_is_reported_without_breaking_stats(
    tmp_path,
    caplog,
    raw,
):
    from qwenpaw.agent_stats.service import AgentStatsService

    (tmp_path / "agent.json").write_text(raw, encoding="utf-8")
    with pytest.raises(
        ConfigurationException,
        match="Invalid session storage",
    ) as exc:
        storage_config(tmp_path)
    assert "invalid-secret-value" not in str(exc.value)
    await AgentStatsService().get_summary(
        tmp_path,
        date(2026, 1, 1),
        date(2026, 1, 1),
        include_token_overlay=False,
    )
    assert "Invalid session storage configuration" in caplog.text
    assert "invalid-secret-value" not in caplog.text


async def test_secondary_consumers_borrow_live_plugin_and_never_open_another(
    tmp_path,
    fresh_registry,
    monkeypatch,
    caplog,
):
    from qwenpaw.agent_stats.service import AgentStatsService
    from qwenpaw.checkpoints.service import CheckpointService

    selection = SessionStorageConfig(backend="unloaded/provider")
    (tmp_path / "agent.json").write_text(
        json.dumps(
            {
                "session_storage": selection.model_dump(),
            },
        ),
    )
    # Independent in-memory consumer double: no SQLite implementation or files.
    store = SimpleNamespace(
        selection=selection,
        session_message_payloads=Mock(return_value=[]),
        close=Mock(),
    )
    live = SimpleNamespace(workspace_dir=tmp_path, transcript_store=store)
    fresh_registry.projector.track_workspace(live)
    create = Mock(side_effect=AssertionError("secondary factory called"))
    monkeypatch.setattr(
        "qwenpaw.app.chats.storage_factory.create_transcript_catalog",
        create,
    )
    checkpoint = CheckpointService(tmp_path)
    assert checkpoint._transcript_store() == (store, False)
    await AgentStatsService().get_summary(
        tmp_path,
        date(2026, 1, 1),
        date(2026, 1, 1),
        include_token_overlay=False,
    )
    store.session_message_payloads.assert_called_once()
    store.close.assert_not_called()
    fresh_registry.projector.forget_workspace(live)
    with pytest.raises(ConfigurationException, match="Start the workspace"):
        checkpoint._transcript_store()
    await AgentStatsService().get_summary(
        tmp_path,
        date(2026, 1, 1),
        date(2026, 1, 1),
        include_token_overlay=False,
    )
    assert "Start the workspace" in caplog.text
    create.assert_not_called()
    assert not fresh_registry.session_storages


async def test_close_drains_stats_read_before_plugin_unload(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.agent_stats.service import AgentStatsService
    from qwenpaw.plugins.session_storage import SessionStorageError

    entered = threading.Event()
    release = threading.Event()
    closing = threading.Event()
    async with PluginTestHost(tmp_path / "host") as host:
        await host.load(_plugin(tmp_path))
        selection = SessionStorageConfig(
            backend="extension-contract/external",
            options={"directory": str(tmp_path / "external")},
        )
        await prepare_storage(selection)
        store = create_transcript_catalog(
            tmp_path / "workspace",
            config=selection,
        )

        def read(**_kwargs):
            entered.set()
            assert release.wait(5)
            return []

        wait = store._condition.wait

        def waiting(*args, **kwargs):
            closing.set()
            return wait(*args, **kwargs)

        monkeypatch.setattr(store._backend, "session_message_payloads", read)
        monkeypatch.setattr(store._condition, "wait", waiting)
        stats = asyncio.create_task(
            AgentStatsService().get_summary(
                tmp_path / "workspace",
                date(2026, 1, 1),
                date(2026, 1, 1),
                transcript_catalog=store,
                backend="qwenpaw",
                include_token_overlay=False,
            ),
        )
        close = None
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            close = asyncio.create_task(asyncio.to_thread(store.close))
            assert await asyncio.to_thread(closing.wait, 5)
            assert not close.done()
            with pytest.raises(SessionStorageInUseError):
                await host.unload("extension-contract")
            with pytest.raises(SessionStorageError, match="shutting down"):
                store.session_message_payloads(start_date="", end_date="")
        finally:
            release.set()
            await stats
            if close is not None:
                await close
            else:
                store.close()
        assert (await host.unload("extension-contract")).clean


async def test_stats_resolves_secondary_storage_off_event_loop(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.agent_stats import service

    threads = []
    original = service.storage_config

    def read_config(path):
        threads.append(threading.get_ident())
        return original(path)

    monkeypatch.setattr(service, "storage_config", read_config)
    await service.AgentStatsService().get_summary(
        tmp_path,
        date(2026, 1, 1),
        date(2026, 1, 1),
        include_token_overlay=False,
    )
    assert threads and all(t != threading.get_ident() for t in threads)


async def test_default_sqlite_chat_registration_remains_lazy(
    tmp_path,
    fresh_registry,
):
    from qwenpaw.app.chats.manager import ChatManager
    from qwenpaw.app.chats.models import ChatSpec
    from qwenpaw.app.chats.repo import JsonChatRepository

    store = create_transcript_catalog(tmp_path)
    live = SimpleNamespace(workspace_dir=tmp_path, transcript_store=store)
    fresh_registry.projector.track_workspace(live)
    try:
        manager = ChatManager(repo=JsonChatRepository(tmp_path / "chats.json"))
        chat = await manager.create_chat(
            ChatSpec(session_id="legacy", user_id="u"),
        )
        assert not store.has_session(
            session_id=chat.session_id,
            user_id=chat.user_id,
            channel=chat.channel,
        )
        assert not list((tmp_path / "transcripts").glob("*.db"))
    finally:
        fresh_registry.projector.forget_workspace(live)
        store.close()


async def test_cancelled_stats_acquisition_closes_owned_storage(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.agent_stats import service

    entered, release = threading.Event(), threading.Event()
    store = SimpleNamespace(close=Mock())

    def acquire(*_):
        entered.set()
        assert release.wait(5)
        return store, True

    monkeypatch.setattr(service, "_summary_storage", acquire)
    task = asyncio.create_task(
        service.AgentStatsService().get_summary(
            tmp_path,
            date(2026, 1, 1),
            date(2026, 1, 1),
            include_token_overlay=False,
        ),
    )
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    store.close.assert_called_once()


async def test_unsupported_storage_version_does_not_invoke_factory(tmp_path):
    source = SOURCE.replace(
        '"external", Storage,',
        '"external", Storage, api_version=2,',
    )
    async with PluginTestHost(tmp_path / "host") as host:
        await host.load(_plugin(tmp_path, source))
        selection = SessionStorageConfig(
            backend="extension-contract/external",
            options={"directory": str(tmp_path / "external")},
        )
        with pytest.raises(ConfigurationException, match="API version"):
            create_transcript_catalog(tmp_path / "workspace", config=selection)
        assert not (tmp_path / "external").exists()


def test_backup_preflights_stopped_plugin_before_writing_any_agent(tmp_path):
    from qwenpaw.backup._ops.create_helpers import add_agent_workspaces

    first = tmp_path / "first"
    first.mkdir()
    (first / "note.txt").write_text("must not be archived before preflight")
    stopped = tmp_path / "stopped"
    stopped.mkdir()
    (stopped / "agent.json").write_text(
        json.dumps(
            {
                "session_storage": {"backend": "unloaded/provider"},
            },
        ),
    )
    with zipfile.ZipFile(tmp_path / "backup.zip", "w") as archive:
        with pytest.raises(
            ConfigurationException,
            match="workspace 'stopped'",
        ):
            add_agent_workspaces(
                archive,
                [
                    ("first", SimpleNamespace(workspace_dir=first)),
                    ("stopped", SimpleNamespace(workspace_dir=stopped)),
                ],
            )
        assert archive.namelist() == []


def test_missing_provider_does_not_open_sqlite(tmp_path):
    selection = SessionStorageConfig(backend="missing/store")
    with pytest.raises(ConfigurationException, match="not available"):
        create_transcript_catalog(tmp_path, config=selection)
    assert not (tmp_path / "transcript_catalog.db").exists()


@pytest.mark.parametrize("storage_first", [False, True])
async def test_plugin_selection_history_checkpoint_backup_and_close(
    tmp_path,
    storage_first,
):
    from qwenpaw.app.chats.manager import ChatManager
    from qwenpaw.app.chats.repo import JsonChatRepository
    from qwenpaw.agents.context.scroll.history import HistoryStore
    from qwenpaw.app.chats.history_store import TranscriptHistoryStore
    from qwenpaw.app.chats.models import ChatSpec
    from qwenpaw.backup._ops.create_helpers import add_files_to_zip
    from qwenpaw.backup.models import BackupMeta, BackupScope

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
                    "running": {
                        "light_context_config": {
                            "scroll_config": {
                                "db_filename": "../shared-history.db",
                            },
                        },
                    },
                },
            ),
        )
        await prepare_storage(selection)
        HistoryStore(tmp_path / "shared-history.db").close()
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
            manager = ChatManager(
                repo=JsonChatRepository(workspace / "chats.json"),
            )
            if storage_first:
                store.start_turn(**identity, turn_id="turn")
            chat = await manager.create_chat(ChatSpec(**identity, name="Test"))
            assert (
                await manager.create_chat(ChatSpec(**identity))
            ).storage_id == chat.storage_id
            assert (
                store.register_session(**identity, storage_id="retry-proposal")
                == chat.storage_id
            )
            if not storage_first:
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
            assert chat.storage_id == storage_id
            archive = tmp_path / "backup.zip"
            metadata = BackupMeta(
                name="Plugin",
                scope=BackupScope(
                    include_global_config=False,
                    include_skill_pool=False,
                ),
            )
            with zipfile.ZipFile(archive, "w") as target:
                assert add_files_to_zip(
                    target,
                    metadata,
                    valid_agents=[("test", live)],
                ) == ["test"]
            assert metadata.sqlite_session_exports == ["test"]
            with zipfile.ZipFile(archive) as source:
                assert source.read(
                    "data/workspaces/test/history.db",
                ).startswith(b"SQLite format 3")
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
