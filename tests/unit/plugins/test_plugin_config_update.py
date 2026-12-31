# -*- coding: utf-8 -*-
# pylint: disable=protected-access,redefined-outer-name
"""Config rebuild and enabled flag."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from qwenpaw.plugins.architecture import PluginManifest
from qwenpaw.plugins.lifecycle import PluginState, UnloadMode
from qwenpaw.plugins.loader import PluginLoader
from qwenpaw.plugins.settings import persist_plugin_settings
from qwenpaw.plugins.workspace_projector import WorkspaceProjector
from qwenpaw.runtime.slash_command_registry import SlashCommandRegistry

from .timing import WAIT_TIMEOUT


def _write_plugin(
    root: Path,
    plugin_id: str,
    *,
    body: str = "pass",
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "plugin.json").write_text(
        json.dumps(
            {
                "id": plugin_id,
                "version": "1.0.0",
                "name": plugin_id,
                "entry": {"backend": "main.py"},
            },
        ),
        encoding="utf-8",
    )
    (root / "main.py").write_text(
        "class _P:\n"
        f"    def register(self, api):\n"
        f"        {body}\n"
        "plugin = _P()\n",
        encoding="utf-8",
    )
    return root


def _slash_workspace():
    return SimpleNamespace(
        agent_id="talk",
        plugins=SimpleNamespace(
            slash_command_registry=SlashCommandRegistry(),
        ),
    )


async def _load_with_workspace(
    tmp_path: Path,
    fresh_registry,
    plugin_id: str,
    body: str,
    config: dict | None = None,
):
    workspace = _slash_workspace()
    fresh_registry.projector = WorkspaceProjector(
        live_workspaces=lambda: [workspace],
    )
    fresh_registry.set_workspace_manager(
        SimpleNamespace(agents={"talk": workspace}),
    )
    installed = _write_plugin(
        tmp_path / "plugins" / plugin_id,
        plugin_id,
        body=body,
    )
    loader = PluginLoader(plugin_dirs=[tmp_path / "plugins"])
    loader.registry = fresh_registry
    manifest = PluginManifest.from_dict(
        json.loads((installed / "plugin.json").read_text(encoding="utf-8")),
    )
    await loader.load_plugin(manifest, installed, config)
    await loader.run_plugin_startup_hooks(plugin_id)
    return loader, workspace


@pytest.mark.asyncio
async def test_patch_merges_config_without_changing_put(
    tmp_path, fresh_registry, monkeypatch
):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from qwenpaw.app.routers.plugins import router
    from qwenpaw.config.utils import load_config

    path = tmp_path / "config.json"
    monkeypatch.setattr("qwenpaw.config.utils.get_config_path", lambda: path)
    monkeypatch.setattr("qwenpaw.constant.WORKING_DIR", tmp_path / "work")
    prefs = {
        "realtime_continuity_enabled": False,
        "realtime_memory_summary_enabled": False,
        "realtime_continuity_max_items": 3,
        "realtime_continuity_max_text_length": 200,
        "other": {"nested": True},
    }
    initial = {**prefs, "model": "old"}
    persist_plugin_settings("cfg", config=initial)
    loader, _ = await _load_with_workspace(
        tmp_path, fresh_registry, "cfg", "pass", initial
    )
    app = FastAPI()
    app.state.plugin_loader = loader
    app.include_router(router)
    url = f"{router.prefix}/cfg/config"
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        values = {"provider_id": "openai", "model": "gpt-live-1.2"}
        response = await client.patch(url, json={"config": values})
        assert response.status_code == 200, response.text
        assert load_config(path).plugins["cfg"] == {
            **prefs,
            **values,
            "enabled": True,
        }
        response = await client.put(url, json={"config": {"model": "new"}})
        assert response.status_code == 200, response.text
        assert load_config(path).plugins["cfg"] == {
            "model": "new",
            "enabled": True,
        }


@pytest.mark.asyncio
async def test_update_config_success_replaces_slash(
    tmp_path: Path,
    fresh_registry,
    monkeypatch,
):
    monkeypatch.setattr(
        "qwenpaw.constant.WORKING_DIR",
        tmp_path / "work",
    )
    monkeypatch.setattr(
        "qwenpaw.plugins.settings.persist_plugin_settings",
        lambda *args, **kwargs: None,
    )
    body = (
        "name = api.config.get('cmd', 'old')\n"
        "        api.register_slash_command(name, lambda c, a: None)"
    )
    loader, workspace = await _load_with_workspace(
        tmp_path,
        fresh_registry,
        "cfg",
        body,
        {"cmd": "old"},
    )
    names = workspace.plugins.slash_command_registry.names()
    assert "old" in names
    report = await loader.lifecycle.update_config("cfg", {"cmd": "new"})
    assert report.ok
    names = workspace.plugins.slash_command_registry.names()
    assert "new" in names
    assert "old" not in names


@pytest.mark.asyncio
@pytest.mark.parametrize("restore_fails", [False, True])
async def test_config_write_failure_restores_runtime_and_allows_retry(
    tmp_path: Path,
    fresh_registry,
    monkeypatch,
    restore_fails,
):
    config_path = tmp_path / "config.json"
    monkeypatch.setattr(
        "qwenpaw.constant.WORKING_DIR",
        tmp_path / "work",
    )
    monkeypatch.setattr(
        "qwenpaw.config.utils.get_config_path",
        lambda: config_path,
    )
    persist_plugin_settings("cfg", config={"cmd": "old"})
    before = config_path.read_bytes()
    loader, workspace = await _load_with_workspace(
        tmp_path,
        fresh_registry,
        "cfg",
        "api.register_slash_command(api.config['cmd'], lambda c, a: None)",
        {"cmd": "old"},
    )

    def fail_save(*_args, **_kwargs):
        raise OSError("disk write failed")

    monkeypatch.setattr(
        "qwenpaw.plugins.settings.persist_plugin_settings",
        fail_save,
    )
    if restore_fails:
        reregister = loader.reregister_unlocked

        async def fail_restore(plugin_id, config, **kwargs):
            if config == {"cmd": "old"}:
                raise RuntimeError("old config restore failed")
            await reregister(plugin_id, config, **kwargs)

        monkeypatch.setattr(loader, "reregister_unlocked", fail_restore)
    report = await loader.lifecycle.update_config("cfg", {"cmd": "new"})
    assert not report.ok
    assert "disk write failed" in report.errors
    assert config_path.read_bytes() == before
    if restore_fails:
        assert report.needs_restart
        assert "restore failed: old config restore failed" in report.errors
        assert loader.lifecycle.get_instance("cfg").state is PluginState.FAILED
        assert loader.get_loaded_plugin("cfg").status == "failed"
        assert not workspace.plugins.slash_command_registry.names()
        return
    assert not report.needs_restart
    assert loader.lifecycle.get_instance("cfg").config == {"cmd": "old"}
    assert workspace.plugins.slash_command_registry.names() == ["old"]
    assert config_path.read_bytes() == before

    monkeypatch.setattr(
        "qwenpaw.plugins.settings.persist_plugin_settings",
        persist_plugin_settings,
    )
    report = await loader.lifecycle.update_config("cfg", {"cmd": "retry"})
    assert report.ok
    assert loader.lifecycle.get_instance("cfg").config == {"cmd": "retry"}
    assert workspace.plugins.slash_command_registry.names() == ["retry"]
    assert json.loads(config_path.read_text(encoding="utf-8"))["plugins"][
        "cfg"
    ]["cmd"] == ("retry")


@pytest.mark.asyncio
@pytest.mark.parametrize("save_succeeds", [False, True])
async def test_cancel_during_config_save_keeps_runtime_and_disk_consistent(
    tmp_path: Path,
    fresh_registry,
    monkeypatch,
    save_succeeds,
    bounded_dependency_environment,
):
    config_path = tmp_path / "config.json"
    monkeypatch.setattr(
        "qwenpaw.constant.WORKING_DIR",
        tmp_path / "work",
    )
    monkeypatch.setattr(
        "qwenpaw.config.utils.get_config_path",
        lambda: config_path,
    )
    persist_plugin_settings("cfg", config={"cmd": "old"})
    loader, workspace = await _load_with_workspace(
        tmp_path,
        fresh_registry,
        "cfg",
        "api.register_slash_command(api.config['cmd'], lambda c, a: None)",
        {"cmd": "old"},
    )
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def blocked_save(*args, **kwargs):
        loop.call_soon_threadsafe(started.set)
        if not release.wait(timeout=WAIT_TIMEOUT * 2):
            raise TimeoutError("test did not release config writer")
        if not save_succeeds:
            raise OSError("disk write failed")
        persist_plugin_settings(*args, **kwargs)

    monkeypatch.setattr(
        "qwenpaw.plugins.settings.persist_plugin_settings",
        blocked_save,
    )
    task = asyncio.create_task(
        loader.lifecycle.update_config("cfg", {"cmd": "new"}),
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=WAIT_TIMEOUT)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    expected = "new" if save_succeeds else "old"
    assert loader.lifecycle.get_instance("cfg").config == {"cmd": expected}
    assert workspace.plugins.slash_command_registry.names() == [expected]
    assert json.loads(config_path.read_text(encoding="utf-8"))["plugins"][
        "cfg"
    ]["cmd"] == (expected)
    # A cancelled update must also release the lifecycle lock for a retry.
    monkeypatch.setattr(
        "qwenpaw.plugins.settings.persist_plugin_settings",
        persist_plugin_settings,
    )
    report = await asyncio.wait_for(
        loader.lifecycle.update_config("cfg", {"cmd": "retry"}),
        timeout=WAIT_TIMEOUT,
    )
    assert report.ok


@pytest.mark.asyncio
async def test_set_enabled_unloads(
    tmp_path: Path,
    fresh_registry,
    monkeypatch,
):
    monkeypatch.setattr(
        "qwenpaw.constant.WORKING_DIR",
        tmp_path / "work",
    )
    monkeypatch.setattr(
        "qwenpaw.plugins.settings.persist_plugin_settings",
        lambda *args, **kwargs: None,
    )
    loader, _workspace = await _load_with_workspace(
        tmp_path,
        fresh_registry,
        "sw",
        "api.register_slash_command('ping', lambda c, a: None)",
    )
    report = await loader.lifecycle.set_enabled("sw", False)
    assert report.mode is UnloadMode.UNLOAD
    assert "sw" not in loader.get_all_loaded_plugins()
