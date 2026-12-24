# -*- coding: utf-8 -*-
from __future__ import annotations

import atexit
import asyncio
import logging
import os
import shutil
import socket
import subprocess
import threading
import uuid
from collections import deque
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import (
    Any,
    Awaitable,
    Callable,
    Generic,
    Iterator,
    Optional,
    TypeVar,
)

import httpx

from .io_helpers import (
    SERVER_GRACE_SECONDS,
    create_server_job,
    finish,
    run_io,
    stop_server,
    process_options,
)

from . import hardware as system_info

from .model_types import (
    PICCOLO_REPO_IDS,
    LocalModelInfo as ModelInfo,
    LocalServerInfo as LlamaCppServerSetupResult,
)
from .download_manager import (
    DownloadProgressTracker,
    ProcessDownloadTask,
    DownloadTaskResult,
    DownloadTaskStatus,
    ProcessDownloadController,
    ProcessDownloadTaskSpec,
)
from .workers import BinaryDownloads
from .runtime_release import (
    RELEASE,
    matches_release,
    read_runtime_metadata,
    server_executable,
)

logger = logging.getLogger(__name__)

_ProbeValue = TypeVar("_ProbeValue")


class _RuntimeProbe(Generic[_ProbeValue]):
    """Share one async probe per runtime generation and clear it when done."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._slot: tuple[int, asyncio.Task[_ProbeValue]] | None = None

    @property
    def task(self) -> asyncio.Task[_ProbeValue] | None:
        """Return the current probe task, when one is in flight."""
        slot = self._slot
        return slot[1] if slot is not None else None

    def ensure(
        self,
        generation: int,
        probe: Callable[[int], Awaitable[_ProbeValue]],
    ) -> asyncio.Task[_ProbeValue]:
        """Return the shared task for *generation*, starting one if needed."""
        current = self._slot
        if (
            current is not None
            and current[0] == generation
            and not current[1].done()
        ):
            return current[1]
        task = asyncio.create_task(probe(generation), name=self._name)
        self._slot = (generation, task)

        def clear_probe(done: asyncio.Task[_ProbeValue]) -> None:
            if self._slot == (generation, done):
                self._slot = None
            if not done.cancelled():
                done.exception()

        task.add_done_callback(clear_probe)
        return task


class LlamaCppBackend(BinaryDownloads):
    """
    QwenPaw local model backend for managing llama.cpp server installation
    and setup.
    """

    _MIN_MACOS_VERSION = (13, 3)
    _SERVER_LOG_TAIL_LINES = 20
    _SERVER_LOG_TAIL_BYTES = 8192
    _SERVER_LOG_DRAIN_WAIT_SECONDS = 1.0

    def __init__(self, *, data_dir: Path):
        self.os_name = self._resolve_os_name()
        self.arch = self._resolve_arch()
        self.cuda_version = self._resolve_cuda_version()
        self.backend = self._resolve_backend()
        self.target_dir = data_dir / "bin"
        self.log_dir = data_dir / "logs"
        self._server_process: subprocess.Popen | None = None
        self._server_job = create_server_job()
        self._server_log_task: asyncio.Task[None] | None = None
        self._server_port: int | None = None
        self._server_model_name: str | None = None
        self._server_log_lines: deque[str] = deque(
            maxlen=self._SERVER_LOG_TAIL_LINES,
        )
        self._server_transitioning = False
        self._accelerator_info: dict[str, str | None] | None = None
        self._version: str | None = None
        # Probes run in worker threads and can finish from a different task
        # than the one that started them. The lock guards cache generations;
        # task references stay on the event loop.
        self._probe_lock = threading.Lock()
        self._probe_generation = 0
        self._accelerator_probe: _RuntimeProbe[
            dict[str, str | None] | None
        ] = _RuntimeProbe("llamacpp_accelerator_probe")
        self._version_probe: _RuntimeProbe[str] = _RuntimeProbe(
            "llamacpp_version_probe",
        )
        self._progress = DownloadProgressTracker()
        self._download_controller = ProcessDownloadController(
            progress=self._progress,
        )
        atexit.register(self._shutdown_server_at_exit)

    # -----------------------------
    # Public APIs
    # -----------------------------
    @property
    def executable(self) -> Path:
        """The expected path of the llama.cpp server executable after download
        and extraction."""
        return server_executable(
            self.target_dir,
            windows=self.os_name == "windows",
        )

    def check_llamacpp_installation(self) -> tuple[bool, str]:
        """Check if the llama.cpp server executable exists."""
        if self.executable.exists():
            return True, ""
        else:
            return False, "llama.cpp is not installed"

    def check_llamacpp_installability(self) -> tuple[bool, str]:
        """Check whether the current environment can install llama.cpp."""
        if self.os_name == "macos":
            supported, message = self._ensure_supported_macos_version()
            if not supported:
                return False, message

        try:
            self._build_filename("b0")
        except RuntimeError as exc:
            return False, str(exc)

        return True, ""

    def get_download_progress(self) -> dict[str, Any]:
        """Return the current llama.cpp download progress."""
        return self._progress.snapshot()

    def get_server_status(self) -> dict[str, Any]:
        """Return the current llama.cpp server status snapshot."""
        process = self._server_process
        running = bool(process is not None and process.poll() is None)
        return {
            "running": running,
            "port": self._server_port,
            "model_name": self._server_model_name,
            "pid": process.pid if running and process is not None else None,
        }

    def is_server_transitioning(self) -> bool:
        """Return whether the llama.cpp server is starting or stopping."""
        return self._server_transitioning

    def is_download_active(self) -> bool:
        """Return whether a llama.cpp runtime download is still running."""
        return self._is_download_active()

    def cancel_download(self) -> None:
        """Request cancellation of the current llama.cpp download."""
        self._download_controller.cancel()

    async def has_update(self, latest_version: str) -> bool:
        """Check if there is a newer version of llama.cpp available."""
        installed, _ = await run_io(self.check_llamacpp_installation)
        if not installed:
            return False
        if latest_version == RELEASE["release"]:
            metadata = await run_io(read_runtime_metadata, self.target_dir)
            return not (
                matches_release(metadata)
                and metadata.get("target") == self._runtime_target()
            )
        try:
            return int(latest_version[1:]) > int(
                (await self.get_version()),
            )
        except Exception as exc:
            logger.warning(f"Failed to check for llama.cpp updates: {exc}")
            return True

    def download(
        self,
        base_url: str,
        tag: str,
        chunk_size: int = 1024 * 1024,
        timeout: int = 30,
    ) -> None:
        self.start_download(
            base_url=base_url,
            tag=tag,
            chunk_size=chunk_size,
            timeout=timeout,
        )

    def start_download(
        self,
        base_url: str,
        tag: str,
        chunk_size: int = 1024 * 1024,
        timeout: int = 30,
    ) -> None:
        """Start downloading and extracting the llama.cpp release package.

        Args:
          - chunk_size:
              Size of each read chunk
          - timeout:
              Network timeout in seconds

        Raises:
          - RuntimeError: another llama.cpp download is already in progress
          - ValueError: target_dir is an existing file path instead of a
            directory
        """
        installable, message = self.check_llamacpp_installability()
        if not installable:
            raise RuntimeError(message)
        dest_dir = self._resolve_dest_dir(self.target_dir)
        if self._is_download_active():
            raise RuntimeError(
                "A llama.cpp download is already in progress.",
            )
        # The installed runtime is about to be replaced, so cached probe
        # results no longer describe what is on disk and in-flight probes
        # must not publish their result into the new generation.
        self._invalidate_runtime_probes()

        staging_dir = dest_dir.parent / f".llamacpp-{uuid.uuid4().hex}"
        filename = self._build_filename(tag)
        download_url = f"{base_url}/{tag}/{filename}"
        spec = ProcessDownloadTaskSpec(
            process_name=f"qwenpaw-llamacpp-download-{staging_dir.name}",
            task=ProcessDownloadTask(
                target=type(self)._download_worker,
                payload={
                    "url": download_url,
                    "staging_dir": str(staging_dir),
                    "file_name": filename,
                    "chunk_size": chunk_size,
                    "timeout": timeout,
                    "headers": self._download_headers,
                    "release": tag if tag == RELEASE["release"] else None,
                    "target": self._runtime_target(),
                },
                finalize_result=lambda result: self._finalize_download_result(
                    result,
                    staging_dir=staging_dir,
                    final_dir=dest_dir,
                ),
                cleanup=lambda: self._cleanup_download_path(staging_dir),
            ),
            source=download_url,
            poll_interval=0.2,
        )
        self._download_controller.start(spec)

    async def setup_server(
        self,
        model_path: Path,
        model_name: str,
        max_context_length: int | None = None,
        port: int | None = None,
        before_restart: Callable[[int], None] | None = None,
        gpu_acceleration: bool | None = None,
    ) -> LlamaCppServerSetupResult:
        """Setup llama.cpp server and return the runtime port and model info.

        Args:
            model_path: Path to a local HF repo directory or GGUF file
            model_name: Name of the model to be used in the server
            max_context_length: Optional context window passed to llama.cpp
            port: Optional fixed server port. None means auto select.
            before_restart: Check whether the running process can be replaced.
            gpu_acceleration: Whether llama.cpp may offload layers to the GPU.
        """
        resolved_model_path, resolved_mmproj_path = await run_io(
            self._prepare_model_files,
            model_path,
        )
        model_info = self._build_model_info(
            model_name=model_name,
            resolved_mmproj_path=resolved_mmproj_path,
        )

        if (
            model_name == self._server_model_name
            and self._server_process is not None
        ):
            if self._server_process.poll() is None and (
                port is None or port == self._server_port
            ):
                logger.info(
                    "Requested model %s is already served on port %s",
                    model_name,
                    self._server_port,
                )
                return LlamaCppServerSetupResult(
                    port=self._server_port,
                    model_info=model_info,
                )
            else:
                logger.warning(
                    "Previous llama.cpp server process for model %s exited "
                    "unexpectedly with code %s. Restarting server.",
                    self._server_model_name,
                    self._server_process.poll(),
                )
        process = self._server_process
        prevalidated_port = None
        if process is not None and process.poll() is None:
            # Validate a requested replacement port before stopping the current
            # server so an unavailable port does not leave no server running.
            if port is not None and port != self._server_port:
                prevalidated_port = self._resolve_server_port(port)
            if before_restart is not None:
                before_restart(process.pid)
            await self.shutdown_server()

        self._server_transitioning = True
        try:
            port = (
                prevalidated_port
                if prevalidated_port is not None
                else self._resolve_server_port(port)
            )
            process = await self._create_server_process(
                resolved_model_path=resolved_model_path,
                resolved_mmproj_path=resolved_mmproj_path,
                model_name=model_name,
                port=port,
                max_context_length=max_context_length,
                gpu_acceleration=gpu_acceleration,
            )

            self._server_process = process
            self._server_port = port
            self._server_model_name = model_name
            await self._cancel_server_log_task()
            self._server_log_lines.clear()
            self._server_log_task = asyncio.create_task(
                self._drain_server_logs(process),
                name="llamacpp_server_logs",
            )

            logger.info("Waiting for llama.cpp server to become ready...")
            await self.server_ready()
            if model_name in PICCOLO_REPO_IDS:
                await self._verify_decision_runtime(port)
            logger.info("llama.cpp server is ready")
        except BaseException:
            await self.shutdown_server()
            raise
        finally:
            self._server_transitioning = False

        logger.info(
            "llama.cpp server started on port %s for model %s",
            port,
            model_name,
        )
        return LlamaCppServerSetupResult(
            port=port,
            model_info=model_info,
        )

    async def list_devices(self) -> list[str]:
        """List available devices for llama.cpp using
        `llama-server --list-devices`."""
        installed, message = self.check_llamacpp_installation()
        if not installed:
            raise RuntimeError(message or "llama.cpp server is not installed")

        result = await run_io(
            subprocess.run,
            [str(self.executable), "--list-devices"],
            timeout=30,
            capture_output=True,
            text=True,
            check=True,
            **(
                {"creationflags": subprocess.CREATE_NO_WINDOW}
                if os.name == "nt"
                else {}
            ),
        )
        devices = []
        for raw_line in (result.stdout + result.stderr).splitlines():
            line = raw_line.strip()
            if (
                not line
                or line.startswith("ggml")
                or line.startswith("Available devices")
                or ":" not in line
            ):
                continue
            devices.append(line)
        return devices

    def _invalidate_runtime_probes(self) -> None:
        """Detach existing probe results from a replaced runtime."""
        with self._probe_lock:
            self._probe_generation += 1
            self._accelerator_info = None
            self._version = None

    async def _probe_accelerator(
        self,
        generation: int,
    ) -> dict[str, str | None] | None:
        """Probe one runtime generation, publishing only if still current."""
        try:
            devices = await self.list_devices()
        except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
            logger.debug("Failed to list llama.cpp devices: %s", exc)
            return None

        info: dict[str, str | None] = {
            "accelerator": "cpu",
            "device_name": None,
        }
        for line in devices:
            name, _, detail = line.partition(":")
            device_name = detail.split("(", maxsplit=1)[0].strip()
            name = name.strip().upper()
            if name.startswith("MTL"):
                info = {
                    "accelerator": "metal",
                    "device_name": device_name or None,
                }
                break
            if name.startswith("CUDA"):
                # The managed runtime ships Metal and CUDA builds. Unknown
                # backends (for example a custom Vulkan build) are reported
                # as CPU rather than claiming an accelerator the API cannot
                # represent.
                info = {
                    "accelerator": "cuda",
                    "device_name": device_name or None,
                }
                break
        with self._probe_lock:
            if generation == self._probe_generation:
                self._accelerator_info = info
        return info

    async def get_accelerator_snapshot(self) -> dict[str, str | None]:
        """Return cached accelerator metadata without waiting for a probe."""
        with self._probe_lock:
            info = self._accelerator_info
            generation = self._probe_generation
        if info is not None:
            return dict(info)
        if not self.check_llamacpp_installation()[0]:
            info = {"accelerator": "cpu", "device_name": None}
            with self._probe_lock:
                if (
                    generation == self._probe_generation
                    and self._accelerator_info is None
                ):
                    self._accelerator_info = info
            return dict(info)
        self._accelerator_probe.ensure(generation, self._probe_accelerator)
        with self._probe_lock:
            info = self._accelerator_info
        if info is not None:
            return dict(info)
        return {"accelerator": None, "device_name": None}

    async def get_accelerator_info(self) -> dict[str, str | None]:
        """Return the active GPU backend and device name, when available."""
        with self._probe_lock:
            info = self._accelerator_info
            generation = self._probe_generation
        if info is not None:
            return dict(info)
        if not self.check_llamacpp_installation()[0]:
            info = {"accelerator": "cpu", "device_name": None}
            with self._probe_lock:
                if (
                    generation == self._probe_generation
                    and self._accelerator_info is None
                ):
                    self._accelerator_info = info
            return dict(info)
        task = self._accelerator_probe.ensure(
            generation,
            self._probe_accelerator,
        )
        info = await asyncio.shield(task)
        if info is None:
            with self._probe_lock:
                info = self._accelerator_info
        return (
            dict(info)
            if info is not None
            else {"accelerator": None, "device_name": None}
        )

    async def _probe_version(self, generation: int) -> str:
        """Read the runtime version and publish it for its generation."""
        try:
            result = await run_io(
                subprocess.run,
                [str(self.executable), "--version"],
                timeout=30,
                capture_output=True,
                text=True,
                check=True,
                **(
                    {"creationflags": subprocess.CREATE_NO_WINDOW}
                    if os.name == "nt"
                    else {}
                ),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(str(exc)) from exc
        lines = result.stderr.splitlines()
        prefix = "version:"
        for line in lines:
            if line.startswith(prefix):
                # Output looks like "version: 8514 (406f4e3f6)"; take the
                # first whitespace-delimited token instead of a fixed-width
                # slice, which breaks once the build number is not 4 digits.
                tokens = line.removeprefix(prefix).split()
                if tokens:
                    version = tokens[0]
                    with self._probe_lock:
                        if generation == self._probe_generation:
                            self._version = version
                    return version
        raise RuntimeError(
            "Unexpected version output from llama.cpp server: "
            f"{(result.stdout + result.stderr)}",
        )

    async def get_version_snapshot(self) -> str | None:
        """Return the cached runtime version without waiting for a probe."""
        with self._probe_lock:
            version = self._version
            generation = self._probe_generation
        if version is not None:
            return version
        installed, _ = self.check_llamacpp_installation()
        if not installed:
            return None
        self._version_probe.ensure(generation, self._probe_version)
        with self._probe_lock:
            return self._version

    async def get_version(self) -> str:
        """get llama.cpp server version using `llama-server --version`."""
        with self._probe_lock:
            version = self._version
            generation = self._probe_generation
        if version is not None:
            return version
        installed, message = self.check_llamacpp_installation()
        if not installed:
            raise RuntimeError(message or "llama.cpp server is not installed")
        task = self._version_probe.ensure(generation, self._probe_version)
        return await asyncio.shield(task)

    def _is_download_active(self) -> bool:
        """Return whether the background download thread is active."""
        return self._download_controller.is_active()

    async def _create_server_process(
        self,
        resolved_model_path: Path,
        resolved_mmproj_path: Path | None,
        model_name: str,
        port: int,
        max_context_length: int | None,
        gpu_acceleration: bool | None = None,
    ) -> subprocess.Popen:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        command = [
            str(self.executable),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--model",
            str(resolved_model_path),
            "--alias",
            model_name,
            "--log-file",
            str(self.server_log_path),
            "--gpu-layers",
            "auto" if gpu_acceleration is not False else "0",
        ]
        logger.info(
            "Start llama.cpp server with command:\n  > %s",
            " ".join(command),
        )
        if model_name in PICCOLO_REPO_IDS:
            # Noncausal full-attention layers require one complete prompt.
            # Keep the initial full-attention allocation within the tested
            # 8K budget, even when the shared chat window defaults to 64K.
            # Oversized requests fail rather than be split or truncated.
            context = min(max_context_length or 8192, 8192)
            command.extend(
                [
                    "--ctx-size",
                    str(context),
                    "--batch-size",
                    str(context),
                    "--ubatch-size",
                    str(context),
                    "--parallel",
                    "1",
                    "--no-cache-prompt",
                    "--cache-ram",
                    "0",
                    "--no-context-shift",
                ],
            )
        elif max_context_length is not None:
            command.extend(["--ctx-size", str(max_context_length)])
        if resolved_mmproj_path is not None:
            command.extend(
                [
                    "--mmproj",
                    str(resolved_mmproj_path),
                ],
            )
            if gpu_acceleration is False:
                # llama.cpp offloads the multimodal projector by default even
                # when the language model has no GPU layers.
                command.append("--no-mmproj-offload")

        logger.info(
            "Setting up llama.cpp server for model %s at path %s%s",
            model_name,
            resolved_model_path,
            (
                f" with mmproj {resolved_mmproj_path}"
                if resolved_mmproj_path is not None
                else ""
            ),
        )

        async def launch():
            process = await asyncio.to_thread(
                subprocess.Popen,
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                **process_options(),
            )
            # Bind the server to this process before anything can wait on it:
            # if we die abruptly the kernel takes it down too, instead of
            # leaving an orphan holding its port and its memory (#8830).
            self._server_job.assign(process)
            self._server_log_lines.clear()
            self._server_process = process
            return process

        return await finish(launch())

    async def _verify_decision_runtime(self, port: int) -> None:
        """Reject an older causal/chat-only binary before selecting Piccolo."""
        async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
            response = await client.get(f"http://127.0.0.1:{port}/v1/models")
            response.raise_for_status()
            models = response.json().get("data", [])
        if not any(
            item.get("id") == self._server_model_name
            and item.get("architecture", {}).get("output_modalities")
            == ["decisions"]
            for item in models
        ):
            raise RuntimeError(
                "Piccolo requires a llama.cpp runtime with Piccolo SystemOne "
                "and bidirectional prompt attention support. "
                "Update the inference engine in Models > QwenPaw Local.",
            )

    async def shutdown_server(self) -> None:
        """Shutdown the llama.cpp server if it's running."""
        with self._server_shutdown_context() as process:
            if process and process.poll() is None:
                await run_io(stop_server, process)
            await self._cancel_server_log_task()

    def shutdown_server_sync(self) -> None:
        """Best-effort synchronous cleanup for shutdown and atexit paths."""
        with self._server_shutdown_context() as process:
            if process and process.poll() is None:
                # Interpreter exit has no SDK scope to retry cleanup. Keep its
                # forced-reap fallback shorter than managed async shutdown.
                stop_server(
                    process,
                    graceful_timeout=SERVER_GRACE_SECONDS,
                    kill_timeout=1.0,
                )
            self._cancel_server_log_task_nowait()

    # -----------------------------
    # Internal helpers
    # -----------------------------
    def _resolve_dest_dir(self, dest: str | Path) -> Path:
        path = Path(dest)

        if path.exists() and not path.is_dir():
            raise ValueError("dest must be a directory path")

        return path

    def _prepare_model_files(
        self,
        model_path: Path,
    ) -> tuple[Path, Path | None]:
        """Validate the runtime and resolve the model files before switching."""
        if self._is_download_active():
            raise RuntimeError(
                "Wait for the inference engine update to finish before "
                "starting a model.",
            )
        installed, message = self.check_llamacpp_installation()
        if not installed:
            raise RuntimeError(message or "llama.cpp server is not installed")
        if not model_path.exists():
            raise FileNotFoundError(f"Model path not found: {model_path}")
        return self._resolve_model_file(model_path)

    def _resolve_model_file(
        self,
        model_path: Path,
    ) -> tuple[Path, Path | None]:
        if model_path.is_file():
            if model_path.suffix.lower() != ".gguf":
                raise RuntimeError(
                    f"Model file must be a .gguf file: {model_path}",
                )
            return model_path.resolve(), None

        gguf_files = sorted(
            candidate
            for candidate in model_path.rglob("*.gguf")
            if candidate.is_file()
            and not any(
                part.startswith(".")
                for part in candidate.relative_to(model_path).parts[:-1]
            )
        )
        if not gguf_files:
            raise RuntimeError(
                "Model repository at "
                f"{model_path} does not contain any .gguf files.",
            )

        mmproj_files = [
            candidate
            for candidate in gguf_files
            if candidate.name.lower().startswith("mmproj")
        ]
        model_files = [
            candidate
            for candidate in gguf_files
            if not candidate.name.lower().startswith("mmproj")
        ]

        if not model_files:
            raise RuntimeError(
                "Model repository at "
                f"{model_path} does not contain any model .gguf files.",
            )

        direct_models = [
            path for path in model_files if path.parent == model_path
        ]
        if direct_models:
            child_models = {
                path.relative_to(model_path).parts[0]
                for path in model_files
                if path.parent != model_path
            }
            model_files = direct_models
            mmproj_files = [
                path
                for path in mmproj_files
                if path.relative_to(model_path).parts[0] not in child_models
            ]

        return (
            model_files[0].resolve(),
            mmproj_files[0].resolve() if mmproj_files else None,
        )

    @staticmethod
    def _build_model_info(
        model_name: str,
        resolved_mmproj_path: Path | None,
    ) -> ModelInfo:
        supports_multimodal = resolved_mmproj_path is not None
        return ModelInfo(
            id=model_name,
            name=model_name,
            model_type=(
                "decision" if model_name in PICCOLO_REPO_IDS else "chat"
            ),
            supports_multimodal=supports_multimodal,
            # TODO: add more detailed capability flags
            supports_image=supports_multimodal,
            supports_video=False,
            probe_source="probed",
        )

    def _finalize_download_result(
        self,
        result: DownloadTaskResult,
        *,
        staging_dir: Path,
        final_dir: Path,
    ) -> tuple[DownloadTaskResult, int | None]:
        if result.status != DownloadTaskStatus.COMPLETED:
            return result, None

        backup_dir = final_dir.with_name(
            f".llamacpp-backup-{uuid.uuid4().hex}",
        )
        try:
            final_dir.parent.mkdir(parents=True, exist_ok=True)
            if final_dir.exists():
                final_dir.rename(backup_dir)
            try:
                staging_dir.rename(final_dir)
            except OSError:
                if backup_dir.exists():
                    backup_dir.rename(final_dir)
                raise
        except OSError as exc:
            logger.warning(
                "Failed to finalize llama.cpp download from %s to %s: %s",
                staging_dir,
                final_dir,
                exc,
            )
            return (
                DownloadTaskResult(
                    status=DownloadTaskStatus.FAILED,
                    error=(
                        "llama.cpp download completed, but installing "
                        f"files to {final_dir} failed: {exc}"
                    ),
                ),
                None,
            )

        # A successful swap is complete even if old-file cleanup is delayed.
        self._invalidate_runtime_probes()
        shutil.rmtree(backup_dir, ignore_errors=True)

        return (
            DownloadTaskResult(
                status=DownloadTaskStatus.COMPLETED,
                local_path=str(final_dir),
            ),
            None,
        )

    @staticmethod
    def _find_free_port(host: str = "127.0.0.1") -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, 0))
            sock.listen(1)
            return int(sock.getsockname()[1])

    @staticmethod
    def _is_port_available(port: int, host: str = "127.0.0.1") -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if system_info.get_os_name() == "windows" and hasattr(
                socket,
                "SO_EXCLUSIVEADDRUSE",
            ):
                sock.setsockopt(
                    socket.SOL_SOCKET,
                    socket.SO_EXCLUSIVEADDRUSE,
                    1,
                )
            try:
                sock.bind((host, port))
            except OSError:
                return False
        return True

    def _resolve_server_port(self, requested_port: int | None) -> int:
        if requested_port is None:
            return self._find_free_port()
        if not self._is_port_available(requested_port):
            raise ValueError(
                f"Requested llama.cpp port is unavailable: {requested_port}",
            )
        return requested_port

    @property
    def server_log_path(self) -> Path:
        """The log file llama-server writes to for the current launch."""
        return self.log_dir / "llama-server.log"

    def _record_server_log_line(self, text: str) -> None:
        """Keep a bounded tail of the current server process's output."""
        encoded = text.encode("utf-8")
        if len(encoded) > self._SERVER_LOG_TAIL_BYTES:
            text = encoded[-self._SERVER_LOG_TAIL_BYTES :].decode(
                "utf-8",
                errors="replace",
            )
        self._server_log_lines.append(text)
        total = sum(
            len(item.encode("utf-8")) for item in self._server_log_lines
        )
        while (
            len(self._server_log_lines) > 1
            and total > self._SERVER_LOG_TAIL_BYTES
        ):
            total -= len(self._server_log_lines.popleft().encode("utf-8"))

    async def _wait_for_server_logs(self) -> None:
        """Wait briefly for the log reader to drain output after early exit."""
        task = self._server_log_task
        if task is not None:
            if not task.done():
                with suppress(asyncio.TimeoutError, Exception):
                    await asyncio.wait_for(
                        asyncio.shield(task),
                        timeout=self._SERVER_LOG_DRAIN_WAIT_SECONDS,
                    )
            return
        if self._server_process and self._server_process.stdout:
            with suppress(asyncio.TimeoutError, Exception):
                await asyncio.wait_for(
                    self._drain_server_logs(self._server_process),
                    timeout=self._SERVER_LOG_DRAIN_WAIT_SECONDS,
                )

    def _server_exit_message(self, returncode: int | None) -> str:
        """Explain a dead server by its exit code and the tail of its log.

        The bare "exited before becoming ready" leaves the reader with no way
        to tell a missing runtime, an OOM kill and a bad model file apart. The
        exit code and the last log lines distinguish them without another run.
        """
        head = (
            "llama.cpp server exited before becoming ready "
            f"(exit code {returncode})"
        )
        tail = "\n".join(self._server_log_lines)
        if tail:
            return f"{head}. Last server output:\n{tail}"
        return (
            f"{head}. No server output was captured "
            f"(see {self.server_log_path})."
        )

    async def server_ready(
        self,
        timeout: float = 120.0,
    ) -> bool:
        """Check if the llama.cpp server is ready."""
        if not self._server_process or self._server_port is None:
            raise RuntimeError("llama.cpp server process was not created")

        health_url = f"http://127.0.0.1:{self._server_port}/health"
        deadline = asyncio.get_running_loop().time() + timeout
        async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
            while asyncio.get_running_loop().time() < deadline:
                returncode = self._server_process.poll()
                if returncode is not None:
                    await self._wait_for_server_logs()
                    raise RuntimeError(
                        self._server_exit_message(returncode),
                    )
                try:
                    response = await client.get(health_url)
                    if response.status_code < 500:
                        return True

                    logger.info(
                        "llama.cpp health check returned %s while "
                        "waiting for %s",
                        response.status_code,
                        health_url,
                    )
                except httpx.HTTPError as exc:
                    logger.info(
                        "llama.cpp health check failed for %s: %s",
                        health_url,
                        exc,
                    )

                await asyncio.sleep(1)
        raise RuntimeError("Timed out waiting for llama.cpp server to start")

    async def _drain_server_logs(
        self,
        process: subprocess.Popen | None = None,
    ) -> None:
        target = process if process is not None else self._server_process
        if not target or not target.stdout:
            return

        while True:
            try:
                line = await asyncio.to_thread(target.stdout.readline)
            except (OSError, ValueError):
                break
            if not line:
                break
            text = line.decode("utf-8", errors="replace").rstrip()
            logger.debug("llama-server: %s", text)
            if self._server_process is target and text:
                self._record_server_log_line(text)

    async def _cancel_server_log_task(self) -> None:
        task = self._server_log_task
        if task and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    def _cancel_server_log_task_nowait(self) -> None:
        task = self._server_log_task
        if task and not task.done():
            task.cancel()

    @contextmanager
    def _server_shutdown_context(self) -> Iterator[subprocess.Popen | None]:
        self._server_transitioning = True
        process = self._server_process
        try:
            yield process
            self._reset_server_state()
            # One job per backend, created again on the next start. Leaving the
            # handle open lets a start/reload cycle accumulate handles until the
            # process exits, so it is released once the server is known to be
            # stopped. It is deliberately not released when ``stop_server``
            # raised: that path keeps the process for a retry, and on Windows
            # closing the last handle kills it before the retry can use it.
            self._server_job.close()
        finally:
            self._server_transitioning = False

    def _reset_server_state(self) -> None:
        if (
            self._server_process is not None
            and self._server_process.stdout is not None
        ):
            self._server_process.stdout.close()
        self._server_process = None
        self._server_log_task = None
        self._server_port = None
        self._server_model_name = None
        self._server_log_lines.clear()
        self._server_transitioning = False

    def _shutdown_server_at_exit(self) -> None:
        with suppress(Exception):
            self.shutdown_server_sync()

    @staticmethod
    def _cleanup_download_path(path: Path) -> None:
        if not path.exists():
            return
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
            return
        path.unlink(missing_ok=True)

    @property
    def _download_headers(self) -> dict[str, str]:
        return {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/135.0.0.0 Safari/537.36"
            ),
            "Accept": "*/*",
        }

    def _resolve_os_name(self) -> str:
        os_name = system_info.get_os_name()
        if os_name in ("windows", "macos", "linux"):
            return os_name
        raise RuntimeError(f"Unsupported OS: {os_name}")

    def _resolve_arch(self) -> str:
        arch = system_info.get_architecture()
        if arch in ("x64", "arm64"):
            return arch
        raise RuntimeError(f"Unsupported architecture: {arch}")

    def _ensure_supported_macos_version(self) -> tuple[bool, str]:
        if self.os_name != "macos":
            return True, ""
        macos_version = system_info.get_macos_version()
        if macos_version is None:
            logger.warning("Unable to determine macOS version for llama.cpp")
            return False, "Unknown macOS version"

        if macos_version < self._MIN_MACOS_VERSION:
            current_version = ".".join(str(part) for part in macos_version)
            min_version = ".".join(
                str(part) for part in self._MIN_MACOS_VERSION
            )
            return (
                False,
                f"Unsupported macOS version: {current_version} "
                f"(requires {min_version} or later)",
            )
        return True, ""

    def _resolve_backend(self) -> str:
        # On macOS and Linux, only CPU backend is supported
        if self.os_name in ("macos", "linux"):
            return "cpu"

        # On Windows, check for CUDA support
        if self.cuda_version is not None:
            return "cuda"
        return "cpu"

    def _resolve_cuda_version(self) -> Optional[str]:
        if self.os_name != "windows":
            return None

        cuda_version = system_info.get_cuda_version()
        if cuda_version is None:
            return None

        parts = cuda_version.split(".")
        major = parts[0]
        minor = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0

        if major == "12":
            return "12.4" if minor >= 4 else None
        if major == "13":
            return "13.1"
        return None

    def _build_filename(self, tag: str) -> str:
        if self.os_name == "macos":
            return f"llama-{tag}-bin-macos-{self.arch}.tar.gz"

        if self.os_name == "linux":
            return f"llama-{tag}-bin-ubuntu-{self.arch}.tar.gz"

        if self.os_name == "windows":
            if self.backend == "cuda":
                if self.arch != "x64":
                    raise RuntimeError(
                        "Windows CUDA package is only supported for x64.",
                    )
                return (
                    f"llama-{tag}-bin-win-cuda-"
                    f"{self.cuda_version}-{self.arch}.zip"
                )
            return f"llama-{tag}-bin-win-cpu-{self.arch}.zip"

        raise RuntimeError(f"Unsupported OS: {self.os_name}")

    def _runtime_target(self) -> str:
        filename = self._build_filename("runtime")
        return (
            filename.removeprefix("llama-runtime-bin-")
            .removesuffix(
                ".tar.gz",
            )
            .removesuffix(".zip")
        )
