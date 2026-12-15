# -*- coding: utf-8 -*-
"""Harness discovery and migration through private host integration points."""

import hashlib
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.plugins.testing import PluginTestHost
from .test_sdk_harness import package


async def test_boot_discovery_preserves_failed_harness_across_load_phases(
    tmp_path,
):
    async with PluginTestHost(tmp_path / "host") as host:
        plugins = host.root / "plugins"
        plugins.mkdir(exist_ok=True)
        root = package(plugins)
        marker = tmp_path / "entry-executed"
        (root / "main.py").write_text(
            "from pathlib import Path\n"
            f"marker = Path({str(marker)!r})\n"
            "marker.write_text(marker.read_text() + 'x' "
            "if marker.exists() else 'x')\n"
            "raise RuntimeError('entry failed')\n",
            encoding="utf-8",
        )

        await host._loader.load_all_plugins(types=["channel"])
        assert host.list_harnesses()[0]["status"] == "disabled"
        assert not marker.exists()

        await host._loader.load_all_plugins()
        record = host._loader.get_loaded_plugin("author-owner")
        assert record.status == "failed"
        for types in (["channel"], None):
            await host._loader.load_all_plugins(types=types)
            assert host.list_harnesses()[0]["status"] == "failed"
            assert host._loader.get_loaded_plugin("author-owner") is record
        assert marker.read_text() == "x"


@pytest.mark.parametrize("missing_dependency", [False, True])
async def test_offline_migration_prepares_saved_harness_without_execution(
    tmp_path,
    monkeypatch,
    missing_dependency,
):
    from qwenpaw.plugins.harness_migration import migrate_legacy_harnesses

    async with PluginTestHost(tmp_path / "host") as host:
        await host._workspace("default")
        workspace = await host._workspace("legacy")
        agent_path = workspace.workspace_dir / "agent.json"
        agent = json.loads(agent_path.read_text(encoding="utf-8"))
        agent.update(backend="codex", backend_settings={"model": "saved"})
        agent_path.write_text(json.dumps(agent), encoding="utf-8")
        config_path = host.root / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config.setdefault("plugins", {})["qwenpaw-harness-codex"] = {
            "enabled": False,
        }
        config_path.write_text(json.dumps(config), encoding="utf-8")
        before = config_path.read_bytes(), agent_path.read_bytes()
        prepared = tmp_path / "prepared"
        prepared.mkdir()
        root = package(prepared, "qwenpaw-harness-codex")
        (root / "main.py").write_text(
            "raise AssertionError('offline migration executed entry')\n",
            encoding="utf-8",
        )
        if missing_dependency:
            (root / "requirements.txt").write_text(
                "qwenpaw-offline-migration-absent==1\n",
                encoding="utf-8",
            )

        def forbid_process(*_args, **_kwargs):
            pytest.fail("Offline migration launched a dependency installer")

        monkeypatch.setattr("subprocess.Popen", forbid_process)
        preview = (await migrate_legacy_harnesses(prepared))["plugins"][0]
        assert preview["agents"] == ["legacy"]
        assert preview["enabled"] is False
        assert preview["missing_dependencies"] == (
            ["qwenpaw-offline-migration-absent==1"]
            if missing_dependency
            else []
        )
        assert preview["action"] == (
            "prepare-dependencies" if missing_dependency else "install"
        )
        assert preview["result"] == "not-applied"
        target = host.root / "plugins" / "qwenpaw-harness-codex"
        assert not target.exists()

        applied = (await migrate_legacy_harnesses(prepared, apply=True))[
            "plugins"
        ][0]
        assert applied["result"] == (
            "not-prepared" if missing_dependency else "installed"
        )
        assert target.is_dir() == (not missing_dependency)
        if not missing_dependency:
            for name in ("main.py", "plugin.json"):
                assert (target / name).read_bytes() == (
                    root / name
                ).read_bytes()
        assert (config_path.read_bytes(), agent_path.read_bytes()) == before
        assert host._loader.get_loaded_plugin("qwenpaw-harness-codex") is None


@pytest.mark.parametrize(
    "case",
    [
        "official",
        "disabled",
        "uninstalled",
        "modified",
        "race",
        "missing",
        "rollback",
    ],
)
async def test_bundled_codex_upgrade_is_conditional_and_preserves_state(
    tmp_path, monkeypatch, case
):
    from qwenpaw.installation_origin import (
        origin_from_platform_url,
        read_plugin_origin,
        write_plugin_origin,
    )
    from qwenpaw.plugins import harness_migration as migration
    from qwenpaw.plugins.settings import record_plugin_uninstall

    plugin_id = "qwenpaw-harness-codex"
    async with PluginTestHost(tmp_path / "host") as host:
        plugins = host.root / "plugins"
        plugins.mkdir(exist_ok=True)
        installed = package(plugins, plugin_id)
        adapter = installed / "adapter.py"
        adapter.write_bytes(b"# upstream code\n")
        source_url = "https://platform.agentscope.io/plugins/@qwenpaw/codex"
        write_plugin_origin(
            plugins, plugin_id, origin_from_platform_url(source_url, "plugin", "1.0.0")
        )
        fingerprint = hashlib.sha256(
            b"adapter.py\0" + hashlib.sha256(adapter.read_bytes()).digest()
        ).hexdigest()
        monkeypatch.setattr(migration, "_CODEX_RELEASE_FILES", ("adapter.py",))
        monkeypatch.setattr(migration, "_CODEX_1_0_1_HASH", fingerprint)

        bundled = package(tmp_path, plugin_id)
        manifest = bundled / "plugin.json"
        declaration = json.loads(manifest.read_text())
        declaration["version"] = "1.1.2"
        manifest.write_text(json.dumps(declaration))
        (bundled / "main.py").write_text("raise AssertionError('executed at install')")
        frontend = bundled / migration._CODEX_FRONTEND
        frontend.parent.mkdir(parents=True)
        if case != "missing":
            frontend.write_text("export {};")

        if case == "modified":
            adapter.write_text("# local changes")
        if case == "uninstalled":
            record_plugin_uninstall(plugin_id, plugins_dir=plugins)

        @asynccontextmanager
        async def source():
            if case == "race":
                adapter.write_text("# changed by a concurrent plugin update")
            yield bundled

        monkeypatch.setattr(migration, "_bundled_codex_source", source)
        if case == "rollback":
            async def fail_after_swap(*_args, **_kwargs):
                assert json.loads((installed / "plugin.json").read_text())[
                    "version"
                ] == "1.1.2"
                raise RuntimeError("interrupted while preparing the new record")

            monkeypatch.setattr(host._loader, "_inactive_record", fail_after_swap)
        saved = host.root / "workspaces/default/plugin-data" / plugin_id
        saved.mkdir(parents=True, exist_ok=True)
        binding = saved / "codex_sessions.json"
        binding.write_text('{"test":"original-thread"}')
        config = host.root / "config.json"
        original_config = config.read_bytes() if config.is_file() else None

        if case in {"missing", "race"}:
            with pytest.raises(ValueError, match="Invalid bundled|changed before"):
                await migration.upgrade_installed_codex(host._loader, {})
        elif case == "rollback":
            with pytest.raises(RuntimeError, match="interrupted while preparing"):
                await migration.upgrade_installed_codex(host._loader, {})
        else:
            assert await migration.upgrade_installed_codex(
                host._loader, {"enabled": case != "disabled"}
            ) is (case == "official")
        version = json.loads((installed / "plugin.json").read_text())["version"]
        assert version == ("1.1.2" if case == "official" else "1.0.0")
        assert read_plugin_origin(plugins, plugin_id) == origin_from_platform_url(
            source_url, "plugin", version
        )
        assert binding.read_text() == '{"test":"original-thread"}'
        assert (config.read_bytes() if config.is_file() else None) == original_config
        assert host._loader.get_loaded_plugin(plugin_id) is None
        if case == "official":
            assert not await migration.upgrade_installed_codex(host._loader, {})


@pytest.mark.parametrize(
    "mode, install_sdk",
    [
        ("local", False),
        ("device", False),
        ("environment", False),
        ("missing", True),
        ("embedded", True),
        ("boot", False),
    ],
)
async def test_codex_only_prepares_fallback_for_missing_cli(
    tmp_path, monkeypatch, mode, install_sdk
):
    import sys

    from qwenpaw.plugins.architecture import PluginManifest
    from qwenpaw.plugins.dependency_gate import GateDecision
    from qwenpaw.plugins.python_backend import PythonBackend

    source = Path(__file__).resolve().parents[3] / "plugins/harness/codex"
    manifest = PluginManifest.model_validate_json(
        (source / "plugin.json").read_text()
    )
    # Keep the install decision independent of the developer's machine.
    directory = tmp_path / ("Codex.app" if mode == "embedded" else "bin")
    directory.mkdir()
    cli = directory / ("codex.exe" if sys.platform == "win32" else "codex")
    cli.touch(mode=0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv(
        "PATH", str(directory if mode in {"local", "embedded"} else tmp_path)
    )
    monkeypatch.delenv("CODEX_BINARY", raising=False)
    if mode == "environment":
        monkeypatch.setenv("CODEX_BINARY", str(cli))
    settings = {}
    if mode == "device":
        settings["harness_defaults"] = {"codex": {"binary": str(cli)}}
    monkeypatch.setattr(
        "qwenpaw.config.utils.load_config",
        lambda: SimpleNamespace(plugins={manifest.id: settings}),
    )
    if mode == "boot":

        def no_probe():
            pytest.fail("boot must not probe local Codex installations")

        monkeypatch.setattr(
            "qwenpaw.plugins.harness_migration.needs_codex_cli", no_probe
        )
    ensure = AsyncMock(return_value=GateDecision(True, True))
    backend = PythonBackend(SimpleNamespace(ensure_dependencies=ensure))
    description = backend.describe(source, manifest)
    assert not description.requirements
    await backend.prepare(
        description, allow_install=mode != "boot", probe=False
    )
    assert ensure.await_args.kwargs["additional_requirements"] == (
        ("openai-codex==0.144.4",) if install_sdk else ()
    )
