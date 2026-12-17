# -*- coding: utf-8 -*-
"""Facade for local llama.cpp and model download management."""

# The manager owns both internal components.
# pylint: disable=protected-access

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from .io_helpers import run_io

from .model_types import LocalModelConfig
from .llamacpp import LlamaCppBackend, LlamaCppServerSetupResult
from .model_manager import LocalModelInfo as RecommendedLocalModelInfo
from .model_manager import ModelManager, DownloadSource
from .runtime_release import RELEASE

logger = logging.getLogger(__name__)


class _StoredConfig(BaseModel):
    max_context_length: int = Field(default=65536, ge=32768)
    port: int | None = Field(default=None, ge=1, le=65535)
    gpu_acceleration: bool = Field(
        default=True,
        description=(
            "Whether llama.cpp may offload layers to the GPU. Disable to "
            "force CPU inference."
        ),
    )
    auto_update: bool = Field(
        default=False,
        description=(
            "Automatically install the pinned local engine runtime when idle."
        ),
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
            "Failed to load local model config from %s: %s",
            config_path,
            exc,
        )
        return _StoredConfig()


class LocalModelManager:  # pylint: disable=too-many-public-methods
    """Single entry point for local runtime downloads and server control."""

    DEFAULT_LLAMA_CPP_BASE_URL = RELEASE["base_url"]
    DEFAULT_LLAMA_CPP_RELEASE_TAG = RELEASE["release"]
    CONFIG_FILE_NAME = "config.json"

    async def start(self, data_dir: Path) -> None:
        def initialize():
            self._model_manager = ModelManager(
                data_dir=data_dir,
            )
            self._llamacpp_backend = LlamaCppBackend(
                data_dir=data_dir,
            )
            self._config_path = data_dir / self.CONFIG_FILE_NAME
            self._config = self._load_config()

        self._server_lifecycle_lock = asyncio.Lock()
        await run_io(initialize)

    async def close(self) -> None:
        import atexit

        # Download cleanup only owns its worker, monitor and staging files.
        # Runtime installation already stops the server before downloading.
        # These stops can therefore run independently: a failed downloader
        # must not prevent the other worker or the inference server stopping.
        operations = []
        model_manager = getattr(self, "_model_manager", None)
        if model_manager is not None:
            operations.append(
                (
                    "model download",
                    run_io(model_manager._download_controller.close),
                ),
            )
        backend = getattr(self, "_llamacpp_backend", None)
        if backend is not None:
            operations.append(
                (
                    "runtime download",
                    run_io(backend._download_controller.close),
                ),
            )

            async def stop_backend():
                await backend.shutdown_server()
                # Retain the exit fallback if native shutdown did not succeed.
                atexit.unregister(backend._shutdown_server_at_exit)

            operations.append(("inference server", stop_backend()))
        results = await asyncio.gather(
            *(operation for _, operation in operations),
            return_exceptions=True,
        )
        # Finish the other stops, but preserve cancellation as control flow;
        # wrapping it as a cleanup error would change the caller's contract.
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
        """Load persisted local runtime settings from disk."""
        return _read_stored_config(self._config_path)

    @staticmethod
    def _write_config_file(
        config_path,
        payload: dict[str, Any],
    ) -> None:
        """Write local runtime settings to disk in a worker thread."""
        config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(config_path, "w", encoding="utf-8") as file_obj:
            json.dump(
                payload,
                file_obj,
                ensure_ascii=False,
                indent=2,
            )
        try:
            config_path.chmod(0o600)
        except OSError:
            pass

    async def _save_config(self, config: _StoredConfig) -> None:
        """Finish the write before releasing the settings lock."""
        await run_io(
            self._write_config_file,
            self._config_path,
            config.model_dump(),
        )

    def get_config(self) -> LocalModelConfig:
        """Return the current local runtime settings."""
        return LocalModelConfig(**self._config.model_dump())

    async def _update_config(self, **updates: Any) -> None:
        """Persist a copy, publishing it in memory only after a successful write."""
        async with self._server_lifecycle_lock:
            updated = self._config.model_copy(update=updates)
            await self._save_config(updated)
            self._config = updated

    async def set_max_context_length(self, max_context_length: int) -> None:
        """Persist the max context length for future llama.cpp startups."""
        await self._update_config(max_context_length=max_context_length)

    async def set_port(self, port: int | None) -> None:
        """Persist the llama.cpp server port for future startups."""
        await self._update_config(port=port)

    async def set_gpu_acceleration(self, enabled: bool) -> None:
        """Persist whether llama.cpp should offload layers to the GPU."""
        await self._update_config(gpu_acceleration=bool(enabled))

    async def set_auto_update(self, enabled: bool) -> None:
        """Persist whether local engine runtimes should update themselves."""
        await self._update_config(auto_update=bool(enabled))

    def check_installation(self) -> tuple[bool, str]:
        """Return whether llama.cpp is already installed locally."""
        return self._llamacpp_backend.check_llamacpp_installation()

    def check_installability(self) -> tuple[bool, str]:
        """Return whether the current environment can install llama.cpp."""
        return self._llamacpp_backend.check_llamacpp_installability()

    async def _install_runtime_locked(self) -> bool:
        """Download the runtime while the caller holds the lifecycle lock.

        Returns whether a running llama.cpp server was stopped first.
        """
        server_was_running = bool(
            self._llamacpp_backend.get_server_status().get("running"),
        )
        if server_was_running:
            await self._llamacpp_backend.shutdown_server()

        await run_io(
            self._llamacpp_backend.download,
            self.DEFAULT_LLAMA_CPP_BASE_URL,
            self.DEFAULT_LLAMA_CPP_RELEASE_TAG,
        )
        return server_was_running

    async def start_runtime_download(self) -> bool:
        """Start the llama.cpp binary download task.

        Returns whether a running llama.cpp server was stopped first.
        """
        async with self._server_lifecycle_lock:
            return await self._install_runtime_locked()

    async def has_update(self) -> bool:
        """Return whether a llama.cpp update is available for download."""
        return await self._llamacpp_backend.has_update(
            self.DEFAULT_LLAMA_CPP_RELEASE_TAG,
        )

    async def auto_update_llamacpp(self) -> str:
        """Start a llama.cpp update only when it is safe to do so.

        Returns one of ``disabled``, ``not-installed``, ``unsupported``,
        ``deferred``, ``downloading``, ``up-to-date`` or ``started``.
        """
        if not self._config.auto_update:
            return "disabled"
        if not self.check_installation()[0]:
            # A missing runtime is installed explicitly by the user; an
            # automatic download of several hundred megabytes on first run
            # would be surprising.
            return "not-installed"
        if not self.check_installability()[0]:
            return "unsupported"
        if self._llamacpp_backend.get_server_status().get("running"):
            return "deferred"
        if self._llamacpp_backend.is_server_transitioning():
            return "deferred"
        if self._llamacpp_backend.is_download_active():
            return "downloading"
        if not await self.has_update():
            return "up-to-date"
        # The update check awaited the release manifest, so the user may have
        # started a server in the meantime. Installing stops a running server,
        # so the idle state is re-read under the lifecycle lock and the update
        # is deferred rather than interrupting a server that just started.
        async with self._server_lifecycle_lock:
            # The preference is read before the manifest check, so the user may
            # have opted out while that await was in flight.
            if not self._config.auto_update:
                return "disabled"
            if self._llamacpp_backend.get_server_status().get("running"):
                return "deferred"
            if self._llamacpp_backend.is_server_transitioning():
                return "deferred"
            if self._llamacpp_backend.is_download_active():
                return "downloading"
            await self._install_runtime_locked()
        return "started"

    async def run_auto_update_once(self) -> dict[str, str]:
        """Check every installed engine once and install safe updates."""
        return {"llamacpp": await self.auto_update_llamacpp()}

    async def get_accelerator(self) -> dict[str, str | None]:
        """Return the accelerator backing the installed llama.cpp runtime."""
        try:
            return await self._llamacpp_backend.get_accelerator_info()
        except (RuntimeError, ValueError, OSError) as exc:
            logger.debug("Failed to read llama.cpp accelerator: %s", exc)
            return {"accelerator": None, "device_name": None}

    async def get_accelerator_snapshot(self) -> dict[str, str | None]:
        """Return cached accelerator metadata, scheduling a background probe."""
        try:
            return await self._llamacpp_backend.get_accelerator_snapshot()
        except (RuntimeError, ValueError, OSError) as exc:
            logger.debug("Failed to read llama.cpp accelerator: %s", exc)
            return {"accelerator": None, "device_name": None}

    async def get_version(self) -> str | None:
        """Return the installed llama.cpp runtime version, when available."""
        if not self.check_installation()[0]:
            return None
        try:
            return await self._llamacpp_backend.get_version()
        except (RuntimeError, ValueError, OSError) as exc:
            logger.debug("Failed to read llama.cpp version: %s", exc)
            return None

    async def get_version_snapshot(self) -> str | None:
        """Return the cached runtime version, scheduling a background probe."""
        if not self.check_installation()[0]:
            return None
        try:
            return await self._llamacpp_backend.get_version_snapshot()
        except (RuntimeError, ValueError, OSError) as exc:
            logger.debug("Failed to read llama.cpp version: %s", exc)
            return None

    async def server_ready(
        self,
        timeout: float = 120.0,
    ) -> bool:
        """Return whether the llama.cpp server is ready."""
        return await self._llamacpp_backend.server_ready(timeout=timeout)

    def get_runtime_download_progress(self) -> dict[str, Any]:
        """Return the current llama.cpp download progress."""
        return self._llamacpp_backend.get_download_progress()

    def get_server_status(self) -> dict[str, Any]:
        """Return the current llama.cpp server status."""
        return self._llamacpp_backend.get_server_status()

    def is_server_transitioning(self) -> bool:
        """Return whether the llama.cpp server is starting or stopping."""
        return self._llamacpp_backend.is_server_transitioning()

    def cancel_runtime_download(self) -> None:
        """Cancel the current llama.cpp download task."""
        self._llamacpp_backend.cancel_download()

    def get_recommended_models(
        self,
    ) -> list[RecommendedLocalModelInfo]:
        """Return recommended local models for the current machine."""
        return self._model_manager.get_recommended_models()

    def is_model_downloaded(self, model_name: str) -> bool:
        """Return whether the requested model is already downloaded."""
        return self._model_manager.is_downloaded(model_name)

    def list_downloaded_models(self) -> list[RecommendedLocalModelInfo]:
        """Return all downloaded local model repositories."""
        return self._model_manager.list_downloaded_models()

    def start_model_download(
        self,
        model_id: str,
        source: DownloadSource | None = None,
    ) -> None:
        """Start downloading the requested model."""
        self._model_manager.download_model(model_id, source=source)

    def get_model_download_progress(self) -> dict[str, Any]:
        """Return the current model download progress."""
        return self._model_manager.get_download_progress()

    def cancel_model_download(self) -> None:
        """Cancel the current model download task."""
        self._model_manager.cancel_download()

    def remove_downloaded_model(self, model_id: str) -> None:
        """Delete a downloaded local model by repo id or directory name."""
        status = self.get_server_status()
        self._model_manager.remove_downloaded_model(
            model_id,
            running_model_id=status["model_name"]
            if status["running"]
            else None,
        )

    async def ensure_server(
        self,
        model_id: str,
        before_restart: Callable[[int], None] | None = None,
    ) -> LlamaCppServerSetupResult:
        """Start the llama.cpp server for the specified model."""
        async with self._server_lifecycle_lock:
            return await self._llamacpp_backend.setup_server(
                model_path=self._model_manager.get_model_dir(model_id),
                model_name=model_id,
                max_context_length=self._config.max_context_length,
                port=self._config.port,
                before_restart=before_restart,
                gpu_acceleration=self._config.gpu_acceleration,
            )

    async def stop_server(self) -> None:
        """Stop the current llama.cpp server if it is running."""
        async with self._server_lifecycle_lock:
            await self._llamacpp_backend.shutdown_server()
