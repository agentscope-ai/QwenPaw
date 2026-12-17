# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Unit tests for the managed MLX inference engine."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

import llamacpp.mlx as mlx_module
from llamacpp.mlx import MLX_LM_VERSION, MlxBackend


def _write_mlx_model(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.json").write_text("{}", encoding="utf-8")
    (path / "model.safetensors").write_bytes(b"weights")
    return path


def test_installability_requires_apple_silicon(monkeypatch, tmp_path):
    backend = MlxBackend()
    monkeypatch.setattr(mlx_module.system_info, "get_os_name", lambda: "linux")
    assert backend.check_installability()[0] is False

    monkeypatch.setattr(mlx_module.system_info, "get_os_name", lambda: "macos")
    monkeypatch.setattr(
        mlx_module.system_info,
        "get_architecture",
        lambda: "x64",
    )
    assert backend.check_installability()[0] is False


def test_installation_requires_matching_marker(monkeypatch, tmp_path):
    backend = MlxBackend()
    backend.target_dir = tmp_path / "mlx"
    backend.venv_dir = backend.target_dir / "venv"
    backend.venv_dir.mkdir(parents=True)
    (backend.venv_dir / "bin").mkdir()
    (backend.venv_dir / "bin" / "python").write_text("", encoding="utf-8")
    assert backend.check_installation()[0] is False

    (backend.venv_dir / ".qwenpaw-mlx-lm-version").write_text(
        MLX_LM_VERSION,
        encoding="utf-8",
    )
    assert backend.check_installation() == (True, "")

    (backend.venv_dir / ".qwenpaw-mlx-lm-version").write_text(
        "99.0.0",
        encoding="utf-8",
    )
    assert backend.check_installation() == (True, "")


def test_resolve_model_dir_rejects_gguf_only_directory(tmp_path):
    path = tmp_path / "gguf-model"
    path.mkdir()
    (path / "model.gguf").write_bytes(b"x")
    with pytest.raises(RuntimeError, match="config.json"):
        MlxBackend._resolve_model_dir(path)


def test_check_installation_recovers_interrupted_swap(tmp_path):
    backend = MlxBackend()
    backend.target_dir = tmp_path / "mlx"
    backend.venv_dir = backend.target_dir / "venv"
    backup = backend.target_dir / "venv.backup-test"
    (backup / "bin").mkdir(parents=True)
    (backup / "bin" / "python").write_text("", encoding="utf-8")
    (backup / ".qwenpaw-mlx-lm-version").write_text(
        MLX_LM_VERSION,
        encoding="utf-8",
    )

    assert backend.check_installation() == (True, "")
    assert backend.venv_dir.exists()
    assert not backup.exists()


@pytest.mark.asyncio
async def test_accelerator_snapshot_does_not_wait_for_device_probe(
    monkeypatch,
):
    backend = MlxBackend()
    monkeypatch.setattr(mlx_module.system_info, "get_os_name", lambda: "macos")
    monkeypatch.setattr(
        mlx_module.system_info,
        "get_architecture",
        lambda: "arm64",
    )
    monkeypatch.setattr(
        mlx_module.system_info,
        "get_macos_version",
        lambda: (15, 0),
    )
    calls: list[str] = []

    def resolve_device_name() -> str:
        calls.append("resolve")
        backend._device_name = "Test GPU"
        return "Test GPU"

    monkeypatch.setattr(backend, "_resolve_device_name", resolve_device_name)

    assert await backend.get_accelerator_snapshot() == {
        "accelerator": "metal",
        "device_name": None,
    }
    assert calls == []
    task = backend._device_probe
    assert task is not None
    await asyncio.wait_for(asyncio.shield(task), timeout=5)
    assert await backend.get_accelerator_snapshot() == {
        "accelerator": "metal",
        "device_name": "Test GPU",
    }
    assert calls == ["resolve"]


def test_build_model_info_uses_absolute_path_as_served_id(tmp_path):
    model_dir = _write_mlx_model(tmp_path / "model")
    resolved = MlxBackend._resolve_model_dir(model_dir)
    info = MlxBackend._build_model_info(
        model_name="mlx-community/demo",
        model_path=resolved,
    )
    assert info.id == str(resolved)
    assert info.name == "mlx-community/demo"
    assert info.model_type == "chat"


@pytest.mark.asyncio
async def test_has_update_compares_installed_and_latest(
    monkeypatch,
    tmp_path,
) -> None:
    backend = MlxBackend()
    backend.target_dir = tmp_path / "mlx"
    backend.venv_dir = backend.target_dir / "venv"
    backend.venv_dir.mkdir(parents=True)
    (backend.venv_dir / "bin").mkdir()
    (backend.venv_dir / "bin" / "python").write_text("", encoding="utf-8")
    (backend.venv_dir / ".qwenpaw-mlx-lm-version").write_text(
        MLX_LM_VERSION,
        encoding="utf-8",
    )

    async def fake_latest() -> str:
        return "99.0.0"

    monkeypatch.setattr(backend, "get_latest_version", fake_latest)
    assert await backend.has_update() is True


@pytest.mark.asyncio
async def test_setup_server_builds_mlx_lm_command(monkeypatch, tmp_path):
    backend = MlxBackend()
    backend.target_dir = tmp_path / "mlx"
    backend.venv_dir = backend.target_dir / "venv"
    backend.log_dir = backend.target_dir / "logs"
    backend.venv_dir.mkdir(parents=True)
    (backend.venv_dir / "bin").mkdir()
    (backend.venv_dir / "bin" / "python").write_text("", encoding="utf-8")
    (backend.venv_dir / ".qwenpaw-mlx-lm-version").write_text(
        MLX_LM_VERSION,
        encoding="utf-8",
    )
    model_dir = _write_mlx_model(tmp_path / "models" / "demo")
    commands: list[list[str]] = []

    async def fake_start(command, **_kwargs):
        commands.append(list(command))
        return SimpleNamespace(pid=123, returncode=None, stdout=None)

    async def fake_ready(timeout=180.0):
        return True

    monkeypatch.setattr(mlx_module, "start_command_async", fake_start)
    monkeypatch.setattr(backend, "server_ready", fake_ready)
    monkeypatch.setattr(backend, "_resolve_server_port", lambda port: 4567)

    result = await backend.setup_server(
        model_dir,
        "mlx-community/demo",
        port=None,
    )

    assert result.port == 4567
    assert result.model_info.id == str(model_dir.resolve())
    command = commands[0]
    assert command[1:3] == ["-m", "mlx_lm"]
    assert command[command.index("server") + 1] == "--model"
    assert command[command.index("--model") + 1] == str(model_dir.resolve())
    assert command[command.index("--port") + 1] == "4567"


@pytest.mark.asyncio
async def test_setup_server_checks_running_users_before_restart(
    monkeypatch,
    tmp_path,
):
    backend = MlxBackend()
    backend.target_dir = tmp_path / "mlx"
    backend.venv_dir = backend.target_dir / "venv"
    backend.log_dir = backend.target_dir / "logs"
    backend.venv_dir.mkdir(parents=True)
    (backend.venv_dir / "bin").mkdir()
    (backend.venv_dir / "bin" / "python").write_text("", encoding="utf-8")
    (backend.venv_dir / ".qwenpaw-mlx-lm-version").write_text(
        MLX_LM_VERSION,
        encoding="utf-8",
    )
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
    monkeypatch.setattr(backend, "_resolve_server_port", lambda port: 4567)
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
    backend = MlxBackend()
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
