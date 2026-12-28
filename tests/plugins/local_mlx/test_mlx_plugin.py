# -*- coding: utf-8 -*-
"""Standalone MLX plugin: runtime, models, provider and manifest."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import local_mlx.mlx as mlx_module
from local_mlx.manager import MlxModelManager
from local_mlx.mlx import MLX_LM_VERSION, MLX_VERSION, MlxBackend
from local_mlx.model_manager import ModelManager
from local_mlx.model_types import DownloadSource
from local_mlx.provider import MlxProvider
from qwenpaw.plugins.architecture import PluginManifest


def _write_mlx_model(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.json").write_text("{}", encoding="utf-8")
    (path / "model.safetensors").write_bytes(b"weights")
    return path


def _write_fake_venv(
    backend: MlxBackend,
    venv_dir: Path | None = None,
) -> None:
    directory = venv_dir or backend.venv_dir
    python_path = backend._venv_python_for(directory)
    python_path.parent.mkdir(parents=True, exist_ok=True)
    python_path.write_text("", encoding="utf-8")
    (directory / ".qwenpaw-mlx-lm-version").write_text(
        MLX_LM_VERSION,
        encoding="utf-8",
    )
    (directory / ".qwenpaw-mlx-version").write_text(
        MLX_VERSION,
        encoding="utf-8",
    )


def __call_plugin_manifest():
    import json

    source = Path(__file__).resolve().parents[3] / "plugins/provider/local-mlx"
    return PluginManifest.from_dict(
        json.loads((source / "plugin.json").read_text(encoding="utf-8")),
    )


def test_manifest_declares_provider_and_frontend():
    manifest = __call_plugin_manifest()
    assert manifest.id == "local-mlx"
    assert manifest.plugin_type == "provider"
    assert manifest.entry.backend == "plugin.py"
    assert manifest.entry.frontend == "frontend/dist/index.js"
    assert "providers" in manifest.sdk["capabilities"]


def test_installability_requires_apple_silicon(monkeypatch, tmp_path):
    backend = MlxBackend(tmp_path)
    monkeypatch.setattr(mlx_module.system_info, "get_os_name", lambda: "linux")
    assert backend.check_installability()[0] is False
    monkeypatch.setattr(mlx_module.system_info, "get_os_name", lambda: "macos")
    monkeypatch.setattr(
        mlx_module.system_info,
        "get_architecture",
        lambda: "x64",
    )
    assert backend.check_installability()[0] is False
    monkeypatch.setattr(
        mlx_module.system_info,
        "get_architecture",
        lambda: "arm64",
    )
    monkeypatch.setattr(
        mlx_module.system_info,
        "get_macos_version",
        lambda: (13, 6),
    )
    assert backend.check_installability()[0] is False


def test_installation_requires_matching_marker(tmp_path):
    backend = MlxBackend(tmp_path)
    python_path = backend.venv_python
    python_path.parent.mkdir(parents=True, exist_ok=True)
    python_path.write_text("", encoding="utf-8")
    assert backend.check_installation()[0] is False
    (backend.venv_dir / ".qwenpaw-mlx-lm-version").write_text(
        MLX_LM_VERSION,
        encoding="utf-8",
    )
    assert backend.check_installation()[0] is False
    (backend.venv_dir / ".qwenpaw-mlx-version").write_text(
        MLX_VERSION,
        encoding="utf-8",
    )
    assert backend.check_installation() == (True, "")
    (backend.venv_dir / ".qwenpaw-mlx-lm-version").write_text(
        "99.0.0",
        encoding="utf-8",
    )
    assert backend.check_installation() == (True, "")
    (backend.venv_dir / ".qwenpaw-mlx-version").write_text(
        "0.32.2",
        encoding="utf-8",
    )
    assert backend.check_installation()[0] is False


def test_check_installation_recovers_interrupted_swap(tmp_path):
    backend = MlxBackend(tmp_path)
    backup = backend.target_dir / "venv.backup-test"
    _write_fake_venv(backend, backup)
    assert backend.check_installation() == (True, "")
    assert backend.venv_dir.exists()
    assert not backup.exists()


def test_resolve_model_dir_rejects_gguf_only_directory(tmp_path):
    path = tmp_path / "gguf-model"
    path.mkdir()
    (path / "model.gguf").write_bytes(b"x")
    with pytest.raises(RuntimeError, match="config.json"):
        MlxBackend._resolve_model_dir(path)


@pytest.mark.asyncio
async def test_setup_server_builds_mlx_lm_command(monkeypatch, tmp_path):
    backend = MlxBackend(tmp_path)
    _write_fake_venv(backend)
    model_dir = _write_mlx_model(tmp_path / "models" / "demo")
    commands: list[list[str]] = []

    async def fake_start(command, **_kwargs):
        commands.append(list(command))
        return SimpleNamespace(pid=123, returncode=None, stdout=None)

    async def fake_ready(timeout=180.0):
        return True

    monkeypatch.setattr(mlx_module, "start_command_async", fake_start)
    monkeypatch.setattr(backend, "server_ready", fake_ready)
    monkeypatch.setattr(
        backend,
        "_resolve_server_port",
        lambda port: 4567,
    )

    result = await backend.setup_server(model_dir, "mlx-community/demo")

    assert result.port == 4567
    assert result.model_info.id == str(model_dir.resolve())
    command = commands[0]
    assert command[1:3] == ["-m", "mlx_lm"]
    assert command[command.index("--model") + 1] == str(model_dir.resolve())
    assert command[command.index("--port") + 1] == "4567"


@pytest.mark.asyncio
async def test_setup_server_checks_running_users_before_restart(
    monkeypatch,
    tmp_path,
):
    backend = MlxBackend(tmp_path)
    _write_fake_venv(backend)
    first = _write_mlx_model(tmp_path / "models" / "first")
    second = _write_mlx_model(tmp_path / "models" / "second")
    process = SimpleNamespace(pid=123, returncode=None, stdout=None)

    async def fake_start(command, **_kwargs):
        del command
        return process

    async def fake_ready(timeout=180.0):
        del timeout
        return True

    monkeypatch.setattr(mlx_module, "start_command_async", fake_start)
    monkeypatch.setattr(backend, "server_ready", fake_ready)
    monkeypatch.setattr(
        backend,
        "_resolve_server_port",
        lambda port: 4567,
    )
    await backend.setup_server(first, "mlx-community/first")

    checked = []

    def busy(pid):
        checked.append(pid)
        raise RuntimeError("server is busy")

    with pytest.raises(RuntimeError, match="server is busy"):
        await backend.setup_server(
            second,
            "mlx-community/second",
            before_restart=busy,
        )

    assert checked == [123]
    assert backend._server_model_name == "mlx-community/first"
    assert backend._server_process is process


@pytest.mark.asyncio
async def test_close_stops_mlx_server(monkeypatch, tmp_path):
    backend = MlxBackend(tmp_path)
    stopped = []

    async def fake_shutdown():
        stopped.append("server")

    monkeypatch.setattr(backend, "shutdown_server", fake_shutdown)
    process = SimpleNamespace(
        returncode=None,
        terminate=lambda: stopped.append("install"),
    )
    backend._install_process = process
    await backend.close()
    assert stopped == ["install", "server"]
    assert backend._cancel_requested is True


def test_model_manager_lists_and_removes_mlx_models(tmp_path):
    manager = ModelManager(data_dir=tmp_path)
    model_dir = _write_mlx_model(
        tmp_path / "models" / "mlx-community" / "demo",
    )
    assert manager.is_downloaded("mlx-community/demo") is True
    listed = manager.list_downloaded_models()
    assert [model.id for model in listed] == ["mlx-community/demo"]
    assert listed[0].local_path == str(model_dir.resolve())
    with pytest.raises(RuntimeError, match="running"):
        manager.remove_downloaded_model(
            "mlx-community/demo",
            running_model_id="mlx-community/demo",
        )
    manager.remove_downloaded_model("mlx-community/demo")
    assert not model_dir.exists()


def test_model_download_only_accepts_huggingface(tmp_path):
    manager = ModelManager(data_dir=tmp_path)
    with pytest.raises(ValueError, match="Hugging Face"):
        manager.start_download(
            "mlx-community/demo",
            source="modelscope",  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="owner/model"):
        manager.start_download("not-a-repo")


@pytest.mark.asyncio
async def test_manager_auto_update_defers_while_server_runs(tmp_path):
    manager = MlxModelManager()
    manager._backend = SimpleNamespace(
        get_server_status=lambda: {"running": True},
        is_server_transitioning=lambda: False,
        check_installation=lambda: (True, ""),
        check_installability=lambda: (True, ""),
    )
    manager._config = SimpleNamespace(auto_update=True)
    assert await manager.auto_update_once() == "deferred"


class _FakeManager:
    def __init__(self):
        self.status = {
            "running": False,
            "port": None,
            "model_name": None,
            "pid": None,
        }
        self.setup_calls = []

    def get_server_status(self):
        return dict(self.status)

    async def ensure_server(self, model_id, before_restart=None):
        del before_restart
        self.setup_calls.append(model_id)
        self.status = {
            "running": True,
            "port": 5123,
            "model_name": model_id,
            "pid": 4321,
        }
        return SimpleNamespace(
            port=5123,
            model_info=SimpleNamespace(
                id=model_id,
                name=model_id,
                model_type="chat",
                supports_multimodal=False,
                supports_image=False,
                supports_video=False,
                probe_source="probed",
            ),
        )


@pytest.mark.asyncio
async def test_provider_publishes_mlx_endpoint():
    provider = MlxProvider(context=SimpleNamespace())
    provider._manager = _FakeManager()
    provider._started = True
    provider.handle = SimpleNamespace(
        update=AsyncMock(),
        select=AsyncMock(),
        clear_selection=AsyncMock(),
        published_model_ids=["mlx-community/demo"],
    )
    result = await provider.start_server("mlx-community/demo")
    assert result.port == 5123
    provider.handle.update.assert_awaited_once()
    provider.handle.select.assert_awaited_once()


@pytest.mark.asyncio
async def test_manager_close_respects_cancellation(tmp_path):
    manager = MlxModelManager()
    await manager.start(tmp_path)
    await manager.close()


@pytest.mark.asyncio
async def test_plugin_loads_through_real_host(tmp_path):
    from qwenpaw.plugins.testing import PluginTestHost

    source = Path(__file__).resolve().parents[3] / "plugins/provider/local-mlx"
    async with PluginTestHost(tmp_path / "host") as host:
        result = await host.install(source)
        assert result.ok is True, result.errors
        assert result.plugin_id == "local-mlx"
        assert result.status == "active"
