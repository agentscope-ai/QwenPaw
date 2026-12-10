# -*- coding: utf-8 -*-
from __future__ import annotations

import atexit
import asyncio
import json
import logging
import os
import shutil
import socket
import subprocess
import uuid
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import httpx

from .io_helpers import (
    SERVER_GRACE_SECONDS,
    ProcessReferenceUnavailable,
    close_process_reference,
    create_server_job,
    finish,
    has_stable_process_reference,
    open_process_reference,
    pid_is_alive,
    pidfd_is_alive,
    process_server_token,
    process_started_at,
    run_io,
    server_owns_port,
    stop_server,
    stop_server_by_pid,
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


class RecordedServerUnverified(RuntimeError):
    """The record names a live server whose ownership cannot be established.

    This is deliberately an error instead of a silent "not ours": starting a
    second server and overwriting the record would leave the first process
    holding memory with nothing left to find it. The record is preserved so the
    next attempt can verify it again.
    """


class LlamaCppBackend(BinaryDownloads):
    """
    QwenPaw local model backend for managing llama.cpp server installation
    and setup.
    """

    _MIN_MACOS_VERSION = (13, 3)
    # A Linux /proc start time is quantised to one 10 ms clock tick. A 50 ms
    # window spans several ticks, so a pid reused by a process started in a
    # later tick could still compare equal. Keep the tolerance below one tick:
    # it only absorbs float serialisation, and the pidfd/handle remains the
    # authority once a signal is sent.
    _PID_START_IDENTITY_SECONDS = 0.001

    def __init__(self, *, data_dir: Path):
        self.os_name = self._resolve_os_name()
        self.arch = self._resolve_arch()
        self.cuda_version = self._resolve_cuda_version()
        self.backend = self._resolve_backend()
        self.target_dir = data_dir / "bin"
        self.log_dir = data_dir / "logs"
        self.run_dir = data_dir / "run"
        self._server_process: subprocess.Popen | None = None
        self._server_job = create_server_job()
        self._server_log_task: asyncio.Task[None] | None = None
        self._server_port: int | None = None
        self._server_model_name: str | None = None
        # Set when this backend is serving a process it did not spawn, so the
        # shutdown path knows there is no Popen to signal.
        self._adopted_pid: int | None = None
        # When the adopted process started. A pid alone stops identifying a
        # process once its first holder exits, so the shutdown path compares
        # this value before signalling anything.
        self._adopted_started_at: float | None = None
        # A pidfd opened when the server was adopted. Checking that the API
        # exists is not enough: the kernel can refuse to open it, and a signal
        # sent to the bare number afterwards could reach a different process.
        # Holding the descriptor from adoption makes the signal address the
        # process that was verified.
        self._adopted_pidfd: int | None = None
        # A per-launch nonce stored in the child environment and in the record.
        # It identifies this server even when a pid was reused inside one
        # creation-time tick.
        self._server_token: str | None = None
        self._server_transitioning = False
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
        """Return the current llama.cpp server status snapshot.

        An adopted server has no ``Popen``: it was started by an earlier run
        and is held only by its pid. Reporting ``running=False`` there made the
        status endpoint contradict the model name and port it returned, so both
        kinds of ownership are answered here.
        """
        process = self._server_process
        if process is not None:
            running = process.poll() is None
            pid = process.pid if running else None
        elif self._adopted_pid is not None:
            running = self._adopted_server_is_alive()
            pid = self._adopted_pid if running else None
        else:
            running = False
            pid = None
        return {
            "running": running,
            "port": self._server_port,
            "model_name": self._server_model_name,
            "pid": pid,
        }

    def is_server_transitioning(self) -> bool:
        """Return whether the llama.cpp server is starting or stopping."""
        return self._server_transitioning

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
    ) -> LlamaCppServerSetupResult:
        """Setup llama.cpp server and return the runtime port and model info.

        Args:
            model_path: Path to a local HF repo directory or GGUF file
            model_name: Name of the model to be used in the server
            max_context_length: Optional context window passed to llama.cpp
            port: Optional fixed server port. None means auto select.
            before_restart: Check whether the running process can be replaced.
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
        elif (
            model_name == self._server_model_name
            and self._adopted_pid is not None
            and (port is None or port == self._server_port)
            and self._adopted_server_is_alive()
        ):
            # The adopted server has no Popen, so the branch above never saw
            # it: a second start for the same model went through adoption
            # again, opened another pidfd and overwrote the held one, leaking
            # a descriptor per start. Reuse it while it is still the process
            # this backend adopted.
            logger.info(
                "Requested model %s is already served on port %s by the "
                "adopted pid %s",
                model_name,
                self._server_port,
                self._adopted_pid,
            )
            return LlamaCppServerSetupResult(
                port=self._server_port,
                model_info=model_info,
            )
        adopted = await self._try_adopt_recorded_server(
            model_name=model_name,
            model_info=model_info,
            requested_port=port,
        )
        if adopted is not None:
            return adopted

        # Validate a target port that differs from the recorded one before
        # stopping anything. Stopping the old server first and only then
        # discovering that the requested port is taken leaves the user with
        # neither the old server nor a new one.
        recorded = self._read_server_record()
        recorded_port = recorded.get("port") if recorded else None
        prevalidated_port = None
        if (
            port is not None
            and recorded_port is not None
            and port != recorded_port
        ):
            prevalidated_port = self._resolve_server_port(port)

        # Stop whatever this backend is actually serving, whether it was
        # started in this process (`_server_process`) or adopted from an earlier
        # one (`_adopted_pid`). Only checking `_server_process` left an adopted
        # model running under the new one: the record was overwritten and the
        # old server kept its memory, which is the duplicate this adoption is
        # meant to end.
        running_pid = None
        if (
            self._server_process is not None
            and self._server_process.poll() is None
        ):
            running_pid = self._server_process.pid
        elif self._adopted_pid is not None and self._adopted_pid_is_still_ours(
            self._adopted_pid,
        ):
            running_pid = self._adopted_pid
        if running_pid is not None:
            if before_restart is not None:
                before_restart(running_pid)
            await self.shutdown_server()
        else:
            # A previous run's server is not in this backend's _server_process
            # or _adopted_pid; the record is the only place that names it. Stop
            # it before the new start overwrites that record.
            await self._stop_recorded_server_if_present(before_restart)

        # Nothing is serving now. Drop any adopted identity (and its pidfd)
        # left behind by a server that exited on its own, so the new start
        # does not carry a stale handle into the record it writes.
        self._forget_adopted_server()

        self._server_transitioning = True
        try:
            port = (
                prevalidated_port
                if prevalidated_port is not None
                else self._resolve_server_port(port)
            )
            server_token = uuid.uuid4().hex
            self._server_token = server_token
            process = await self._create_server_process(
                resolved_model_path=resolved_model_path,
                resolved_mmproj_path=resolved_mmproj_path,
                model_name=model_name,
                port=port,
                max_context_length=max_context_length,
                server_token=server_token,
            )

            self._server_process = process
            self._server_port = port
            self._server_model_name = model_name
            self._server_log_task = asyncio.create_task(
                self._drain_server_logs(),
                name="llamacpp_server_logs",
            )

            logger.info("Waiting for llama.cpp server to become ready...")
            await self.server_ready()
            if model_name in PICCOLO_REPO_IDS:
                await self._verify_decision_runtime(port)
            logger.info("llama.cpp server is ready")
            self._write_server_record(
                pid=process.pid,
                port=port,
                model_name=model_name,
                model_path=resolved_model_path,
                process_created_at=await run_io(
                    process_started_at,
                    process.pid,
                ),
                server_token=server_token,
            )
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
        return [
            line.strip()
            for line in (result.stdout + result.stderr).splitlines()
            if line.strip() and not line.startswith("ggml")
        ][1:]

    async def get_version(self) -> str:
        """get llama.cpp server version using `llama-server --version`."""
        installed, message = self.check_llamacpp_installation()
        if not installed:
            raise RuntimeError(message or "llama.cpp server is not installed")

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
                    return tokens[0]
        raise RuntimeError(
            "Unexpected version output from llama.cpp server: "
            f"{(result.stdout + result.stderr)}",
        )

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
        server_token: str | None = None,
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
            "auto",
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
            environment = os.environ.copy()
            if server_token is not None:
                environment["QWENPAW_LLAMA_SERVER_TOKEN"] = server_token
            process = await asyncio.to_thread(
                subprocess.Popen,
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=environment,
                **process_options(),
            )
            # Bind the server to this process before anything can wait on it:
            # if we die abruptly the kernel takes it down too, instead of
            # leaving an orphan holding its port and its memory (#8830).
            self._server_job.assign(process)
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
            elif process is None and self._adopted_pid is not None:
                await self._stop_adopted_server()
            await self._cancel_server_log_task()

    async def _stop_adopted_server(self) -> None:
        """Stop the adopted server, but only while the pid is still its own.

        Adoption is by pid, and a pid outlives its process: once the server
        exits, the number can belong to anything. Comparing the creation time
        recorded at adoption with the one read now is what keeps this call
        from signalling an unrelated process.
        """
        pid = self._adopted_pid
        if pid is None:
            return
        if not await run_io(self._adopted_pid_is_still_ours, pid):
            logger.warning(
                "Not stopping pid %s: it is no longer the adopted "
                "llama.cpp server",
                pid,
            )
            return
        await run_io(
            stop_server_by_pid,
            pid,
            expected_started_at=self._adopted_started_at,
            pidfd=self._adopted_pidfd,
        )

    def _adopted_pid_is_still_ours(self, pid: int) -> bool:
        """Say whether *pid* is still the process this backend adopted."""
        started_at = self._adopted_started_at
        if started_at is None:
            return False
        if (
            os.name != "nt"
            and self._adopted_pidfd is not None
            and not pidfd_is_alive(self._adopted_pidfd)
        ):
            return False
        if not pid_is_alive(pid):
            return False
        current = process_started_at(pid)
        if current is None:
            return False
        if abs(current - started_at) > self._PID_START_IDENTITY_SECONDS:
            return False
        if self._server_token is not None:
            return process_server_token(pid) == self._server_token
        return True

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
            elif process is None and self._adopted_pid is not None:
                if self._adopted_pid_is_still_ours(self._adopted_pid):
                    # A failure to stop propagates out of the context body, so
                    # the record is kept for the next run instead of claiming
                    # the server is gone.
                    stop_server_by_pid(
                        self._adopted_pid,
                        graceful_timeout=SERVER_GRACE_SECONDS,
                        kill_timeout=1.0,
                        expected_started_at=self._adopted_started_at,
                        pidfd=self._adopted_pidfd,
                    )
                else:
                    logger.warning(
                        "Not stopping pid %s at exit: it is no longer the "
                        "adopted llama.cpp server",
                        self._adopted_pid,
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

    @property
    def server_record_path(self) -> Path:
        """Where the running server describes itself for the next start."""
        return self.run_dir / "llama-server.json"

    def _read_server_record(self) -> dict[str, Any] | None:
        """Read the last recorded server, or None when there is nothing usable.

        Only the fields the caller needs are validated here. A record that is
        malformed, half-written or missing is treated as absent rather than as
        an error: the worst case is starting a new server, which is exactly
        what happened before this file existed.
        """
        try:
            text = self.server_record_path.read_text(encoding="utf-8")
        except OSError:
            return None
        try:
            record = json.loads(text)
        except (ValueError, TypeError):
            return None
        if not isinstance(record, dict):
            return None
        if not isinstance(record.get("pid"), int):
            return None
        if not isinstance(record.get("port"), int):
            return None
        if (
            not isinstance(record.get("model_name"), str)
            or not record["model_name"]
        ):
            return None
        return record

    def _write_server_record(
        self,
        *,
        pid: int,
        port: int,
        model_name: str,
        model_path: Path,
        process_created_at: float | None = None,
        server_token: str | None = None,
    ) -> None:
        """Record the running server so a later start can adopt it.

        ``process_created_at`` is the process's own creation time, not the time
        this file is written. Only the former still identifies the process once
        the pid has been reused.

        Written through a temporary file and renamed into place so a crash
        mid-write leaves the previous record rather than a truncated one.
        """
        self.run_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "pid": pid,
            "port": port,
            "model_name": model_name,
            "model_path": str(model_path),
            "started_at": datetime.now(timezone.utc).isoformat(),
            "process_created_at": process_created_at,
            "server_token": server_token,
        }
        temporary = self.server_record_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(temporary, self.server_record_path)

    def _clear_server_record(self) -> None:
        """Drop the record; a stale one is never trusted, but leave nothing behind."""
        with suppress(OSError):
            self.server_record_path.unlink()

    def _read_log_tail(
        self,
        max_lines: int = 20,
        max_bytes: int = 8192,
    ) -> str:
        """Return the last few lines of the server log, or "" when unreadable.

        Bounded on purpose: the file is written by another process and can be
        large, so this reads only its tail rather than the whole thing.
        """
        path = self.server_log_path
        try:
            with path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - max_bytes))
                chunk = handle.read()
        except OSError:
            return ""
        lines = chunk.decode("utf-8", errors="replace").splitlines()
        return "\n".join(lines[-max_lines:])

    def _server_exit_message(self, returncode: int | None) -> str:
        """Explain a dead server by its exit code and the tail of its log.

        The bare "exited before becoming ready" leaves the reader with no way to
        tell a missing runtime, an OOM kill and a bad model file apart. The exit
        code and the last log lines distinguish them without another run.
        """
        head = (
            "llama.cpp server exited before becoming ready "
            f"(exit code {returncode})"
        )
        tail = self._read_log_tail()
        if tail:
            return f"{head}. Last lines of {self.server_log_path}:\n{tail}"
        return f"{head}. {self.server_log_path} is empty or unreadable."

    async def _verified_record_process(
        self,
        record: dict[str, Any],
    ) -> float | None:
        """Return the recorded process's creation time when it is provably ours.

        This checks process identity only: the pid is alive, its creation time
        matches the record, and it owns the recorded port. It deliberately does
        not require the model name to match: a model switch still has to stop
        the server named by the old record before it overwrites that record.

        ``None`` means "not proven ours". Two checks can fail to answer rather
        than answer "no": the creation time may be unreadable, and the socket
        owner may be unverifiable. Neither is evidence of ownership, so neither
        is accepted — an adopted process is later stopped by pid, and guessing
        there means signalling whatever inherited the number.
        """
        port = record["port"]
        if self._is_port_available(port):
            return None  # nothing is listening there any more

        # A reused pid would adopt, job-bind and later kill a process that has
        # nothing to do with the server this record describes.
        pid = record.get("pid")
        if not isinstance(pid, int) or pid <= 0:
            return None
        if not pid_is_alive(pid):
            return None

        created_at = await run_io(process_started_at, pid)
        if created_at is None:
            # A live pid whose creation time cannot be read may still be the
            # recorded server. "Cannot check" is not "not ours".
            raise RecordedServerUnverified(
                f"cannot read the creation time of recorded pid {pid}",
            )
        recorded_created_at = record.get("process_created_at")
        if not isinstance(recorded_created_at, (int, float)):
            # Records written before the creation time was stored cannot tell
            # a reused pid from the server they describe. Refuse to guess.
            raise RecordedServerUnverified(
                f"record for pid {pid} has no process creation time",
            )
        if (
            abs(created_at - recorded_created_at)
            > self._PID_START_IDENTITY_SECONDS
        ):
            return None

        # The port must belong to the recorded process, not merely to *some*
        # server that happens to answer with the same model name.
        owned = await run_io(server_owns_port, port, pid)
        if owned is None:
            raise RecordedServerUnverified(
                f"cannot verify whether pid {pid} owns port {port}",
            )
        if owned is False:
            return None

        recorded_token = record.get("server_token")
        if isinstance(recorded_token, str) and recorded_token:
            current_token = await run_io(process_server_token, pid)
            if current_token is None:
                raise RecordedServerUnverified(
                    f"cannot read the server token of pid {pid}",
                )
            if current_token != recorded_token:
                return None

        return created_at

    async def _verified_record_creation_time(
        self,
        record: dict[str, Any],
        model_name: str,
    ) -> float | None:
        """Return the recorded process's creation time when it is this model.

        The process must first pass :meth:`_verified_record_process`; then the
        health endpoint must answer and report the requested model id. The
        model check is separate because stopping an old server after a model
        switch must not depend on the old model being the one we now want.
        """
        if record.get("model_name") != model_name:
            return None

        created_at = await self._verified_record_process(record)
        if created_at is None:
            return None
        port = record["port"]

        try:
            async with httpx.AsyncClient(
                timeout=3.0,
                trust_env=False,
            ) as client:
                health = await client.get(f"http://127.0.0.1:{port}/health")
                if health.status_code >= 500:
                    return None
                models = await client.get(f"http://127.0.0.1:{port}/v1/models")
                if models.status_code != 200:
                    return None
                data = models.json().get("data", [])
        except (httpx.HTTPError, ValueError):
            return None
        if not any(item.get("id") == model_name for item in data):
            return None
        return created_at

    async def _probe_recorded_server(
        self,
        record: dict[str, Any],
        model_name: str,
    ) -> bool:
        """Say whether the recorded server is this same model, still serving."""
        verified = await self._verified_record_creation_time(
            record,
            model_name,
        )
        return verified is not None

    async def _stop_recorded_server_if_present(
        self,
        before_restart: Callable[[int], None] | None = None,
    ) -> None:
        """Stop the server named by the record before the record is replaced.

        A model or port change makes adoption return ``None``. The new backend
        then has neither a ``Popen`` nor an adopted pid, so the old server would
        keep its memory while the only record naming it is overwritten by the
        new start. Only a process that still owns the recorded port and matches
        the recorded creation time is touched. ``before_restart`` runs before
        the signal so the caller's replacement veto cannot be bypassed just
        because the process was found through the record.
        """
        record = self._read_server_record()
        if record is None:
            return
        pid = record["pid"]
        # Nothing to stop if the port is free or the pid is already gone. Do
        # this before opening a handle so a stale record cannot turn a normal
        # start into "no pidfd is available".
        if self._is_port_available(record["port"]):
            return
        if not isinstance(pid, int) or pid <= 0 or not pid_is_alive(pid):
            return
        # Bind the handle before checking identity. If the process exits and
        # the pid is reused after the checks, a later open would point at the
        # replacement and the stop would signal the wrong process.
        pidfd = None
        if os.name != "nt":
            pidfd = open_process_reference(pid)
            if pidfd is None:
                raise ProcessReferenceUnavailable(
                    f"cannot stop pid {pid}: no pidfd is available on this host",
                )
        try:
            created_at = await self._verified_record_process(record)
            if created_at is None:
                return
            if before_restart is not None:
                before_restart(pid)
            await run_io(
                stop_server_by_pid,
                pid,
                expected_started_at=created_at,
                pidfd=pidfd,
            )
            self._clear_server_record()
            logger.info(
                "Stopped the recorded llama.cpp server pid %s on port %s "
                "before starting a new model",
                pid,
                record["port"],
            )
        finally:
            close_process_reference(pidfd)

    async def _try_adopt_recorded_server(
        self,
        model_name: str,
        model_info: ModelInfo,
        requested_port: int | None,
    ) -> LlamaCppServerSetupResult | None:
        """Serve the server a previous run left behind, when it is provably ours.

        Nothing else stops a second copy from being started on a fresh port:
        each one holds several gigabytes, so a few restarts end with the machine
        out of commit and the next load dying quietly.

        Adoption is only offered where a signal can be bound to the process
        object itself (a Windows handle or a Linux pidfd). A bare pid cannot be
        signalled safely after a check: the number can be reused in between,
        and this backend is the one that later stops the server it adopted.
        """
        record = self._read_server_record()
        if record is None:
            return None
        if not has_stable_process_reference():
            logger.info(
                "Not adopting the recorded llama.cpp server: this platform "
                "cannot bind a signal to the process it names",
            )
            return None
        if requested_port is not None and requested_port != record["port"]:
            return None
        # Open the handle *before* the identity checks. If the original
        # process exits and its pid is reused after the checks, a handle opened
        # later would name the new process. Holding the handle first means the
        # subsequent stop or adoption signals the object that existed when the
        # checks started, not whatever inherited the number.
        #
        # This is a short syscall and is deliberately *not* run through
        # ``run_io``: when the awaiting task is cancelled while ``run_io``
        # waits for its worker, the worker still returns the descriptor but
        # the await already raised, so nobody owns it and it leaks. Opening
        # inline and assigning on the next synchronous line puts the descriptor
        # into the backend before any further await can cancel.
        adopted_pidfd = None
        if os.name != "nt":
            adopted_pidfd = open_process_reference(record["pid"])
            if adopted_pidfd is None:
                logger.warning(
                    "Not adopting pid %s: no pidfd could be opened for it",
                    record["pid"],
                )
                return None

        try:
            created_at = await self._verified_record_creation_time(
                record,
                model_name,
            )
        except BaseException:
            close_process_reference(adopted_pidfd)
            raise
        if created_at is None:
            close_process_reference(adopted_pidfd)
            return None

        self._forget_adopted_server()
        self._adopted_pid = record["pid"]
        self._adopted_started_at = created_at
        self._adopted_pidfd = adopted_pidfd
        self._server_port = record["port"]
        self._server_model_name = model_name
        self._server_token = record.get("server_token")
        self._server_process = None
        # Adopted without a Popen, so bind it to the job by pid: otherwise the
        # server we just claimed sits outside the job and outlives the next
        # crash exactly as the original orphan did. The binding re-opens the
        # process and compares its creation time, so a pid reused since the
        # probe is refused instead of joining the job and being killed with it.
        if not self._server_job.assign_pid(
            record["pid"],
            expected_started_at=created_at,
        ):
            logger.warning(
                "Not adopting pid %s: it could not be bound to the job",
                record["pid"],
            )
            self._adopted_pid = None
            self._adopted_started_at = None
            close_process_reference(self._adopted_pidfd)
            self._adopted_pidfd = None
            self._server_port = None
            self._server_model_name = None
            return None
        logger.info(
            "Adopted the running llama.cpp server pid %s on port %s for model %s",
            record["pid"],
            record["port"],
            model_name,
        )
        return LlamaCppServerSetupResult(
            port=record["port"],
            model_info=model_info,
        )

    async def server_ready(
        self,
        timeout: float = 120.0,
    ) -> bool:
        """Check if the llama.cpp server is ready.

        An adopted server has no ``Popen`` — it was started by an earlier run
        and is held by its pid. Judging readiness from ``_server_process``
        alone made the management endpoint answer ``available=false`` with
        "process was not created" for a server it had just listed as running.
        """
        if self._server_port is None or (
            self._server_process is None and self._adopted_pid is None
        ):
            raise RuntimeError("llama.cpp server process was not created")

        health_url = f"http://127.0.0.1:{self._server_port}/health"
        deadline = asyncio.get_running_loop().time() + timeout
        async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
            while asyncio.get_running_loop().time() < deadline:
                if self._server_process is not None:
                    if self._server_process.poll() is not None:
                        raise RuntimeError(
                            self._server_exit_message(
                                self._server_process.returncode,
                            ),
                        )
                elif not self._adopted_server_is_alive():
                    raise RuntimeError(
                        "Adopted llama.cpp server exited before it became ready",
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

    def _adopted_server_is_alive(self) -> bool:
        """Say whether the adopted server is still the process it was."""
        pid = self._adopted_pid
        if pid is None or not pid_is_alive(pid):
            return False
        return self._adopted_pid_is_still_ours(pid)

    async def _drain_server_logs(self) -> None:
        if not self._server_process or not self._server_process.stdout:
            return

        while True:
            line = await asyncio.to_thread(
                self._server_process.stdout.readline,
            )
            if not line:
                break
            logger.debug(
                "llama-server: %s",
                line.decode("utf-8", errors="replace").rstrip(),
            )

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
        self._forget_adopted_server()
        self._server_transitioning = False
        self._clear_server_record()

    def _forget_adopted_server(self) -> None:
        """Drop the adopted identity and the descriptor held for it."""
        self._adopted_pid = None
        self._adopted_started_at = None
        self._server_token = None
        close_process_reference(self._adopted_pidfd)
        self._adopted_pidfd = None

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
