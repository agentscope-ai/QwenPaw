# -*- coding: utf-8 -*-
"""Lifecycle and model download facade for the standalone MLX plugin."""

# The manager owns both internal components.
# pylint: disable=protected-access

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, Field, ValidationError

from .io_helpers import finish, run_io
from .mlx import MlxBackend
from .model_manager import ModelManager
from .model_types import DownloadSource, LocalModelConfig, LocalModelInfo

logger = logging.getLogger(__name__)


class _StoredConfig(BaseModel):
    port: int | None = Field(default=None, ge=1, le=65535)
    auto_update: bool = Field(
        default=False,
        description="Automatically install MLX runtime updates when idle.",
    )


def _read_stored_config(config_path: Path) -> _StoredConfig:
    """Read persisted settings, falling back to defaults when unusable."""
    if not config_path.exists():
        return _StoredConfig()
    try:
        with open(config_path, "r", encoding="utf-8") as file_obj:
            payload = json.load(file_obj)
        return _StoredConfig.model_validate(payload)
    except (OSError, ValueError, ValidationError) as exc:
        logger.warning(
            "Failed to load MLX config from %s: %s",
            config_path,
            exc,
        )
        return _StoredConfig()


class MlxModelManager:  # pylint: disable=too-many-public-methods
    """Single entry point for MLX runtime, model downloads and server control."""

    CONFIG_FILE_NAME = "config.json"

    def __init__(self) -> None:
        self._server_lifecycle_lock = asyncio.Lock()
        self._model_manager: Any = None
        self._backend: Any = None
        self._config_path: Path | None = None
        self._config = _StoredConfig()

    async def start(self, data_dir: Path) -> None:
        def initialize():
            self._model_manager = ModelManager(data_dir=data_dir)
            self._backend = MlxBackend(data_dir=data_dir)
            self._config_path = data_dir / self.CONFIG_FILE_NAME
            self._config = self._load_config()

        await run_io(initialize)

    async def close(self) -> None:
        operations = []
        model_manager = getattr(self, "_model_manager", None)
        if model_manager is not None:
            operations.append(
                (
                    "model download",
                    run_io(model_manager._download_controller.close),
                ),
            )
        backend = getattr(self, "_backend", None)
        if backend is not None:

            async def stop_backend():
                await backend.close()

            operations.append(("MLX backend", stop_backend()))
        results = await asyncio.gather(
            *(operation for _, operation in operations),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, asyncio.CancelledError):
                raise result
        errors = [
            f"{name}: {result}"
            for (name, _), result in zip(operations, results)
            if isinstance(result, BaseException)
        ]
        if errors:
            raise RuntimeError("; ".join(errors))

    def _load_config(self) -> _StoredConfig:
        return _read_stored_config(self._config_path)

    @staticmethod
    def _write_config_file(config_path, payload: dict[str, Any]) -> None:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(config_path, "w", encoding="utf-8") as file_obj:
            json.dump(payload, file_obj, ensure_ascii=False, indent=2)
        try:
            config_path.chmod(0o600)
        except OSError:
            pass

    async def _save_config(self, config: _StoredConfig) -> None:
        await run_io(
            self._write_config_file,
            self._config_path,
            config.model_dump(),
        )

    def get_config(self) -> LocalModelConfig:
        return LocalModelConfig(**self._config.model_dump())

    async def _update_config(self, **updates: Any) -> None:
        async with self._server_lifecycle_lock:
            updated = self._config.model_copy(update=updates)

            async def persist() -> None:
                await self._save_config(updated)
                self._config = updated

            await finish(persist())

    async def set_port(self, port: int | None) -> None:
        await self._update_config(port=port)

    async def set_auto_update(self, enabled: bool) -> None:
        await self._update_config(auto_update=bool(enabled))

    def check_installation(self) -> tuple[bool, str]:
        return self._backend.check_installation()

    def check_installability(self) -> tuple[bool, str]:
        return self._backend.check_installability()

    async def get_accelerator_snapshot(self) -> dict[str, str | None]:
        try:
            return await self._backend.get_accelerator_snapshot()
        except (RuntimeError, ValueError, OSError) as exc:
            logger.debug("Failed to read MLX accelerator: %s", exc)
            return {"accelerator": None, "device_name": None}

    async def get_version_snapshot(self) -> str | None:
        if not self.check_installation()[0]:
            return None
        try:
            return await self._backend.get_version_snapshot()
        except (RuntimeError, ValueError, OSError) as exc:
            logger.debug("Failed to read MLX version: %s", exc)
            return None

    async def start_runtime_download(self, version: str | None = None) -> bool:
        """Start installing or updating mlx-lm; return whether the server stopped."""
        async with self._server_lifecycle_lock:
            server_was_running = bool(
                self._backend.get_server_status().get("running"),
            )
            if server_was_running:
                await self._backend.shutdown_server()
            target_version = version
            if target_version is None:
                target_version = await self._backend.get_latest_version()
            self._backend.start_download(version=target_version)
            return server_was_running

    def get_runtime_download_progress(self) -> dict[str, Any]:
        return self._backend.get_download_progress()

    def get_server_status(self) -> dict[str, Any]:
        return self._backend.get_server_status()

    def is_server_transitioning(self) -> bool:
        return self._backend.is_server_transitioning()

    def cancel_runtime_download(self) -> None:
        self._backend.cancel_download()

    async def has_update(self) -> bool:
        return await self._backend.has_update()

    def _server_busy(self) -> bool:
        return bool(
            self._backend.get_server_status().get("running")
            or self._backend.is_server_transitioning(),
        )

    async def auto_update_once(self) -> str:
        """Install a newer mlx-lm release only while the server is idle."""
        if not self._config.auto_update:
            return "disabled"
        if not self.check_installation()[0]:
            return "not-installed"
        if not self.check_installability()[0]:
            return "unsupported"
        if self._server_busy():
            return "deferred"
        if self._backend.is_download_active():
            return "downloading"
        if not await self.has_update():
            return "up-to-date"
        async with self._server_lifecycle_lock:
            if not self._config.auto_update:
                return "disabled"
            if self._server_busy():
                return "deferred"
            if self._backend.is_download_active():
                return "downloading"
            self._backend.start_download(
                version=await self._backend.get_latest_version(),
            )
        return "started"

    async def run_auto_update_once(self) -> dict[str, str]:
        return {"mlx": await self.auto_update_once()}

    def get_recommended_models(self) -> list[LocalModelInfo]:
        return self._model_manager.get_recommended_models()

    def is_model_downloaded(self, model_name: str) -> bool:
        return self._model_manager.is_downloaded(model_name)

    def list_downloaded_models(self) -> list[LocalModelInfo]:
        return self._model_manager.list_downloaded_models()

    def start_model_download(
        self,
        model_id: str,
        source: DownloadSource | None = None,
    ) -> None:
        self._model_manager.download_model(model_id, source=source)

    def get_model_download_progress(self) -> dict[str, Any]:
        return self._model_manager.get_download_progress()

    def cancel_model_download(self) -> None:
        self._model_manager.cancel_download()

    def remove_downloaded_model(self, model_id: str) -> None:
        status = self.get_server_status()
        self._model_manager.remove_downloaded_model(
            model_id,
            running_model_id=status["model_name"]
            if status["running"]
            else None,
        )

    async def server_ready(self, timeout: float = 180.0) -> bool:
        return await self._backend.server_ready(timeout=timeout)

    async def ensure_server(
        self,
        model_id: str,
        before_restart: Callable[[int], None] | None = None,
    ):
        """Start the MLX server for the specified downloaded model."""
        async with self._server_lifecycle_lock:
            model_path = self._model_manager.get_model_dir(model_id)
            if not self._model_manager.is_downloaded(model_id):
                raise FileNotFoundError(f"Model not found: {model_id}")
            installed, message = self.check_installation()
            if not installed:
                raise RuntimeError(message or "MLX runtime is not installed")
            return await self._backend.setup_server(
                model_path=model_path,
                model_name=model_id,
                port=self._config.port,
                before_restart=before_restart,
            )

    async def stop_server(self) -> None:
        async with self._server_lifecycle_lock:
            await self._backend.shutdown_server()
