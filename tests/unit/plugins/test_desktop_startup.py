# -*- coding: utf-8 -*-
"""Regression tests for desktop plugin startup and import cleanup."""

import asyncio
import subprocess
import sys
import threading
from types import SimpleNamespace

from qwenpaw.plugins import channel_bootstrap, module_isolation
from qwenpaw.plugins.architecture import PluginEntryPoints, PluginManifest
from qwenpaw.plugins.loader import PluginLoader


def test_bootstrap_defers_backup_manager():
    subprocess.run(
        [
            sys.executable,
            f"-c",
            f"import sys, qwenpaw.constant\n"
            f"assert 'qwenpaw.backup.manager' not in sys.modules\n"
            f"assert 'qwenpaw.app.chats.api' not in sys.modules\n",
        ],
        check=True,
    )


async def test_startup_skips_busy_unrelated_plugin(tmp_path, monkeypatch):
    loader = PluginLoader(plugin_dirs=[tmp_path])
    manifest = PluginManifest(
        id=f"unrelated",
        name=f"Unrelated",
        version=f"1.0.0",
        entry=PluginEntryPoints(backend=f"plugin.py"),
    )
    monkeypatch.setattr(
        loader,
        f"discover_plugins",
        lambda **_: [(manifest, tmp_path)],
    )
    async with loader.plugin_lifecycle(manifest.id):
        await asyncio.wait_for(
            asyncio.create_task(loader.load_all_plugins(types=[f"memory"])),
            timeout=2,
        )


def test_probe_preserves_existing_bare_binding(tmp_path, monkeypatch):
    name = f"desktop_probe_existing"
    existing = SimpleNamespace(__file__=str(tmp_path / f"existing.py"))
    monkeypatch.setitem(sys.modules, name, existing)
    entry = tmp_path / f"plugin.py"
    entry.write_text(
        f"import sys\nsys.modules[{name!r}] = sys.modules[__name__]\n"
        f"plugin = object()\n",
        encoding=f"utf-8",
    )
    module_isolation.probe_plugin_source(f"test-probe", tmp_path, entry)
    assert sys.modules.get(name) is existing


async def test_module_filter_keeps_plugin_and_late_imports(
    tmp_path,
    monkeypatch,
):
    root = tmp_path / f"plugin"
    root.mkdir()
    outside = tmp_path / f"host.py"
    inside = root / f"bare.py"
    host = SimpleNamespace(__file__=str(outside))
    bare = SimpleNamespace(__file__=str(inside))
    monkeypatch.setitem(sys.modules, f"desktop_host", host)
    monkeypatch.setitem(sys.modules, f"desktop_bare", bare)
    main_thread = threading.get_ident()
    norm = module_isolation._norm
    calls = []

    def trace(path):
        if str(path) == str(outside):
            calls.append(threading.get_ident())
        return norm(path)

    monkeypatch.setattr(module_isolation, f"_norm", trace)
    ignored = await module_isolation.unrelated_module_files(root)
    assert str(outside) in ignored
    state = module_isolation.snapshot_plugin_import_state(
        f"test",
        root,
        ignored,
    )
    assert state[f"bare"][f"desktop_bare"] is bare
    monkeypatch.setitem(sys.modules, f"desktop_late", bare)
    module_isolation.sweep_bare_tree_modules(root, ignored_files=ignored)
    assert sys.modules[f"desktop_host"] is host
    assert f"desktop_bare" not in sys.modules
    assert f"desktop_late" not in sys.modules
    assert main_thread not in calls


def test_read_admission_skips_bundle_fingerprint(tmp_path, monkeypatch):
    loader = PluginLoader(plugin_dirs=[])
    runtime = SimpleNamespace(
        python_executable=tmp_path / f"python",
        support_root=tmp_path,
        dependency_paths=(tmp_path,),
        dependency_install_target=tmp_path / f"writable",
        runtime_identity={f"version": [3, 13]},
    )
    monkeypatch.setattr(loader.registry, f"channel_runtime", runtime)
    monkeypatch.setattr(f"qwenpaw.plugins.loader._is_frozen", lambda: True)
    calls = []
    monkeypatch.setattr(
        channel_bootstrap,
        f"dependency_metadata_identity",
        lambda *args: calls.append(args),
    )
    assert loader._admission_identity() == runtime.runtime_identity
    assert not calls
    loader._dependency_environment()
    assert len(calls) == 1
