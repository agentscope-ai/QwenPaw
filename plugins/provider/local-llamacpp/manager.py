# -*- coding: utf-8 -*-
"""Facade for local llama.cpp and model download management."""

# The manager owns both internal components.
# pylint: disable=protected-access

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable, Literal
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from .io_helpers import run_io

from .model_types import LocalModelConfig
from .llamacpp import LlamaCppBackend
from .mlx import MlxBackend
from .model_manager import LocalModelInfo as RecommendedLocalModelInfo
from .model_manager import ModelManager, DownloadSource
from .runtime_release import RELEASE

logger = logging.getLogger(__name__)

LocalEngineId = Literal["llamacpp", "mlx"]
LOCAL_ENGINE_IDS: tuple[str, ...] = ("llamacpp", "mlx")
DEFAULT_LOCAL_ENGINE: LocalEngineId = "llamacpp"


def normalize_engine(engine: str | None) -> str:
    """Validate an engine id, defaulting to llama.cpp for legacy clients."""
    value = (engine or DEFAULT_LOCAL_ENGINE).strip().lower()
    if value not in LOCAL_ENGINE_IDS:
        raise ValueError(f"Unsupported local engine: {engine}")
    return value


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
        description="Automatically install local engine runtime updates when idle.",
    )
    engine: LocalEngineId = Field(
        default=DEFAULT_LOCAL_ENGINE,
        description="Last local engine used for model serving.",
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

    def __init__(
        self,
        *,
        model_manager: Any | None = None,
        llamacpp_backend: Any | None = None,
        mlx_backend: Any | None = None,
    ) -> None:
        self._model_manager = model_manager
        self._llamacpp_backend = llamacpp_backend
        self._mlx_backend = mlx_backend
        self._server_lifecycle_lock = asyncio.Lock()
        self._config = _StoredConfig()
        self._config_path: Path | None = None

    @property
    def _backends(self) -> dict[str, Any]:
        """Return the backends that exist for this manager instance."""
        available = {
            "llamacpp": getattr(self, "_llamacpp_backend", None),
            "mlx": getattr(self, "_mlx_backend", None),
        }
        return {
            key: value for key, value in available.items() if value is not None
        }

    async def start(self, data_dir: Path) -> None:
        def initialize():
            self._model_manager = ModelManager(
                data_dir=data_dir,
            )
            self._llamacpp_backend = LlamaCppBackend(
                data_dir=data_dir,
            )
            self._mlx_backend = MlxBackend(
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
        mlx_backend = getattr(self, "_mlx_backend", None)
        if mlx_backend is not None:

            async def stop_mlx_backend():
                close = getattr(mlx_backend, "close", None)
                if callable(close):
                    await close()
                else:
                    await mlx_backend.shutdown_server()

            operations.append(("MLX backend", stop_mlx_backend()))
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

    # -----------------------------
    # Engine selection
    # -----------------------------
    @staticmethod
    def list_engines() -> list[str]:
        """Return the supported local engine ids."""
        return list(LOCAL_ENGINE_IDS)

    def get_engine(self) -> str:
        """Return the engine selected for the next server start."""
        return normalize_engine(self._config.engine)

    def get_backend(self, engine: str | None = None) -> Any:
        """Return the backend that implements *engine*."""
        return self._backends[normalize_engine(engine)]

    async def set_engine(self, engine: str) -> None:
        """Persist the engine selected for model serving."""
        await self._update_config(engine=normalize_engine(engine))

    def check_engine_installation(self, engine: str | None = None):
        """Return whether the selected engine runtime is installed."""
        backend = self.get_backend(engine)
        check = getattr(backend, "check_installation", None)
        if check is None:
            check = backend.check_llamacpp_installation
        return check()

    def check_engine_installability(self, engine: str | None = None):
        """Return whether this machine can install the selected engine."""
        backend = self.get_backend(engine)
        check = getattr(backend, "check_installability", None)
        if check is None:
            check = backend.check_llamacpp_installability
        return check()

    def get_engine_download_progress(
        self,
        engine: str | None = None,
    ) -> dict[str, Any]:
        """Return the selected engine's runtime install progress."""
        return self.get_backend(engine).get_download_progress()

    def get_engine_server_status(
        self,
        engine: str | None = None,
    ) -> dict[str, Any]:
        """Return the selected engine's server status."""
        return self.get_backend(engine).get_server_status()

    def is_engine_transitioning(self, engine: str | None = None) -> bool:
        """Return whether the selected engine is starting or stopping."""
        return bool(self.get_backend(engine).is_server_transitioning())

    def cancel_engine_download(self, engine: str | None = None) -> None:
        """Cancel the selected engine's runtime install."""
        self.get_backend(engine).cancel_download()

    async def has_engine_update(self, engine: str | None = None) -> bool:
        """Return whether a newer runtime is available for the engine."""
        engine_id = normalize_engine(engine)
        backend = self.get_backend(engine_id)
        if engine_id == "mlx":
            return await backend.has_update()
        return await backend.has_update(self.DEFAULT_LLAMA_CPP_RELEASE_TAG)

    async def get_engine_version(
        self,
        engine: str | None = None,
    ) -> str | None:
        """Return the installed runtime version, when available."""
        backend = self.get_backend(engine)
        installed, _ = self.check_engine_installation(engine)
        if not installed:
            return None
        try:
            return await backend.get_version()
        except (RuntimeError, ValueError, OSError) as exc:
            logger.debug("Failed to read local engine version: %s", exc)
            return None

    async def get_engine_accelerator(
        self,
        engine: str | None = None,
    ) -> dict[str, str | None]:
        """Return the accelerator backing the selected engine."""
        try:
            return await self.get_backend(engine).get_accelerator_info()
        except (RuntimeError, ValueError, OSError) as exc:
            logger.debug("Failed to read local engine accelerator: %s", exc)
            return {"accelerator": None, "device_name": None}

    async def get_engine_accelerator_snapshot(
        self,
        engine: str | None = None,
    ) -> dict[str, str | None]:
        """Return cached accelerator metadata without waiting for a probe."""
        engine_id = normalize_engine(engine)
        backend = self.get_backend(engine_id)
        try:
            snapshot = getattr(backend, "get_accelerator_snapshot", None)
            if callable(snapshot):
                return await snapshot()
            return await backend.get_accelerator_info()
        except (RuntimeError, ValueError, OSError) as exc:
            logger.debug("Failed to read local engine accelerator: %s", exc)
            return {"accelerator": None, "device_name": None}

    async def get_engine_version_snapshot(
        self,
        engine: str | None = None,
    ) -> str | None:
        """Return cached runtime version without waiting for a probe."""
        engine_id = normalize_engine(engine)
        backend = self.get_backend(engine_id)
        installed, _ = self.check_engine_installation(engine_id)
        if not installed:
            return None
        try:
            snapshot = getattr(backend, "get_version_snapshot", None)
            if callable(snapshot):
                return await snapshot()
            return await backend.get_version()
        except (RuntimeError, ValueError, OSError) as exc:
            logger.debug("Failed to read local engine version: %s", exc)
            return None

    async def get_engine_status(
        self,
        engine: str | None = None,
    ) -> dict[str, Any]:
        """Return install, runtime, and accelerator state for one engine."""
        engine_id = normalize_engine(engine)
        installable, install_message = self.check_engine_installability(
            engine_id,
        )
        installed, install_state_message = self.check_engine_installation(
            engine_id,
        )
        state = self.get_engine_server_status(engine_id)
        accelerator = await self.get_engine_accelerator_snapshot(engine_id)
        return {
            "id": engine_id,
            "name": "MLX" if engine_id == "mlx" else "llama.cpp",
            "installable": installable,
            "installed": installed,
            "running": bool(state["running"]),
            "available": bool(state["running"]),
            "port": state["port"],
            "model_name": state["model_name"],
            "message": (
                install_message
                if not installable
                else install_state_message or None
            ),
            "accelerator": accelerator["accelerator"],
            "device_name": accelerator["device_name"],
            "version": await self.get_engine_version_snapshot(engine_id),
        }

    async def start_engine_download(
        self,
        engine: str | None = None,
        *,
        version: str | None = None,
    ) -> bool:
        """Install the engine runtime; return whether a server was stopped."""
        engine_id = normalize_engine(engine)
        backend = self.get_backend(engine_id)
        async with self._server_lifecycle_lock:
            server_was_running = bool(
                backend.get_server_status().get("running"),
            )
            if server_was_running:
                await backend.shutdown_server()
            if engine_id == "llamacpp":
                await run_io(
                    backend.download,
                    self.DEFAULT_LLAMA_CPP_BASE_URL,
                    self.DEFAULT_LLAMA_CPP_RELEASE_TAG,
                )
            else:
                target_version = version
                if target_version is None:
                    target_version = await backend.get_latest_version()
                backend.start_download(version=target_version)
            return server_was_running

    def is_model_serving(
        self,
        model_id: str,
        engine: str | None = None,
    ) -> bool:
        """Return whether the selected engine is serving *model_id*."""
        served = self.get_engine_server_status(engine).get("model_name")
        if not served:
            return False
        if served == model_id:
            return True
        try:
            return (
                Path(served).resolve()
                == self.get_model_dir(model_id, engine=engine).resolve()
            )
        except (OSError, ValueError):
            return False

    async def setup_server(  # pylint: disable=too-many-return-statements
        self,
        model_id: str,
        engine: str | None = None,
        before_restart: Callable[[int], None] | None = None,
    ) -> Any:
        """Start the selected engine for *model_id*.

        The target model is validated before the other engine is stopped, so
        a bad model id cannot take down a working server.
        """
        engine_id = normalize_engine(engine)
        engine_backend = self.get_backend(engine_id)
        model_path = self.get_model_dir(model_id, engine=engine_id)
        try:
            downloaded = self._model_manager.is_downloaded(
                model_id,
                engine=engine_id,
            )
        except TypeError:
            downloaded = self._model_manager.is_downloaded(model_id)
        if not downloaded:
            raise FileNotFoundError(f"Model not found: {model_id}")
        installed, message = self.check_engine_installation(engine_id)
        if not installed:
            raise RuntimeError(
                message or f"{engine_id} runtime is not installed",
            )

        stopped_engine = None
        async with self._server_lifecycle_lock:
            for other_id, other in self._backends.items():
                if other_id == engine_id:
                    continue
                other_status = other.get_server_status()
                if other_status.get("running"):
                    if (
                        before_restart is not None
                        and other_status.get(
                            "pid",
                        )
                        is not None
                    ):
                        before_restart(other_status["pid"])
                    await other.shutdown_server()
                    stopped_engine = other_id
            if engine_id == "llamacpp":
                result = await self._llamacpp_backend.setup_server(
                    model_path=model_path,
                    model_name=model_id,
                    max_context_length=self._config.max_context_length,
                    port=self._config.port,
                    before_restart=before_restart,
                    gpu_acceleration=self._config.gpu_acceleration,
                )
            else:
                result = await engine_backend.setup_server(
                    model_path=model_path,
                    model_name=model_id,
                    max_context_length=self._config.max_context_length,
                    port=self._config.port,
                    before_restart=before_restart,
                )
            try:
                result.engine = engine_id
                result.stopped_engine = stopped_engine
            except (AttributeError, ValueError, TypeError):
                pass
            updated = self._config.model_copy(update={"engine": engine_id})
            await self._save_config(updated)
            self._config = updated
            return result

    async def ensure_server(
        self,
        model_id: str,
        before_restart: Callable[[int], None] | None = None,
    ) -> Any:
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

    async def ensure_engine_server(self, *args, **kwargs) -> Any:
        """Backwards-compatible alias for :meth:`setup_server`."""
        return await self.setup_server(*args, **kwargs)

    async def check_server_ready(
        self,
        engine: str | None = None,
        timeout: float = 120.0,
    ) -> bool:
        """Return whether the selected engine's server is responding."""
        return await self.get_backend(engine).server_ready(timeout=timeout)

    async def auto_update_engine(  # pylint: disable=too-many-return-statements,too-many-branches
        self,
        engine: str | None = None,
    ) -> str:
        """Install a newer runtime for one engine while nothing is running."""
        engine_id = normalize_engine(engine)
        backend = self.get_backend(engine_id)
        if not self._config.auto_update:
            return "disabled"
        if not self.check_engine_installation(engine_id)[0]:
            return "not-installed"
        if not self.check_engine_installability(engine_id)[0]:
            return "unsupported"
        if backend.get_server_status().get("running"):
            return "deferred"
        if backend.is_server_transitioning():
            return "deferred"
        if backend.is_download_active():
            return "downloading"
        if not await self.has_engine_update(engine_id):
            return "up-to-date"
        async with self._server_lifecycle_lock:
            if not self._config.auto_update:
                return "disabled"
            if backend.get_server_status().get("running"):
                return "deferred"
            if backend.is_server_transitioning():
                return "deferred"
            if backend.is_download_active():
                return "downloading"
            if engine_id == "llamacpp":
                await run_io(
                    backend.download,
                    self.DEFAULT_LLAMA_CPP_BASE_URL,
                    self.DEFAULT_LLAMA_CPP_RELEASE_TAG,
                )
            else:
                backend.start_download(
                    version=await backend.get_latest_version(),
                )
        return "started"

    async def stop_engine_server(self, engine: str | None = None) -> None:
        """Stop the selected engine's server if it is running."""
        async with self._server_lifecycle_lock:
            await self.get_backend(engine).shutdown_server()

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

    async def auto_update_llamacpp(  # pylint: disable=too-many-return-statements
        self,
    ) -> str:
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
        results: dict[str, str] = {}
        for engine_id in LOCAL_ENGINE_IDS:
            if engine_id not in self._backends:
                continue
            try:
                results[engine_id] = await self.auto_update_engine(engine_id)
            except Exception as exc:  # pylint: disable=broad-except
                logger.warning(
                    "Local runtime auto-update failed for %s: %s",
                    engine_id,
                    exc,
                )
                results[engine_id] = "error"
        return results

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
        engine: str | None = None,
    ) -> list[RecommendedLocalModelInfo]:
        """Return recommended local models for the current machine."""
        if engine is None:
            return self._model_manager.get_recommended_models()
        return self._model_manager.get_recommended_models(
            normalize_engine(engine),
        )

    def is_model_downloaded(
        self,
        model_name: str,
        engine: str | None = None,
    ) -> bool:
        """Return whether the requested model is already downloaded."""
        if engine is None:
            return self._model_manager.is_downloaded(model_name)
        return self._model_manager.is_downloaded(
            model_name,
            engine=normalize_engine(engine),
        )

    def get_model_dir(
        self,
        model_id: str,
        engine: str | None = None,
    ) -> Path:
        """Return the on-disk directory for a model of the given engine."""
        del engine
        return self._model_manager.get_model_dir(model_id)

    def list_downloaded_models(
        self,
        engine: str | None = None,
    ) -> list[RecommendedLocalModelInfo]:
        """Return all downloaded local model repositories."""
        if engine is None:
            return self._model_manager.list_downloaded_models()
        return self._model_manager.list_downloaded_models(
            normalize_engine(engine),
        )

    def start_model_download(
        self,
        model_id: str,
        source: DownloadSource | None = None,
        engine: str | None = None,
    ) -> None:
        """Start downloading the requested model."""
        if engine is None:
            self._model_manager.download_model(model_id, source=source)
            return
        self._model_manager.download_model(
            model_id,
            source=source,
            engine=normalize_engine(engine),
        )

    def get_model_download_progress(
        self,
        engine: str | None = None,
    ) -> dict[str, Any]:
        """Return the current model download progress."""
        del engine
        return self._model_manager.get_download_progress()

    def cancel_model_download(self, engine: str | None = None) -> None:
        """Cancel the current model download task."""
        del engine
        self._model_manager.cancel_download()

    def remove_downloaded_model(
        self,
        model_id: str,
        engine: str | None = None,
    ) -> None:
        """Delete a downloaded local model by repo id or directory name."""
        status = self.get_engine_server_status(engine)
        running_model_id = status["model_name"] if status["running"] else None
        if engine is None:
            self._model_manager.remove_downloaded_model(
                model_id,
                running_model_id=running_model_id,
            )
            return
        self._model_manager.remove_downloaded_model(
            model_id,
            running_model_id=running_model_id,
            engine=normalize_engine(engine),
        )

    async def stop_server(self) -> None:
        """Stop the current llama.cpp server if it is running."""
        async with self._server_lifecycle_lock:
            await self._llamacpp_backend.shutdown_server()
