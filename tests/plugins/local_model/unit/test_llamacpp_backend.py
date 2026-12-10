# -*- coding: utf-8 -*-
# pylint: disable=protected-access
from __future__ import annotations

import asyncio
import subprocess
import sys
import io
import os
import socket
import tarfile
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
import ctypes
import signal
from unittest import mock
from typing import Any, cast

import httpx
import pytest

import llamacpp.io_helpers as io_helpers
import llamacpp.llamacpp as downloader_module
from llamacpp.download_manager import (
    DownloadTaskResult,
    DownloadTaskStatus,
)
from llamacpp.io_helpers import (
    create_server_job,
    process_options,
    stop_server_by_pid,
)
from llamacpp.llamacpp import LlamaCppBackend
from llamacpp.model_types import LocalModelInfo as ModelInfo


async def test_setup_requires_an_installed_runtime(
    monkeypatch,
    tmp_path,
):
    downloader = _build_downloader(monkeypatch)
    monkeypatch.setattr(downloader, "_is_download_active", lambda: False)
    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (False, "llama.cpp server is not installed"),
    )
    with pytest.raises(RuntimeError, match="not installed"):
        await downloader.setup_server(tmp_path / "model.gguf", "A")
    assert downloader._server_process is None


async def test_failed_shutdown_preserves_process_and_blocks_replacement(
    monkeypatch,
    tmp_path,
):
    downloader = _build_downloader(monkeypatch)
    process = _FakeServerProcess()
    downloader._server_process = process
    downloader._server_port = 43111
    downloader._server_model_name = "A"

    async def read_logs():
        await asyncio.Future()

    log_task = asyncio.create_task(read_logs())
    downloader._server_log_task = log_task
    should_exit = False
    stop_calls = []

    def stop(*_args, **_kwargs):
        stop_calls.append(process)
        if should_exit:
            process.returncode = 0
        else:
            raise RuntimeError("llama.cpp did not exit")

    monkeypatch.setattr(downloader_module, "stop_server", stop)
    with pytest.raises(RuntimeError, match="did not exit"):
        await downloader.shutdown_server()
    assert downloader._server_process is process
    assert downloader.get_server_status()["model_name"] == "A"
    assert not log_task.done()
    assert not downloader.is_server_transitioning()
    assert len(stop_calls) == 1
    model = tmp_path / "replacement.gguf"
    model.touch()
    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    with pytest.raises(RuntimeError, match="did not exit"):
        await downloader.setup_server(model, "B")
    assert downloader._server_process is process
    assert downloader.get_server_status()["model_name"] == "A"
    assert not log_task.done()
    assert len(stop_calls) == 2

    should_exit = True
    await downloader.shutdown_server()
    assert len(stop_calls) == 3
    assert log_task.cancelled()
    assert downloader._server_process is None
    assert downloader._server_port is None
    assert downloader._server_model_name is None


@pytest.mark.parametrize("phase", ["port", "spawn", "ready", "cancel"])
async def test_failed_start_cleans_up_and_allows_retry(
    monkeypatch,
    tmp_path,
    phase,
):
    downloader = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    processes, stopped = [], []
    waiting = asyncio.Event()
    recovered = False

    def resolve_port(_port):
        if phase == "port" and not recovered:
            raise ValueError("port unavailable")
        return 43110

    async def create(**_kwargs):
        if phase == "spawn" and not recovered:
            raise OSError("process launch failed")
        process = _FakeServerProcess()
        processes.append(process)
        return process

    async def ready():
        if not recovered:
            if phase == "cancel":
                waiting.set()
                await asyncio.Future()
            raise RuntimeError("health check failed")
        return True

    def stop(process, **_kwargs):
        stopped.append(process)
        process.returncode = 0
        return SimpleNamespace(exited=True)

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(downloader, "_resolve_server_port", resolve_port)
    monkeypatch.setattr(downloader, "_create_server_process", create)
    monkeypatch.setattr(downloader, "server_ready", ready)
    monkeypatch.setattr(downloader_module, "stop_server", stop)
    starting = asyncio.create_task(downloader.setup_server(model, "A"))
    try:
        if phase == "cancel":
            await asyncio.wait_for(waiting.wait(), timeout=5)
            starting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await starting
        else:
            with pytest.raises((ValueError, OSError, RuntimeError)):
                await starting
        assert not downloader.is_server_transitioning()
        assert downloader._server_process is None
        assert downloader._server_port is None
        assert downloader._server_model_name is None
        assert downloader._server_log_task is None
        assert stopped == processes

        recovered = True
        result = await downloader.setup_server(model, "A")
        assert result.port == 43110
        assert downloader._server_process is processes[-1]
        assert processes[-1].returncode is None
    finally:
        starting.cancel()
        await asyncio.gather(starting, return_exceptions=True)


@pytest.mark.parametrize(
    "next_request",
    ["reuse", "invalid", "crashed", "runtime_download", "busy_port"],
)
async def test_setup_preserves_existing_service_behavior(
    monkeypatch,
    tmp_path,
    next_request,
):
    downloader = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    processes = []
    caller = threading.get_ident()
    resolve_model = downloader._resolve_model_file

    def prepare(model_path):
        assert threading.get_ident() != caller
        return resolve_model(model_path)

    monkeypatch.setattr(downloader, "_resolve_model_file", prepare)

    async def create(**_kwargs):
        process = _FakeServerProcess()
        processes.append(process)
        return process

    async def ready():
        return True

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(downloader, "_resolve_server_port", lambda _: 43110)
    monkeypatch.setattr(downloader, "_create_server_process", create)
    monkeypatch.setattr(downloader, "server_ready", ready)
    first = await downloader.setup_server(model, "A")
    original = processes[0]
    if next_request == "runtime_download":
        monkeypatch.setattr(downloader, "_is_download_active", lambda: True)
        with pytest.raises(RuntimeError, match="engine update"):
            await downloader.setup_server(model, "A")
    elif next_request == "invalid":
        with pytest.raises(FileNotFoundError):
            await downloader.setup_server(tmp_path / "missing.gguf", "B")
    elif next_request == "busy_port":

        def reject_restart(pid):
            assert pid == original.pid
            raise RuntimeError("running model is in use")

        with pytest.raises(RuntimeError, match="is in use"):
            await downloader.setup_server(
                model,
                "A",
                port=43111,
                before_restart=reject_restart,
            )
    else:
        if next_request == "crashed":
            original.returncode = 1
        result = await downloader.setup_server(model, "A")
        assert result == first
    assert len(processes) == (2 if next_request == "crashed" else 1)
    assert downloader._server_process is processes[-1]
    if next_request != "crashed":
        assert original.returncode is None


class _FakeServerProcess:
    def poll(self):
        return self.returncode

    def __init__(self, pid: int = 4321) -> None:
        self.pid = pid
        self.returncode = None
        self.stdout = None
        self.terminated = False
        self.killed = False

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


@pytest.mark.asyncio
async def test_cannot_start_model_while_runtime_is_being_replaced(
    monkeypatch,
    tmp_path,
):
    backend = _build_downloader(monkeypatch)
    monkeypatch.setattr(backend, "_is_download_active", lambda: True)
    with pytest.raises(RuntimeError, match="engine update"):
        await backend.setup_server(tmp_path, "AgentScope/Piccolo-4B-Q8_0")


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["agentscope-ai", "AgentScope"])
@pytest.mark.parametrize("size", ["4B", "9B", "27B"])
@pytest.mark.parametrize("suffix", ["", "-BF16", "-Q8_0", "-Q4_K_M"])
@pytest.mark.parametrize("requested,expected", [(4096, 4096), (65536, 8192)])
async def test_piccolo_requires_whole_prompt_without_cache(
    owner,
    size,
    suffix,
    requested,
    expected,
    monkeypatch,
    tmp_path,
):
    backend = _build_downloader(monkeypatch)
    calls = []

    def start(command, **_kwargs):
        calls.append(command)
        return _FakeServerProcess()

    monkeypatch.setattr(subprocess, "Popen", start)
    await backend._create_server_process(
        tmp_path / "model.gguf",
        None,
        f"{owner}/Piccolo-{size}{suffix}",
        9001,
        requested,
    )
    command = calls[0]
    for option in ("--ctx-size", "--batch-size", "--ubatch-size"):
        assert command[command.index(option) + 1] == str(expected)
    assert command[command.index("--parallel") + 1] == "1"
    assert "--no-cache-prompt" in command
    assert "--no-context-shift" in command


@pytest.mark.asyncio
@pytest.mark.parametrize("modalities", [["decisions"], ["text"], []])
@pytest.mark.parametrize("suffix", ["-Q8_0", "-BF16"])
async def test_piccolo_runtime_capability_gate(
    modalities,
    suffix,
    monkeypatch,
):
    backend = _build_downloader(monkeypatch)
    backend._server_model_name = f"agentscope-ai/Piccolo-4B{suffix}"
    original_client = httpx.AsyncClient

    def handler(request):
        assert request.url.path == "/v1/models"
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": backend._server_model_name,
                        "architecture": {"output_modalities": modalities},
                    },
                ],
            },
        )

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original_client(
            transport=httpx.MockTransport(handler),
            **kwargs,
        ),
    )
    if modalities == ["decisions"]:
        await backend._verify_decision_runtime(9001)
    else:
        with pytest.raises(
            RuntimeError,
            match="bidirectional prompt attention",
        ):
            await backend._verify_decision_runtime(9001)


class _FakeHttpxResponse:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


class _FakeBlockingStdout:
    def close(self):
        pass

    def readline(self) -> bytes:
        return b""


class _FakePopen:
    def __init__(self, pid: int = 2468) -> None:
        self.pid = pid
        self.stdout = _FakeBlockingStdout()
        self._returncode: int | None = None
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self._returncode

    def wait(self) -> int:
        self._returncode = 0
        return 0

    def terminate(self) -> None:
        self.terminated = True
        self._returncode = -15

    def kill(self) -> None:
        self.killed = True
        self._returncode = -9


class _FakeResponse:
    def __init__(
        self,
        payload: bytes,
        *,
        chunk_delay: float = 0.0,
    ) -> None:
        self._buffer = io.BytesIO(payload)
        self.headers = {"Content-Length": str(len(payload))}
        self._chunk_delay = chunk_delay

    def read(self, chunk_size: int) -> bytes:
        if self._chunk_delay:
            time.sleep(self._chunk_delay)
        return self._buffer.read(chunk_size)

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class _FakeStreamResponse:
    def __init__(
        self,
        payload: bytes,
        *,
        chunk_delay: float = 0.0,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._payload = payload
        self._chunk_delay = chunk_delay
        self.status_code = status_code
        self.headers = headers or {"Content-Length": str(len(payload))}
        self.request = httpx.Request("GET", "https://example.com/file")

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "download failed",
                request=self.request,
                response=httpx.Response(
                    self.status_code,
                    request=self.request,
                ),
            )

    def iter_bytes(self, chunk_size: int) -> object:
        for index in range(0, len(self._payload), chunk_size):
            if self._chunk_delay:
                time.sleep(self._chunk_delay)
            yield self._payload[index : index + chunk_size]

    def __enter__(self) -> _FakeStreamResponse:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class _FakeHttpxClient:
    def __init__(
        self,
        payload: bytes,
        *,
        chunk_delay: float = 0.0,
        status_code: int = 200,
        exc: Exception | None = None,
    ) -> None:
        self._payload = payload
        self._chunk_delay = chunk_delay
        self._status_code = status_code
        self._exc = exc
        self.stream_calls: list[tuple[str, str, dict[str, str] | None]] = []

    def stream(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
    ) -> _FakeStreamResponse:
        self.stream_calls.append((method, url, headers))
        if self._exc is not None:
            raise self._exc
        return _FakeStreamResponse(
            self._payload,
            chunk_delay=self._chunk_delay,
            status_code=self._status_code,
        )

    def __enter__(self) -> _FakeHttpxClient:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


def _make_zip_payload() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("llama-b1234/bin/server.exe", "zip-binary")
    return buffer.getvalue()


def _make_tar_gz_payload() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        content = b"tar-binary"
        info = tarfile.TarInfo(name="bin/server")
        info.size = len(content)
        archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def _make_tar_gz_payload_with_top_level_dir() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in {
            "llama-b1234/server": b"tar-binary",
            "llama-b1234/llama-cli": b"cli-binary",
        }.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def _build_downloader(
    monkeypatch: pytest.MonkeyPatch,
) -> LlamaCppBackend:
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_os_name",
        lambda: "linux",
    )
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_architecture",
        lambda: "x64",
    )
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_cuda_version",
        lambda: None,
    )
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_macos_version",
        lambda: (13, 0),
    )
    return LlamaCppBackend()


def test_init_rejects_macos_lower_than_13(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_os_name",
        lambda: "macos",
    )
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_architecture",
        lambda: "arm64",
    )
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_cuda_version",
        lambda: None,
    )
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_macos_version",
        lambda: (12, 7, 6),
    )

    llamacpp = LlamaCppBackend()
    ok, message = llamacpp.check_llamacpp_installability()
    assert not ok
    assert (
        message == "Unsupported macOS version: 12.7.6 (requires 13.3 or later)"
    )


def test_init_allows_macos_13_and_above(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_os_name",
        lambda: "macos",
    )
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_architecture",
        lambda: "arm64",
    )
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_cuda_version",
        lambda: None,
    )
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_macos_version",
        lambda: (13, 3),
    )

    downloader = LlamaCppBackend()

    assert downloader.os_name == "macos"


@pytest.mark.asyncio
async def test_list_devices_returns_trimmed_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)
    calls: list[list[str]] = []

    base_stderr = """
ggml_metal_device_init: tensor API disabled for pre-M5 and pre-A19 devices
ggml_metal_library_init: using embedded metal library
ggml_metal_library_init: loaded in 0.030 sec
ggml_metal_rsets_init: creating a residency set collection (keep_alive = 180 s)
ggml_metal_device_init: GPU name:   MTL0
ggml_metal_device_init: GPU family: MTLGPUFamilyApple7  (1007)
ggml_metal_device_init: GPU family: MTLGPUFamilyCommon3 (3003)
ggml_metal_device_init: GPU family: MTLGPUFamilyMetal3  (5001)
ggml_metal_device_init: simdgroup reduction   = true
ggml_metal_device_init: simdgroup matrix mul. = true
ggml_metal_device_init: has unified memory    = true
ggml_metal_device_init: has bfloat            = true
ggml_metal_device_init: has tensor            = false
ggml_metal_device_init: use residency sets    = true
ggml_metal_device_init: use shared buffers    = true
ggml_metal_device_init: recommendedMaxWorkingSetSize  = 11453.25 MB
Available devices:
"""

    def fake_run(
        command: list[str],
        **_kwargs: Any,
    ) -> subprocess.CompletedProcess:
        del _kwargs
        calls.append(command)
        return subprocess.CompletedProcess(
            args=command,
            returncode=0,
            stdout="",
            stderr=base_stderr,
        )

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(
        downloader_module.subprocess,
        "run",
        fake_run,
    )

    assert await downloader.list_devices() == []
    assert calls == [[str(downloader.executable), "--list-devices"]]

    base_stderr = (
        base_stderr
        + """
  MTL0: Apple M1 Pro (10922 MiB, 10922 MiB free)
  BLAS: Accelerate (0 MiB, 0 MiB free)"""
    )

    assert await downloader.list_devices() == [
        "MTL0: Apple M1 Pro (10922 MiB, 10922 MiB free)",
        "BLAS: Accelerate (0 MiB, 0 MiB free)",
    ]


@pytest.mark.asyncio
async def test_get_version_reads_stderr_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)

    def fake_run(
        command: list[str],
        **_kwargs: Any,
    ) -> subprocess.CompletedProcess:
        del _kwargs
        return subprocess.CompletedProcess(
            args=command,
            returncode=0,
            stdout="",
            stderr="""
ggml_metal_device_init: tensor API disabled for pre-M5 and pre-A19 devices
ggml_metal_library_init: using embedded metal library
ggml_metal_library_init: loaded in 0.009 sec
ggml_metal_rsets_init: creating a residency set collection (keep_alive = 180 s)
ggml_metal_device_init: GPU name:   MTL0
ggml_metal_device_init: GPU family: MTLGPUFamilyApple7  (1007)
ggml_metal_device_init: GPU family: MTLGPUFamilyCommon3 (3003)
ggml_metal_device_init: GPU family: MTLGPUFamilyMetal3  (5001)
ggml_metal_device_init: simdgroup reduction   = true
ggml_metal_device_init: simdgroup matrix mul. = true
ggml_metal_device_init: has unified memory    = true
ggml_metal_device_init: has bfloat            = true
ggml_metal_device_init: has tensor            = false
ggml_metal_device_init: use residency sets    = true
ggml_metal_device_init: use shared buffers    = true
ggml_metal_device_init: recommendedMaxWorkingSetSize  = 11453.25 MB
version: 8514 (406f4e3f6)
built with AppleClang 15.0.0.15000309 for Darwin arm64""",
        )

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(
        downloader_module.subprocess,
        "run",
        fake_run,
    )

    assert await downloader.get_version() == "8514"


@pytest.mark.asyncio
async def test_get_version_raises_when_command_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)

    def fake_run(
        command: list[str],
        **_kwargs: Any,
    ) -> subprocess.CompletedProcess:
        del _kwargs
        raise OSError("boom")

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(
        downloader_module.subprocess,
        "run",
        fake_run,
    )

    with pytest.raises(RuntimeError, match="boom"):
        await downloader.get_version()


@pytest.mark.asyncio
async def test_list_devices_raises_when_not_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (False, "llama.cpp is not installed"),
    )

    with pytest.raises(RuntimeError, match="llama.cpp is not installed"):
        await downloader.list_devices()


@pytest.mark.parametrize(
    ("cuda_version", "expected"),
    [
        ("12.3", None),
        ("12.4", "12.4"),
        ("12.8", "12.4"),
        ("13.0", "13.1"),
    ],
)
def test_init_maps_supported_windows_cuda_versions(
    monkeypatch: pytest.MonkeyPatch,
    cuda_version: str,
    expected: str | None,
) -> None:
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_os_name",
        lambda: "windows",
    )
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_architecture",
        lambda: "x64",
    )
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_cuda_version",
        lambda: cuda_version,
    )
    monkeypatch.setattr(
        downloader_module.system_info,
        "get_macos_version",
        lambda: None,
    )

    downloader = LlamaCppBackend()

    assert downloader.cuda_version == expected


def _patch_httpx_client(
    monkeypatch: pytest.MonkeyPatch,
    payload: bytes,
    *,
    chunk_delay: float = 0.0,
    status_code: int = 200,
    exc: Exception | None = None,
) -> _FakeHttpxClient:
    fake_client = _FakeHttpxClient(
        payload,
        chunk_delay=chunk_delay,
        status_code=status_code,
        exc=exc,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "Client",
        lambda **kwargs: fake_client,
    )
    return fake_client


class _FakeDownloadController:
    def __init__(self) -> None:
        self.started_spec = None
        self.cancel_called = False
        self.active = False

    def start(self, spec) -> None:
        self.started_spec = spec
        self.active = True

    def cancel(self) -> None:
        self.cancel_called = True
        self.active = False

    def is_active(self) -> bool:
        return self.active


def test_get_download_progress_returns_idle_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)

    assert downloader.get_download_progress() == {
        "status": "idle",
        "model_name": None,
        "downloaded_bytes": 0,
        "total_bytes": None,
        "speed_bytes_per_sec": 0.0,
        "source": None,
        "error": None,
        "local_path": None,
    }


def test_start_download_delegates_to_process_controller(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    downloader.target_dir = tmp_path / "install"
    controller = _FakeDownloadController()
    downloader.__dict__["_download_controller"] = controller

    downloader.start_download(
        base_url="https://example.com/releases",
        tag="b1234",
        chunk_size=64,
        timeout=15,
    )

    assert controller.started_spec is not None
    assert controller.started_spec.source == (
        "https://example.com/releases/b1234/"
        "llama-b1234-bin-ubuntu-x64.tar.gz"
    )
    assert controller.started_spec.task.payload["chunk_size"] == 64
    assert controller.started_spec.task.payload["timeout"] == 15
    assert controller.started_spec.task.payload["file_name"] == (
        "llama-b1234-bin-ubuntu-x64.tar.gz"
    )


@pytest.mark.asyncio
async def test_download_rejects_existing_file_dest(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    dest_file = tmp_path / "not-a-directory"
    dest_file.write_text("content")
    downloader.target_dir = dest_file

    with pytest.raises(ValueError, match="dest must be a directory path"):
        downloader.download(
            base_url="https://example.com/releases",
            tag="b1234",
        )


def test_download_worker_emits_failure_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    request = httpx.Request("GET", "https://example.com/fail")
    download_url = (
        "https://example.com/releases/b1234/llama-b1234-bin-win-cpu-x64.zip"
    )
    _patch_httpx_client(
        monkeypatch,
        b"",
        exc=httpx.ReadError("boom", request=request),
    )

    messages: list[dict[str, object]] = []

    class _Queue:
        def put(self, item):
            messages.append(item)

    downloader._download_worker(
        {
            "url": download_url,
            "staging_dir": str(tmp_path / "failure"),
            "file_name": "llama-b1234-bin-win-cpu-x64.zip",
            "chunk_size": 64,
            "timeout": 30,
            "headers": downloader._download_headers,
        },
        _Queue(),
    )

    assert messages[-1]["type"] == "result"
    assert isinstance(messages[-1]["payload"], dict)
    assert messages[-1]["payload"]["status"] == "failed"
    assert messages[-1]["payload"]["error"] == (
        "Unable to connect to the llama.cpp download server. "
        f"Request URL: {download_url}."
    )


@pytest.mark.parametrize(
    ("status_code", "expected_error"),
    [
        (
            403,
            "llama.cpp download address is unavailable or access is denied "
            "(HTTP 403). Please verify the requested version, or check "
            "whether your hardware or operating system version is "
            "supported.",
        ),
        (
            404,
            "llama.cpp download package was not found (HTTP 404). The "
            "requested version may not exist, is no longer available, or "
            "your hardware or operating system version is not supported.",
        ),
    ],
)
def test_download_worker_maps_http_status_errors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    status_code: int,
    expected_error: str,
) -> None:
    downloader = _build_downloader(monkeypatch)
    download_url = (
        "https://example.com/releases/b1234/llama-b1234-bin-win-cpu-x64.zip"
    )
    _patch_httpx_client(
        monkeypatch,
        b"",
        status_code=status_code,
    )

    messages: list[dict[str, object]] = []

    class _Queue:
        def put(self, item):
            messages.append(item)

    downloader._download_worker(
        {
            "url": download_url,
            "staging_dir": str(tmp_path / f"failure-{status_code}"),
            "file_name": "llama-b1234-bin-win-cpu-x64.zip",
            "chunk_size": 64,
            "timeout": 30,
            "headers": downloader._download_headers,
        },
        _Queue(),
    )

    assert messages[-1]["type"] == "result"
    assert isinstance(messages[-1]["payload"], dict)
    assert messages[-1]["payload"]["status"] == "failed"
    assert messages[-1]["payload"]["error"] == expected_error


def test_cancel_download_delegates_to_controller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)
    controller = _FakeDownloadController()
    downloader.__dict__["_download_controller"] = controller

    downloader.cancel_download()

    assert controller.cancel_called is True


def test_finalize_download_result_moves_staging_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    staging_dir = tmp_path / "staging"
    final_dir = tmp_path / "final"
    staging_dir.mkdir()
    (staging_dir / "bin").mkdir()
    (staging_dir / "bin" / "server").write_text("tar-binary")

    result, downloaded_bytes = downloader._finalize_download_result(
        DownloadTaskResult(
            status=DownloadTaskStatus.COMPLETED,
            local_path=str(staging_dir),
        ),
        staging_dir=staging_dir,
        final_dir=final_dir,
    )

    assert result.local_path == str(final_dir)
    assert downloaded_bytes is None
    assert not staging_dir.exists()
    assert (final_dir / "bin" / "server").read_text() == "tar-binary"


def test_finalize_download_result_returns_failed_result_on_fs_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    staging_dir = tmp_path / "staging"
    final_dir = tmp_path / "final"
    staging_dir.mkdir()
    (staging_dir / "bin").mkdir()
    (staging_dir / "bin" / "server").write_text("tar-binary")

    def _raise_move_error(src: Path, dst: Path) -> None:
        raise OSError("Permission denied")

    monkeypatch.setattr(Path, "rename", _raise_move_error)

    result, downloaded_bytes = downloader._finalize_download_result(
        DownloadTaskResult(
            status=DownloadTaskStatus.COMPLETED,
            local_path=str(staging_dir),
        ),
        staging_dir=staging_dir,
        final_dir=final_dir,
    )

    assert result.status == DownloadTaskStatus.FAILED
    assert result.local_path is None
    assert downloaded_bytes is None
    assert result.error == (
        "llama.cpp download completed, but installing files to "
        f"{final_dir} failed: Permission denied"
    )
    assert staging_dir.exists()
    assert not final_dir.exists()


def test_download_worker_flattens_single_top_level_archive_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    staging_dir = tmp_path / "flattened-install"
    download_url = (
        "https://example.com/releases/b1234/"
        "llama-b1234-bin-ubuntu-x64.tar.gz"
    )
    _patch_httpx_client(
        monkeypatch,
        _make_tar_gz_payload_with_top_level_dir(),
    )

    messages: list[dict[str, object]] = []

    class _Queue:
        def put(self, item):
            messages.append(item)

    downloader._download_worker(
        {
            "url": download_url,
            "staging_dir": str(staging_dir),
            "file_name": "llama-b1234-bin-ubuntu-x64.tar.gz",
            "chunk_size": 64,
            "timeout": 30,
            "headers": downloader._download_headers,
        },
        _Queue(),
    )

    assert (staging_dir / "server").read_text() == "tar-binary"
    assert (staging_dir / "llama-cli").read_text() == "cli-binary"
    assert not (staging_dir / "llama-b1234").exists()
    assert isinstance(messages[-1]["payload"], dict)
    assert messages[-1]["payload"]["status"] == "completed"


@pytest.mark.asyncio
async def test_setup_server_uses_popen_without_asyncio_subprocess(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    model_path = tmp_path / "demo.gguf"
    model_path.write_text("gguf")
    start_calls: list[tuple[list[str], dict[str, Any]]] = []

    class _FakeAsyncStdout:
        def close(self):
            pass

        def readline(self) -> bytes:
            return b""

    class _FakeStartedProcess:
        def poll(self):
            return self.returncode

        def __init__(self) -> None:
            self.pid = 2468
            self.stdout = _FakeAsyncStdout()
            self.returncode: int | None = None

        def wait(self, timeout=None) -> int:
            self.returncode = 0
            return 0

        def terminate(self) -> None:
            self.returncode = -15

        def kill(self) -> None:
            self.returncode = -9

    def fake_popen(command, **kwargs):
        start_calls.append((list(command), kwargs))
        return _FakeStartedProcess()

    async def fake_server_ready(*_args, **_kwargs) -> bool:
        return True

    downloader.os_name = "windows"
    monkeypatch.setattr(downloader_module, "process_options", lambda: {})
    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(
        downloader_module.subprocess,
        "Popen",
        fake_popen,
    )
    monkeypatch.setattr(downloader, "server_ready", fake_server_ready)

    setup_result = await downloader.setup_server(model_path, "demo-model")
    await asyncio.sleep(0)

    assert setup_result.port == downloader.get_server_status()["port"]
    assert setup_result.model_info == ModelInfo(
        id=f"demo-model",
        name=f"demo-model",
        supports_multimodal=False,
        supports_image=False,
        supports_video=False,
        probe_source=f"probed",
    )
    assert downloader.get_server_status() == {
        "running": True,
        "port": setup_result.port,
        "model_name": "demo-model",
        "pid": 2468,
    }
    assert len(start_calls) == 1
    command, options = start_calls[0]
    assert command == [
        str(downloader.executable),
        "--host",
        "127.0.0.1",
        "--port",
        str(setup_result.port),
        "--model",
        str(model_path.resolve()),
        "--alias",
        "demo-model",
        "--log-file",
        str(downloader.log_dir / "llama-server.log"),
        "--gpu-layers",
        "auto",
    ]
    assert options["stdout"] == downloader_module.asyncio.subprocess.PIPE
    assert options["stderr"] == downloader_module.asyncio.subprocess.STDOUT
    assert options["env"]["QWENPAW_LLAMA_SERVER_TOKEN"]


def test_resolve_model_file_returns_single_model_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    model_dir = tmp_path / "text-model"
    model_dir.mkdir()
    model_file = model_dir / "demo-model.gguf"
    model_file.write_text("model")

    resolved_model, resolved_mmproj = downloader._resolve_model_file(
        model_dir,
    )

    assert resolved_model == model_file.resolve()
    assert resolved_mmproj is None


def test_resolve_model_file_returns_model_and_mmproj(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    model_dir = tmp_path / "vision-model"
    model_dir.mkdir()
    mmproj_file = model_dir / "MMPROJ-F16.gguf"
    model_file = model_dir / "qwen2vl-model.gguf"
    mmproj_file.write_text("mmproj")
    model_file.write_text("model")

    resolved_model, resolved_mmproj = downloader._resolve_model_file(
        model_dir,
    )

    assert resolved_model == model_file.resolve()
    assert resolved_mmproj == mmproj_file.resolve()


def test_resolve_model_file_prefers_weights_from_the_selected_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    root = tmp_path / "owner"
    weights = root / "standalone.gguf"
    projection = root / "vision" / "mmproj.gguf"
    other = root / "repo"
    other.mkdir(parents=True)
    projection.parent.mkdir()
    for path in (
        weights,
        projection,
        other / "model.gguf",
        other / "mmproj.gguf",
    ):
        path.touch()

    assert downloader._resolve_model_file(root) == (
        weights.resolve(),
        projection.resolve(),
    )


def test_resolve_model_file_rejects_mmproj_only_repository(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    model_dir = tmp_path / "broken-model"
    model_dir.mkdir()
    (model_dir / "mmproj-model-f16.gguf").write_text("mmproj")

    with pytest.raises(RuntimeError, match="does not contain any model"):
        downloader._resolve_model_file(model_dir)


@pytest.mark.asyncio
async def test_setup_server_passes_mmproj_argument(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    model_dir = tmp_path / "vision-model"
    model_dir.mkdir()
    model_file = model_dir / "model-q4.gguf"
    mmproj_file = model_dir / "mmproj-BF16.gguf"
    model_file.write_text("model")
    mmproj_file.write_text("mmproj")
    start_commands: list[list[str]] = []

    class _FakeAsyncStdout:
        def close(self):
            pass

        def readline(self) -> bytes:
            return b""

    class _FakeStartedProcess:
        def poll(self):
            return self.returncode

        def __init__(self) -> None:
            self.pid = 1357
            self.stdout = _FakeAsyncStdout()
            self.returncode: int | None = None

        def wait(self, timeout=None) -> int:
            self.returncode = 0
            return 0

        def terminate(self) -> None:
            self.returncode = -15

        def kill(self) -> None:
            self.returncode = -9

    def fake_popen(command, **_kwargs):
        start_commands.append(list(command))
        return _FakeStartedProcess()

    async def fake_server_ready(*_args, **_kwargs) -> bool:
        return True

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(
        downloader_module.subprocess,
        "Popen",
        fake_popen,
    )
    monkeypatch.setattr(downloader, "server_ready", fake_server_ready)

    setup_result = await downloader.setup_server(model_dir, "vision-model")
    await asyncio.sleep(0)

    assert setup_result.model_info == ModelInfo(
        id=f"vision-model",
        name=f"vision-model",
        supports_multimodal=True,
        supports_image=True,
        supports_video=False,
        probe_source=f"probed",
    )

    (command,) = start_commands
    assert command[command.index("--mmproj") + 1] == str(
        mmproj_file.resolve(),
    )


@pytest.mark.asyncio
async def test_setup_server_uses_requested_port(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    model_path = tmp_path / "demo.gguf"
    model_path.write_text("gguf")
    start_commands: list[list[str]] = []

    class _FakeAsyncStdout:
        def close(self):
            pass

        def readline(self) -> bytes:
            return b""

    class _FakeStartedProcess:
        def poll(self):
            return self.returncode

        def __init__(self) -> None:
            self.pid = 8642
            self.stdout = _FakeAsyncStdout()
            self.returncode: int | None = None

        def wait(self, timeout=None) -> int:
            self.returncode = 0
            return 0

        def terminate(self) -> None:
            self.returncode = -15

        def kill(self) -> None:
            self.returncode = -9

    def fake_popen(command, **_kwargs):
        start_commands.append(list(command))
        return _FakeStartedProcess()

    async def fake_server_ready(*_args, **_kwargs) -> bool:
        return True

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(
        downloader,
        "_is_port_available",
        lambda requested_port: requested_port == 43110,
    )
    monkeypatch.setattr(
        downloader_module.subprocess,
        "Popen",
        fake_popen,
    )
    monkeypatch.setattr(downloader, "server_ready", fake_server_ready)

    setup_result = await downloader.setup_server(
        model_path,
        "demo-model",
        port=43110,
    )
    await asyncio.sleep(0)

    assert setup_result.port == 43110
    (command,) = start_commands
    assert command[command.index("--port") + 1] == "43110"


def test_resolve_server_port_rejects_unavailable_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)
    monkeypatch.setattr(
        downloader,
        "_is_port_available",
        lambda requested_port: False,
    )

    with pytest.raises(ValueError, match="43110"):
        downloader._resolve_server_port(43110)


def test_is_port_available_uses_exclusive_bind_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeSocket:
        def __init__(self) -> None:
            self.setsockopt_calls: list[tuple[int, int, int]] = []
            self.bound_address: tuple[str, int] | None = None

        def setsockopt(self, level: int, option: int, value: int) -> None:
            self.setsockopt_calls.append((level, option, value))

        def bind(self, address: tuple[str, int]) -> None:
            self.bound_address = address

        def __enter__(self) -> Any:
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

    fake_socket = _FakeSocket()
    exclusive_addr_use = getattr(socket, "SO_EXCLUSIVEADDRUSE", 0x4)

    monkeypatch.setattr(
        downloader_module.system_info,
        "get_os_name",
        lambda: "windows",
    )
    monkeypatch.setattr(
        downloader_module.socket,
        "SO_EXCLUSIVEADDRUSE",
        exclusive_addr_use,
        raising=False,
    )
    monkeypatch.setattr(
        downloader_module.socket,
        "socket",
        lambda *_args, **_kwargs: fake_socket,
    )

    assert LlamaCppBackend._is_port_available(43110) is True
    assert fake_socket.bound_address == ("127.0.0.1", 43110)
    assert fake_socket.setsockopt_calls == [
        (socket.SOL_SOCKET, exclusive_addr_use, 1),
    ]


@pytest.mark.asyncio
async def test_shutdown_server_uses_plugin_shutdown_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)
    process = _FakeServerProcess()
    calls: list[tuple[object, float]] = []

    def fake_shutdown_process(
        proc,
        *,
        graceful_timeout=5.0,
        kill_timeout=None,
    ):
        del kill_timeout
        calls.append((proc, graceful_timeout))

    downloader._server_process = cast(Any, process)
    downloader._server_port = 8080
    downloader._server_model_name = "demo"
    downloader._server_log_task = cast(
        asyncio.Task[None],
        SimpleNamespace(done=lambda: True),
    )

    monkeypatch.setattr(
        downloader_module,
        "stop_server",
        fake_shutdown_process,
    )

    await downloader.shutdown_server()

    assert calls == [(process, 5.0)]
    assert downloader.get_server_status() == {
        "running": False,
        "port": None,
        "model_name": None,
        "pid": None,
    }


@pytest.mark.asyncio
async def test_shutdown_server_releases_the_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unloading must release the job handle, not just stop the server.

    Leaving it open lets a start/reload cycle accumulate handles until the
    process exits, because a fresh job is created on the next start.
    """
    downloader = _build_downloader(monkeypatch)
    releases: list[str] = []
    monkeypatch.setattr(
        downloader._server_job,
        "close",
        lambda: releases.append("closed"),
    )

    await downloader.shutdown_server()

    assert releases == ["closed"]


async def test_failed_shutdown_keeps_the_job_for_the_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed stop keeps the job open so the retry can still use it.

    Releasing it here would terminate the server on Windows — the last handle
    going away kills everything in the job — while the process is deliberately
    kept for a retry, so the retry would be handed a corpse.
    """
    downloader = _build_downloader(monkeypatch)
    process = _FakeServerProcess()
    downloader._server_process = process
    releases: list[str] = []
    monkeypatch.setattr(
        downloader._server_job,
        "close",
        lambda: releases.append("closed"),
    )

    def stop(*_args, **_kwargs):
        raise RuntimeError("llama.cpp did not exit")

    monkeypatch.setattr(downloader_module, "stop_server", stop)
    with pytest.raises(RuntimeError, match="did not exit"):
        await downloader.shutdown_server()

    assert releases == []
    assert downloader._server_process is process


def test_force_shutdown_server_releases_the_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The synchronous exit path must release the handle as well."""
    downloader = _build_downloader(monkeypatch)
    releases: list[str] = []
    monkeypatch.setattr(
        downloader._server_job,
        "close",
        lambda: releases.append("closed"),
    )

    downloader.shutdown_server_sync()

    assert releases == ["closed"]


def test_force_shutdown_server_uses_plugin_shutdown_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)
    process = _FakeServerProcess()
    calls: list[tuple[object, float, float | None]] = []

    def fake_shutdown_process_sync(proc, *, graceful_timeout, kill_timeout):
        calls.append((proc, graceful_timeout, kill_timeout))

    downloader._server_process = cast(Any, process)
    downloader._server_log_task = cast(
        asyncio.Task[None],
        SimpleNamespace(done=lambda: True),
    )

    monkeypatch.setattr(
        downloader_module,
        "stop_server",
        fake_shutdown_process_sync,
    )

    downloader.shutdown_server_sync()

    assert calls == [(process, 5.0, 1.0)]


# ---- tests from #8841 (job lifetime) ----

# ---------------------------------------------------------------------------
# The server must not outlive a crashed provider (#8830)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_setup_server_binds_the_process_to_its_job(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Every launch hands the server to the job that outlives nothing."""
    downloader = _build_downloader(monkeypatch)
    model_path = tmp_path / "demo.gguf"
    model_path.write_text("gguf")
    assigned: list[int] = []

    class _FakeStdout:
        def close(self):
            pass

        def readline(self) -> bytes:
            return b""

    class _FakeStartedProcess:
        pid = 4321

        def __init__(self) -> None:
            self.stdout = _FakeStdout()
            self.returncode: int | None = None

        def poll(self):
            return self.returncode

        def wait(self, timeout=None) -> int:
            self.returncode = 0
            return 0

        def terminate(self) -> None:
            self.returncode = -15

        def kill(self) -> None:
            self.returncode = -9

    async def fake_server_ready(*_args, **_kwargs) -> bool:
        return True

    downloader.os_name = "windows"
    monkeypatch.setattr(downloader_module, "process_options", lambda: {})
    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(
        downloader_module.subprocess,
        "Popen",
        lambda command, **kwargs: _FakeStartedProcess(),
    )
    monkeypatch.setattr(downloader, "server_ready", fake_server_ready)
    monkeypatch.setattr(
        downloader._server_job,
        "assign",
        lambda process: assigned.append(process.pid),
    )

    await downloader.setup_server(model_path, "demo-model")
    await asyncio.sleep(0)

    assert assigned == [4321]


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="job objects are Windows-only",
)
def test_closing_the_job_terminates_the_server(tmp_path: Path) -> None:
    """A crash closes our handles, and closing them kills the server.

    This is the property the fix relies on: nothing has to run at exit, the
    kernel ends the member as soon as the last handle goes away.
    """
    job = create_server_job()
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        job.assign(process)
        time.sleep(0.5)
        assert process.poll() is None

        job.close()
        process.wait(timeout=10)
        assert process.poll() is not None
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        job.close()


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="job objects are Windows-only",
)
def test_closing_the_job_twice_releases_the_handle_once() -> None:
    """Unloading the plugin must release the job handle exactly once.

    The unload path stops the server but used to leave the job handle open, so
    starting a model and reloading the plugin accumulated handles until the
    process exited. ``close()`` is therefore called from every shutdown path,
    including twice for one unload; only the first call may release the handle.
    """
    job = create_server_job()
    # A real job is created lazily on first assign; a sentinel is enough to
    # count releases without spawning a child process.
    job._handle = 4321

    with mock.patch.object(
        io_helpers._KERNEL32,
        "CloseHandle",
    ) as close_handle:
        job.close()
        job.close()

    assert close_handle.call_count == 1
    assert close_handle.call_args_list[0].args == (4321,)
    assert job._handle is None


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="job objects are Windows-only",
)
def test_a_job_without_a_handle_is_harmless() -> None:
    """Test doubles and exotic launchers must not break a server start."""
    job = create_server_job()

    class _NoHandle:
        pid = 1

    job.assign(_NoHandle())


# ---------------------------------------------------------------------------
# On Linux the server must die with a SIGKILLed provider (#8830)
# ---------------------------------------------------------------------------

_HELPER = """
import os
import sys
import time

sys.path.insert(0, {plugin_dir!r})
import io_helpers

proc = io_helpers.subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(300)"],
    **io_helpers.process_options(),
)
print(proc.pid, flush=True)
time.sleep(300)
"""


def _alive(pid: int) -> bool:
    """True while the process exists and is not a zombie."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            return fh.read().split()[2].decode() != "Z"
    except FileNotFoundError:
        return False


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="PR_SET_PDEATHSIG is Linux-only",
)
def test_process_options_arms_pdeathsig(tmp_path: Path) -> None:
    """Linux children get the hook; other platforms must not."""
    options = process_options()
    assert options.get("start_new_session") is True
    assert callable(options.get("preexec_fn"))


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="PR_SET_PDEATHSIG is Linux-only",
)
def test_the_pdeathsig_hook_compares_the_captured_parent_pid(
    monkeypatch,
) -> None:
    """A provider that is itself PID 1 must not look like a dead parent.

    ``getppid() == 1`` is only "orphaned" when the original parent died. A
    provider that is PID 1 makes every child see 1, and comparing against the
    pid captured before ``Popen`` is what tells those two apart.
    """
    armed: list[tuple] = []
    monkeypatch.setattr(io_helpers, "_PRCTL", lambda *args: armed.append(args))
    monkeypatch.setattr(os, "getppid", lambda: 1)
    exits: list[int] = []
    monkeypatch.setattr(os, "_exit", lambda code: exits.append(code))

    io_helpers._make_pdeathsig_hook(1)()

    assert armed, "the signal was not armed"
    assert exits == [], "a child of a PID-1 provider exited on its own"


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="PR_SET_PDEATHSIG is Linux-only",
)
def test_the_pdeathsig_hook_exits_when_the_parent_changed(monkeypatch) -> None:
    """An adopted child must not keep running under a stranger supervisor.

    If the provider dies before the child arms its signal, the child is
    reparented to something whose pid is not 1 — the old check let that one
    run on unsupervised.
    """
    armed: list[tuple] = []
    monkeypatch.setattr(io_helpers, "_PRCTL", lambda *args: armed.append(args))
    monkeypatch.setattr(os, "getppid", lambda: 987654)
    exits: list[int] = []
    monkeypatch.setattr(os, "_exit", lambda code: exits.append(code))

    io_helpers._make_pdeathsig_hook(4242)()

    assert armed, "the signal was armed after the parent check, not before"
    assert exits == [1]


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="PR_SET_PDEATHSIG is Linux-only",
)
def test_the_server_dies_with_a_sigkilled_provider(tmp_path: Path) -> None:
    """One SIGKILL of the provider, no cleanup code runs, server is gone.

    This is the Linux half of #8830: stop_server() never runs on a crash, so
    the kernel has to do it. The helper stands in for the provider.
    """
    plugin_dir = (
        Path(__file__).resolve().parents[4]
        / "plugins"
        / "provider"
        / "local-llamacpp"
    )
    helper = tmp_path / "provider.py"
    helper.write_text(
        _HELPER.format(plugin_dir=str(plugin_dir)),
        encoding="utf-8",
    )

    parent = subprocess.Popen(
        [sys.executable, str(helper)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        first_line = parent.stdout.readline().strip()
        assert first_line, "the stand-in provider printed no pid:\n" + (
            parent.stderr.read() or "<no stderr>"
        )
        child_pid = int(first_line)
        time.sleep(0.5)
        assert _alive(child_pid), "the stand-in server did not start"

        parent.kill()
        parent.wait()
        time.sleep(1.5)

        assert not _alive(
            child_pid,
        ), "the server outlived a SIGKILLed provider"
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait()


# ---- tests for adopt / error reporting ----


async def test_server_exit_error_carries_the_code_and_log_tail(
    monkeypatch,
    tmp_path,
) -> None:
    """A dead server must say why, not just that it died.

    "exited before becoming ready" leaves a missing runtime, an OOM kill and a
    bad model file indistinguishable. The exit code separates them and the tail
    of the log names the reason without asking the user to run it again.
    """
    downloader = _build_downloader(monkeypatch)
    process = _FakeServerProcess()
    process.returncode = 1
    downloader._server_process = process
    downloader._server_port = 43210
    downloader.log_dir.mkdir(parents=True, exist_ok=True)
    downloader.server_log_path.write_text(
        "llama_model_loader: loaded meta data\n"
        "llama_model_load: error loading model: bad tensor\n",
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError) as excinfo:
        await downloader.server_ready(timeout=1)

    message = str(excinfo.value)
    assert "exit code 1" in message
    assert "error loading model: bad tensor" in message


async def test_server_exit_error_survives_a_missing_log(
    monkeypatch,
) -> None:
    """A missing log must not replace the exit code with a traceback."""
    downloader = _build_downloader(monkeypatch)
    process = _FakeServerProcess()
    process.returncode = -9
    downloader._server_process = process
    downloader._server_port = 43211

    with pytest.raises(RuntimeError) as excinfo:
        await downloader.server_ready(timeout=1)

    message = str(excinfo.value)
    assert "exit code -9" in message
    assert "empty or unreadable" in message


class _FakeProbeClient:
    """Answers /health and /v1/models the way a live server would."""

    def __init__(self, *, health_status=200, model_ids=(), fail=None):
        self._health = health_status
        self._models = list(model_ids)
        self._fail = fail

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def get(self, url):
        request = httpx.Request("GET", url)
        if self._fail is not None:
            raise self._fail
        if url.endswith("/health"):
            return httpx.Response(self._health, request=request)
        return httpx.Response(
            200,
            json={"data": [{"id": name} for name in self._models]},
            request=request,
        )


def _record(
    backend,
    *,
    pid,
    port,
    model_name,
    model_path,
    server_token="token",
):
    backend.run_dir.mkdir(parents=True, exist_ok=True)
    backend.server_record_path.write_text(
        __import__("json").dumps(
            {
                "pid": pid,
                "port": port,
                "model_name": model_name,
                "model_path": str(model_path),
                "started_at": "2026-11-24T00:00:00+00:00",
                # The creation time read from the process itself. A record
                # that only carries the write time is not adoption evidence:
                # it trails the real start by the model load.
                "process_created_at": _RECORD_STARTED_AT_EPOCH,
                "server_token": server_token,
            },
        ),
        encoding="utf-8",
    )


# Epoch seconds of the fixed ``started_at`` written by ``_record``.
_RECORD_STARTED_AT_EPOCH = 1795478400.0


def _trust_record(
    monkeypatch,
    *,
    alive=True,
    owns_port=True,
    created_at=None,
    server_token="token",
):
    """Make the recorded pid look like a live server this backend owns.

    The record names a pid the test never started, so the ownership checks are
    stubbed to answer "yes, this is still our server". A test that needs a
    mismatch stubs exactly one of them to say otherwise.
    """
    monkeypatch.setattr(
        downloader_module,
        "pid_is_alive",
        lambda *_args, **_kwargs: alive,
    )
    monkeypatch.setattr(
        downloader_module,
        "process_started_at",
        lambda *_args, **_kwargs: (
            _RECORD_STARTED_AT_EPOCH if created_at is None else created_at
        ),
    )
    monkeypatch.setattr(
        downloader_module,
        "process_server_token",
        lambda *_args, **_kwargs: server_token,
    )
    monkeypatch.setattr(
        downloader_module,
        "server_owns_port",
        lambda *_args, **_kwargs: owns_port,
    )
    # Adoption is offered only where a signal can be bound to the process
    # object. These cases are about what adoption does once that holds, so
    # they do not depend on the host's kernel version.
    monkeypatch.setattr(
        downloader_module,
        "has_stable_process_reference",
        lambda: True,
    )
    # The recorded pid does not exist, so a real pidfd cannot be opened for
    # it. Stand in a descriptor; closing it is a no-op for the same reason.
    monkeypatch.setattr(
        downloader_module,
        "open_process_reference",
        lambda _pid: 99,
    )
    # The stand-in descriptor is not a real kernel object, so polling it
    # would fail on POSIX and make a healthy record look dead. The pidfd
    # identity tests replace this with their own liveness result.
    monkeypatch.setattr(
        downloader_module,
        "pidfd_is_alive",
        lambda _fd: True,
    )
    monkeypatch.setattr(
        downloader_module,
        "close_process_reference",
        lambda _fd: None,
    )


def _accept_job(monkeypatch, backend, calls=None):
    """Make the job binding succeed, recording what it was asked to bind."""

    def assign(pid, expected_started_at=None):
        if calls is not None:
            calls.append((pid, expected_started_at))
        return True

    monkeypatch.setattr(backend._server_job, "assign_pid", assign)


def _assignment_recorder(calls: list[int]):
    """A job-bind stand-in that records each call and reports success."""

    def assign(*_args):
        calls.append(1)
        return 1

    return assign


async def test_setup_adopts_a_recorded_server_instead_of_spawning(
    monkeypatch,
    tmp_path,
) -> None:
    """A healthy recorded server is reused, not duplicated.

    Starting a second copy is what fills the machine: each one holds several
    gigabytes, so a few restarts end with the next load dying quietly.
    """
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch)
    _accept_job(monkeypatch, backend)

    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )

    spawned = []

    async def create(**_kwargs):
        spawned.append(True)
        raise AssertionError("a second server must not be started")

    monkeypatch.setattr(backend, "_create_server_process", create)

    result = await backend.setup_server(model, "A")

    assert result.port == 51000
    assert backend._adopted_pid == 4321
    assert backend._server_process is None
    assert not spawned


async def test_setup_ignores_a_record_for_a_different_model(
    monkeypatch,
    tmp_path,
) -> None:
    """Serving the wrong model silently is worse than starting the right one."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="B", model_path=model)
    _trust_record(monkeypatch)
    stopped = []
    monkeypatch.setattr(
        downloader_module,
        "stop_server_by_pid",
        lambda pid, **_kwargs: stopped.append(pid),
    )

    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["B"]),
    )

    spawned = []

    async def create(**_kwargs):
        spawned.append(True)
        process = _FakeServerProcess()
        process.returncode = None
        return process

    async def ready():
        return True

    monkeypatch.setattr(backend, "_create_server_process", create)
    monkeypatch.setattr(backend, "server_ready", ready)
    monkeypatch.setattr(backend, "_resolve_server_port", lambda _port: 51001)

    result = await backend.setup_server(model, "A")

    assert result.port == 51001
    assert backend._adopted_pid is None
    assert spawned
    assert stopped == [4321], "the old model's server must not be left behind"


async def test_setup_stops_a_recorded_server_on_a_different_port(
    monkeypatch,
    tmp_path,
) -> None:
    """A port change must replace the recorded server, not orphan it.

    Adoption deliberately refuses a record for another port. The new backend
    then has no Popen and no adopted pid, so without an explicit stop it would
    start a second server and overwrite the only record naming the first one.
    """
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch)
    stopped = []
    monkeypatch.setattr(
        downloader_module,
        "stop_server_by_pid",
        lambda pid, **_kwargs: stopped.append(pid),
    )
    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    spawned = []

    async def create(**_kwargs):
        spawned.append(True)
        process = _FakeServerProcess()
        process.returncode = None
        return process

    async def ready():
        return True

    monkeypatch.setattr(backend, "_create_server_process", create)
    monkeypatch.setattr(backend, "server_ready", ready)
    monkeypatch.setattr(backend, "_resolve_server_port", lambda _port: 51001)

    result = await backend.setup_server(model, "A", port=51001)

    assert result.port == 51001
    assert spawned
    assert stopped == [4321], "the old port's server must be stopped first"


async def test_setup_refuses_when_port_ownership_cannot_be_verified(
    monkeypatch,
    tmp_path,
) -> None:
    """Cannot verify is not the same as verified absent.

    If psutil is missing or cannot enumerate the process's sockets, starting a
    second server and overwriting the record would strand the first one. The
    record must stay and the start must stop.
    """
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch, owns_port=None)
    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    spawned = []

    async def create(**_kwargs):
        spawned.append(True)
        return _FakeServerProcess()

    monkeypatch.setattr(backend, "_create_server_process", create)

    with pytest.raises(RuntimeError, match="cannot verify whether"):
        await backend.setup_server(model, "A")

    assert spawned == []
    assert backend.server_record_path.exists(), "the record must be preserved"


async def test_setup_validates_the_new_port_before_stopping_the_record(
    monkeypatch,
    tmp_path,
) -> None:
    """A target-port conflict must not first destroy the working old server."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch)
    stopped = []
    monkeypatch.setattr(
        downloader_module,
        "stop_server_by_pid",
        lambda pid, **_kwargs: stopped.append(pid),
    )
    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    spawned = []

    async def create(**_kwargs):
        spawned.append(True)
        return _FakeServerProcess()

    monkeypatch.setattr(backend, "_create_server_process", create)

    with pytest.raises(ValueError, match="unavailable"):
        await backend.setup_server(model, "A", port=51001)

    assert stopped == [], "the old server must survive a rejected target port"
    assert spawned == []
    assert backend.server_record_path.exists()


async def test_recorded_server_stop_honours_before_restart(
    monkeypatch,
    tmp_path,
) -> None:
    """The caller's replacement veto must cover a record-only server too."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch)
    stopped = []
    monkeypatch.setattr(
        downloader_module,
        "stop_server_by_pid",
        lambda pid, **_kwargs: stopped.append(pid),
    )
    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["B"]),
    )
    spawned = []

    async def create(**_kwargs):
        spawned.append(True)
        return _FakeServerProcess()

    monkeypatch.setattr(backend, "_create_server_process", create)

    def veto(pid):
        raise RuntimeError(f"replacement vetoed for {pid}")

    with pytest.raises(RuntimeError, match="replacement vetoed"):
        await backend.setup_server(model, "A", before_restart=veto)

    assert stopped == []
    assert spawned == []
    assert backend.server_record_path.exists()


async def test_adoption_rejects_a_same_tick_pid_reuse_by_token(
    monkeypatch,
    tmp_path,
) -> None:
    """A same-tick pid reuse has the same creation time but not the nonce."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(
        backend,
        pid=4321,
        port=51000,
        model_name="A",
        model_path=model,
        server_token="old",
    )
    _trust_record(monkeypatch, server_token="new")
    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    spawned = []

    async def create(**_kwargs):
        spawned.append(True)
        process = _FakeServerProcess()
        process.returncode = None
        return process

    async def ready():
        return True

    monkeypatch.setattr(backend, "_create_server_process", create)
    monkeypatch.setattr(backend, "server_ready", ready)
    monkeypatch.setattr(backend, "_resolve_server_port", lambda _port: 51000)

    await backend.setup_server(model, "A")

    assert backend._adopted_pid is None
    assert spawned, "a same-tick reuse must not be adopted as the old server"


async def test_setup_ignores_a_record_whose_port_is_free(
    monkeypatch,
    tmp_path,
) -> None:
    """A free port means the recorded server is gone, whatever the pid says."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)

    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: True,
    )
    probed = []

    def client(**_kwargs):
        probed.append(True)
        return _FakeProbeClient(model_ids=["A"])

    monkeypatch.setattr(downloader_module.httpx, "AsyncClient", client)

    async def create(**_kwargs):
        return _FakeServerProcess()

    async def ready():
        return True

    monkeypatch.setattr(backend, "_create_server_process", create)
    monkeypatch.setattr(backend, "server_ready", ready)
    monkeypatch.setattr(backend, "_resolve_server_port", lambda _port: 51001)

    await backend.setup_server(model, "A")

    assert backend._adopted_pid is None
    assert not probed, "a free port should short-circuit before probing"


async def test_adopted_server_is_stopped_by_pid(monkeypatch, tmp_path) -> None:
    """There is no Popen for an adopted server, so shutdown goes by pid."""
    backend = _build_downloader(monkeypatch)
    backend._adopted_pid = 4321
    backend._adopted_started_at = _RECORD_STARTED_AT_EPOCH
    backend._server_port = 51000
    stopped = []

    def stop(pid, **_kwargs):
        stopped.append(pid)

    monkeypatch.setattr(downloader_module, "stop_server_by_pid", stop)
    _trust_record(monkeypatch)

    await backend.shutdown_server()

    assert stopped == [4321]
    assert backend._adopted_pid is None
    assert backend._server_port is None
    assert not backend.server_record_path.exists()


async def test_adopted_server_joins_the_job(monkeypatch, tmp_path) -> None:
    """An adopted server joins the job by pid, or it outlives the next crash.

    Adoption exists for the process a previous crash left behind, which is
    exactly when the job matters. Without binding it, the server we just
    claimed sits outside the job and the next hard kill orphans it again, so
    adopting would undo the protection instead of inheriting it.
    """
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch)

    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )

    bound: list[tuple[int, float | None]] = []
    _accept_job(monkeypatch, backend, bound)

    await backend.setup_server(model, "A")

    # The binding is asked to verify the same start time the probe verified.
    assert bound == [(4321, _RECORD_STARTED_AT_EPOCH)]


async def test_a_reused_pid_is_never_adopted_or_stopped(
    monkeypatch,
    tmp_path,
) -> None:
    """A dead pid whose port another server holds must not be trusted.

    The record is only a hint: the number can be reused once its holder exits,
    and a different copy of the same model can be the one answering on that
    port. Trusting the probe would bind an unrelated process to the job and
    terminate it on the next reload.
    """
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch, alive=False)

    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )

    bound: list[tuple[int, float | None]] = []
    _accept_job(monkeypatch, backend, bound)
    stopped: list[int] = []
    monkeypatch.setattr(
        downloader_module,
        "stop_server_by_pid",
        lambda pid, **_kwargs: stopped.append(pid),
    )

    async def create(**_kwargs):
        raise RuntimeError("start the right server instead")

    monkeypatch.setattr(backend, "_create_server_process", create)

    with pytest.raises(RuntimeError):
        await backend.setup_server(model, "A")

    assert backend._adopted_pid is None
    assert bound == [], "an unverified pid must not join the job"
    assert stopped == [], "an unverified pid must not be terminated"


async def test_a_port_owned_by_another_process_is_not_adopted(
    monkeypatch,
    tmp_path,
) -> None:
    """The port must belong to the recorded pid, not to a same-named server."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch, owns_port=False)

    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )

    async def create(**_kwargs):
        raise RuntimeError("start the right server instead")

    monkeypatch.setattr(backend, "_create_server_process", create)

    with pytest.raises(RuntimeError):
        await backend.setup_server(model, "A")

    assert backend._adopted_pid is None


async def test_an_unreadable_creation_time_is_not_trusted(
    monkeypatch,
    tmp_path,
) -> None:
    """No creation time means the pid cannot be told from a reused one."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch)
    monkeypatch.setattr(
        downloader_module,
        "process_started_at",
        lambda *_args, **_kwargs: None,
    )

    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )

    async def create(**_kwargs):
        raise RuntimeError("start the right server instead")

    monkeypatch.setattr(backend, "_create_server_process", create)

    with pytest.raises(RuntimeError):
        await backend.setup_server(model, "A")

    assert backend._adopted_pid is None


async def test_an_unverifiable_port_owner_is_not_trusted(
    monkeypatch,
    tmp_path,
) -> None:
    """Not knowing who listens on the port is not evidence that it is ours."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch)

    def unverifiable(*_args, **_kwargs):
        return None

    monkeypatch.setattr(
        downloader_module,
        "server_owns_port",
        unverifiable,
    )

    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )

    async def create(**_kwargs):
        raise RuntimeError("start the right server instead")

    monkeypatch.setattr(backend, "_create_server_process", create)

    with pytest.raises(RuntimeError):
        await backend.setup_server(model, "A")

    assert backend._adopted_pid is None


def test_stopping_an_absent_pid_is_a_no_op() -> None:
    """A pid that no longer exists must not be signalled.

    On Windows this exercises the handle path: ``OpenProcess`` fails and the
    function returns without calling ``TerminateProcess``. On POSIX the
    liveness check returns first.
    """
    stop_server_by_pid(2**31 - 1, kill_timeout=0.2)


@pytest.mark.skipif(os.name != "nt", reason="job is Windows-only")
def test_windows_job_refuses_a_half_second_reuse(monkeypatch) -> None:
    """Two processes half a second apart are not the same process."""
    kernel = mock.MagicMock()
    kernel.OpenProcess.return_value = 123
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: kernel)
    monkeypatch.setattr(
        io_helpers,
        "_windows_creation_time",
        lambda *_a, **_k: 1_000_000.5,
    )
    assigned: list[int] = []
    monkeypatch.setattr(
        io_helpers,
        "_KERNEL32",
        mock.MagicMock(
            AssignProcessToJobObject=_assignment_recorder(assigned),
        ),
    )

    job = io_helpers.ServerJob()
    bound = job.assign_pid(4321, expected_started_at=1_000_000.0)

    assert bound is False
    assert assigned == []


@pytest.mark.skipif(os.name != "nt", reason="job is Windows-only")
def test_windows_job_skips_a_handle_from_another_process(
    monkeypatch,
) -> None:
    """A pid reused before OpenProcess must not join the job.

    Binding an unrelated process would be worse than not adopting it: closing
    the job later terminates that process even though the stop path correctly
    skipped it.
    """
    kernel = mock.MagicMock()
    kernel.OpenProcess.return_value = 123
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: kernel)
    monkeypatch.setattr(
        io_helpers,
        "_windows_creation_time",
        lambda *_a, **_k: 1_000_000.0,
    )
    assigned: list[int] = []
    monkeypatch.setattr(
        io_helpers,
        "_KERNEL32",
        mock.MagicMock(
            AssignProcessToJobObject=_assignment_recorder(assigned),
        ),
    )

    job = io_helpers.ServerJob()
    bound = job.assign_pid(
        4321,
        expected_started_at=1_000_000.0 + 86400.0,
    )

    assert bound is False
    assert assigned == [], "an unverified handle must not join the job"


@pytest.mark.skipif(os.name == "nt", reason="pidfd is POSIX")
def test_posix_pidfd_checks_identity_before_signalling(monkeypatch) -> None:
    """A pidfd opened after a pid reuse names the wrong process."""
    sent: list[int] = []
    monkeypatch.setattr(os, "pidfd_open", lambda _pid: 99, raising=False)
    monkeypatch.setattr(
        signal,
        "pidfd_send_signal",
        lambda _fd, sig: sent.append(sig),
        raising=False,
    )
    monkeypatch.setattr(os, "close", lambda _fd: None)
    monkeypatch.setattr(
        io_helpers,
        "process_started_at",
        lambda *_a, **_k: 1_000_000.0,
    )
    monkeypatch.setattr(
        io_helpers,
        "pid_is_alive",
        lambda *_a, **_k: True,
    )

    stop_server_by_pid(
        4321,
        kill_timeout=1.0,
        expected_started_at=1_000_000.0 + 86400.0,
    )

    assert sent == [], "an unverified pidfd must not be signalled"


@pytest.mark.skipif(os.name != "nt", reason="handle path is Windows-only")
def test_windows_stop_skips_a_handle_from_another_process(
    monkeypatch,
) -> None:
    """A handle opened after a pid reuse must not be terminated.

    Simulates the window the review describes: ``OpenProcess`` succeeds, but
    the process the handle names started at a different time than the record.
    The creation time is read from the handle itself, so a mismatch is caught
    before anything is signalled.
    """
    kernel = mock.MagicMock()
    kernel.OpenProcess.return_value = 123
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: kernel)
    monkeypatch.setattr(
        io_helpers,
        "_windows_creation_time",
        lambda *_a, **_k: 1_000_000.0,
    )

    stop_server_by_pid(
        4321,
        kill_timeout=1.0,
        expected_started_at=1_000_000.0 + 86400.0,
    )

    kernel.TerminateProcess.assert_not_called()
    kernel.CloseHandle.assert_called_once_with(123)


@pytest.mark.skipif(
    os.name == "nt",
    reason="pidfd path is POSIX-only",
)
def test_status_rejects_a_same_tick_reuse_when_pidfd_has_exited(
    monkeypatch,
) -> None:
    """A reused pid can keep the creation time; the held pidfd still knows."""
    backend = _build_downloader(monkeypatch)
    backend._adopted_pid = 4321
    backend._adopted_started_at = _RECORD_STARTED_AT_EPOCH
    backend._adopted_pidfd = 99
    backend._server_port = 51000
    backend._server_model_name = "A"
    backend._server_token = "token"
    monkeypatch.setattr(
        downloader_module,
        "pid_is_alive",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        downloader_module,
        "process_started_at",
        lambda *_args, **_kwargs: _RECORD_STARTED_AT_EPOCH,
    )
    monkeypatch.setattr(
        downloader_module,
        "process_server_token",
        lambda *_args, **_kwargs: "token",
    )
    monkeypatch.setattr(
        downloader_module,
        "pidfd_is_alive",
        lambda *_args, **_kwargs: False,
    )

    assert backend._adopted_server_is_alive() is False
    assert backend.get_server_status()["running"] is False


@pytest.mark.skipif(
    os.name == "nt",
    reason="pidfd path is POSIX-only",
)
async def test_recorded_server_stop_opens_pidfd_before_identity_check(
    monkeypatch,
    tmp_path,
) -> None:
    """The pidfd must name the process before its identity is checked.

    Otherwise the original can exit, the pid can be reused, and a pidfd opened
    after the check would point at the replacement.
    """
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    calls: list[str] = []

    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module,
        "pid_is_alive",
        lambda *_args, **_kwargs: True,
    )

    def open_reference(pid):
        calls.append(f"open:{pid}")
        return 99

    def close_reference(fd):
        calls.append(f"close:{fd}")

    def stop(pid, **_kwargs):
        calls.append(f"stop:{pid}")

    monkeypatch.setattr(
        downloader_module,
        "open_process_reference",
        open_reference,
    )
    monkeypatch.setattr(
        downloader_module,
        "close_process_reference",
        close_reference,
    )
    monkeypatch.setattr(downloader_module, "stop_server_by_pid", stop)

    async def verify(record):
        calls.append(f"verify:{record['pid']}")
        return _RECORD_STARTED_AT_EPOCH

    monkeypatch.setattr(backend, "_verified_record_process", verify)

    await backend._stop_recorded_server_if_present()

    assert calls == [
        "open:4321",
        "verify:4321",
        "stop:4321",
        "close:99",
    ]


@pytest.mark.skipif(os.name != "nt", reason="handle path is Windows-only")
def test_windows_stop_skips_a_handle_from_a_later_tick(
    monkeypatch,
) -> None:
    """A 20 ms reuse is a different process, not a clock-rounding artifact."""
    kernel = mock.MagicMock()
    kernel.OpenProcess.return_value = 123
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: kernel)
    monkeypatch.setattr(
        io_helpers,
        "_windows_creation_time",
        lambda *_a, **_k: 1_000_000.0,
    )

    stop_server_by_pid(
        4321,
        kill_timeout=1.0,
        expected_started_at=1_000_000.0 + 0.02,
    )

    kernel.TerminateProcess.assert_not_called()
    kernel.CloseHandle.assert_called_once_with(123)


@pytest.mark.skipif(os.name != "nt", reason="handle path is Windows-only")
def test_windows_stop_terminates_the_process_it_opened() -> None:
    """The handle path must end the process it opened, not a bare pid."""
    proc = subprocess.Popen(
        ["cmd", "/c", "ping", "-n", "30", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        stop_server_by_pid(proc.pid, kill_timeout=5)
        proc.wait(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


async def test_shutdown_leaves_a_pid_reused_half_a_second_later_alone(
    monkeypatch,
    tmp_path,
) -> None:
    """A half-second reuse must not pass as the same process.

    The identity window is the clock's resolution, not a second: two
    different processes started 0.5 s apart used to compare equal.
    """
    backend = _build_downloader(monkeypatch)
    backend._adopted_pid = 4321
    backend._adopted_started_at = _RECORD_STARTED_AT_EPOCH
    backend._server_port = 51000
    stopped: list[int] = []

    monkeypatch.setattr(
        downloader_module,
        "stop_server_by_pid",
        lambda pid, **_kwargs: stopped.append(pid),
    )
    _trust_record(
        monkeypatch,
        created_at=_RECORD_STARTED_AT_EPOCH + 0.5,
    )

    await backend.shutdown_server()

    assert stopped == [], "a half-second reuse must not be stopped"


async def test_shutdown_leaves_a_pid_reused_twenty_ms_later_alone(
    monkeypatch,
    tmp_path,
) -> None:
    """A 50 ms window spans several Linux ticks; a 20 ms reuse must fail.

    The creation time is quantised to one 10 ms tick. With the old 50 ms
    tolerance, a process that inherited the pid in a later tick compared equal
    and could be signalled as if it were the adopted server.
    """
    backend = _build_downloader(monkeypatch)
    backend._adopted_pid = 4321
    backend._adopted_started_at = _RECORD_STARTED_AT_EPOCH
    backend._server_port = 51000
    stopped: list[int] = []

    monkeypatch.setattr(
        downloader_module,
        "stop_server_by_pid",
        lambda pid, **_kwargs: stopped.append(pid),
    )
    _trust_record(
        monkeypatch,
        created_at=_RECORD_STARTED_AT_EPOCH + 0.02,
    )

    await backend.shutdown_server()

    assert stopped == [], "a 20 ms reuse must not be stopped"


async def test_adoption_rejects_a_recorded_pid_reused_twenty_ms_later(
    monkeypatch,
    tmp_path,
) -> None:
    """A record whose pid was reused in a later tick is not adoption evidence."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(
        monkeypatch,
        created_at=_RECORD_STARTED_AT_EPOCH + 0.02,
    )
    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    spawned = []

    async def create(**_kwargs):
        spawned.append(True)
        process = _FakeServerProcess()
        process.returncode = None
        return process

    async def ready():
        return True

    monkeypatch.setattr(backend, "_create_server_process", create)
    monkeypatch.setattr(backend, "server_ready", ready)
    monkeypatch.setattr(backend, "_resolve_server_port", lambda _port: 51000)

    await backend.setup_server(model, "A")

    assert backend._adopted_pid is None
    assert spawned, "a reused pid must not be adopted as the old server"


async def test_shutdown_leaves_a_recycled_pid_alone(
    monkeypatch,
    tmp_path,
) -> None:
    """A pid that now belongs to another process must not be signalled."""
    backend = _build_downloader(monkeypatch)
    backend._adopted_pid = 4321
    backend._adopted_started_at = _RECORD_STARTED_AT_EPOCH
    backend._server_port = 51000
    stopped: list[int] = []

    monkeypatch.setattr(
        downloader_module,
        "stop_server_by_pid",
        lambda pid, **_kwargs: stopped.append(pid),
    )
    _trust_record(
        monkeypatch,
        created_at=_RECORD_STARTED_AT_EPOCH + 86400.0,
    )

    await backend.shutdown_server()

    assert stopped == [], "a recycled pid must not be terminated"
    assert backend._adopted_pid is None


async def test_a_record_without_any_time_is_not_adopted(
    monkeypatch,
    tmp_path,
) -> None:
    """Neither creation time nor start time means the pid cannot be judged."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    record = __import__("json").loads(
        backend.server_record_path.read_text(encoding="utf-8"),
    )
    record.pop("started_at", None)
    record.pop("process_created_at", None)
    backend.server_record_path.write_text(
        __import__("json").dumps(record),
        encoding="utf-8",
    )
    _trust_record(monkeypatch)

    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )

    async def create(**_kwargs):
        raise RuntimeError("start the right server instead")

    monkeypatch.setattr(backend, "_create_server_process", create)

    with pytest.raises(RuntimeError):
        await backend.setup_server(model, "A")

    assert backend._adopted_pid is None


async def test_a_pid_started_long_after_the_record_is_not_adopted(
    monkeypatch,
    tmp_path,
) -> None:
    """A recycled pid has a later creation time than the recorded start."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(
        monkeypatch,
        created_at=_RECORD_STARTED_AT_EPOCH + 86400.0,
    )

    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    # A healthy server answers here as well: the only fact that can reject this
    # record is the creation time, so the probe must fail on it alone.
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )

    async def create(**_kwargs):
        raise RuntimeError("start the right server instead")

    monkeypatch.setattr(backend, "_create_server_process", create)

    with pytest.raises(RuntimeError):
        await backend.setup_server(model, "A")

    assert backend._adopted_pid is None


async def test_switching_models_stops_the_adopted_server(
    monkeypatch,
    tmp_path,
) -> None:
    """Adopting A and then asking for B must not leave A holding memory.

    ``_server_process`` is ``None`` for an adopted server, so the old check
    skipped the stop entirely: B started, the record was overwritten, and A
    kept several gigabytes until the machine ran out.
    """
    backend = _build_downloader(monkeypatch)
    model_a = tmp_path / "a.gguf"
    model_a.write_bytes(b"GGUF")
    model_b = tmp_path / "b.gguf"
    model_b.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model_a)
    _trust_record(monkeypatch)
    _accept_job(monkeypatch, backend)
    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )

    await backend.setup_server(model_a, "A")
    status = backend.get_server_status()
    assert status["running"] is True, "an adopted server is still running"
    assert status["pid"] == 4321
    assert status["model_name"] == "A"

    stopped: list[int] = []
    monkeypatch.setattr(
        downloader_module,
        "stop_server_by_pid",
        lambda pid, **_kwargs: stopped.append(pid),
    )

    # B starts successfully. That is the case the old code got wrong: with no
    # failure to roll back, stopping A has to have happened before the start.
    replacement = _FakeServerProcess(pid=7777)

    async def create(**_kwargs):
        return replacement

    async def ready(**_kwargs):
        return True

    monkeypatch.setattr(backend, "_create_server_process", create)
    monkeypatch.setattr(backend, "server_ready", ready)

    await backend.setup_server(model_b, "B")

    assert stopped == [4321], "the adopted server has to be stopped"
    assert backend._adopted_pid is None
    assert backend._server_process is replacement


async def test_status_does_not_report_a_reused_adopted_pid_as_running(
    monkeypatch,
) -> None:
    """Liveness of the number is not ownership of the process.

    After the adopted server exits, the pid can belong to another process. The
    status endpoint must not keep claiming the old model and port are running
    just because that unrelated process is alive.
    """
    backend = _build_downloader(monkeypatch)
    backend._adopted_pid = 4321
    backend._adopted_started_at = _RECORD_STARTED_AT_EPOCH
    backend._server_port = 51000
    backend._server_model_name = "A"
    _trust_record(
        monkeypatch,
        created_at=_RECORD_STARTED_AT_EPOCH + 0.02,
    )

    status = backend.get_server_status()

    assert status["running"] is False
    assert status["pid"] is None


async def test_server_ready_accepts_an_adopted_process(monkeypatch) -> None:
    """An adopted server has no Popen; readiness must not depend on one.

    The management page asks this question for a server the same API lists as
    running, so answering "process was not created" contradicts it.
    """
    backend = _build_downloader(monkeypatch)
    backend._server_process = None
    backend._adopted_pid = 4321
    backend._adopted_started_at = _RECORD_STARTED_AT_EPOCH
    backend._server_port = 51000
    monkeypatch.setattr(
        downloader_module,
        "pid_is_alive",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        downloader_module,
        "process_started_at",
        lambda *_args, **_kwargs: _RECORD_STARTED_AT_EPOCH,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(),
    )

    assert await backend.server_ready(timeout=1) is True


async def test_server_ready_reports_a_dead_adopted_process(
    monkeypatch,
) -> None:
    """A dead adopted pid is an exit, not an endless wait."""
    backend = _build_downloader(monkeypatch)
    backend._server_process = None
    backend._adopted_pid = 4321
    backend._adopted_started_at = _RECORD_STARTED_AT_EPOCH
    backend._server_port = 51000
    monkeypatch.setattr(
        downloader_module,
        "pid_is_alive",
        lambda *_args, **_kwargs: False,
    )

    with pytest.raises(RuntimeError) as excinfo:
        await backend.server_ready(timeout=1)

    assert "exited before it became ready" in str(excinfo.value)


async def test_a_platform_without_a_process_reference_does_not_adopt(
    monkeypatch,
    tmp_path,
) -> None:
    """Without a handle or pidfd, a check cannot cover the signal.

    The adopted server is the one this backend later stops. Where the only
    way to stop it is a bare pid, a reuse between the check and the signal
    would hit a stranger, so the record is not adopted at all.
    """
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch)
    _accept_job(monkeypatch, backend)
    monkeypatch.setattr(
        downloader_module,
        "has_stable_process_reference",
        lambda: False,
    )
    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )

    spawned = []

    async def create(**_kwargs):
        spawned.append(True)
        return _FakeServerProcess()

    async def ready(**_kwargs):
        return True

    monkeypatch.setattr(backend, "_create_server_process", create)
    monkeypatch.setattr(backend, "server_ready", ready)
    monkeypatch.setattr(backend, "_resolve_server_port", lambda _port: 51001)

    result = await backend.setup_server(model, "A")

    assert result.port == 51001
    assert backend._adopted_pid is None
    assert spawned, "the server still has to start, just not by adoption"


async def test_a_record_with_only_a_write_time_is_not_adopted(
    monkeypatch,
    tmp_path,
) -> None:
    """The write time trails the real start by the model load.

    That gap is wide enough for a reused pid to look like the recorded server,
    so a record without the process's own creation time is not evidence.
    """
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    record = __import__("json").loads(
        backend.server_record_path.read_text(encoding="utf-8"),
    )
    record.pop("process_created_at", None)
    backend.server_record_path.write_text(
        __import__("json").dumps(record),
        encoding="utf-8",
    )
    _trust_record(monkeypatch)
    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )

    async def create(**_kwargs):
        raise RuntimeError("start the right server instead")

    monkeypatch.setattr(backend, "_create_server_process", create)

    with pytest.raises(RuntimeError):
        await backend.setup_server(model, "A")

    assert backend._adopted_pid is None


def test_server_owns_port_matches_the_probed_address(monkeypatch) -> None:
    """The listener has to be IPv4 on 127.0.0.1, not merely on the port.

    The probe is fixed to 127.0.0.1 and this plugin only binds 127.0.0.1, so a
    wildcard or IPv6 listener on the same port answers a different address and
    must not be credited as the recorded server.
    """
    import socket as socket_module

    import psutil

    class _Process:
        def __init__(self, rows):
            self._rows = rows

        def net_connections(self, kind=None):
            assert kind == "tcp"
            return self._rows

    rows = [
        SimpleNamespace(
            status=psutil.CONN_LISTEN,
            family=socket_module.AF_INET,
            laddr=SimpleNamespace(ip="192.168.1.9", port=51000),
        ),
        SimpleNamespace(
            status=psutil.CONN_LISTEN,
            family=socket_module.AF_INET,
            laddr=SimpleNamespace(ip="0.0.0.0", port=51000),
        ),
        SimpleNamespace(
            status=psutil.CONN_LISTEN,
            family=socket_module.AF_INET6,
            laddr=SimpleNamespace(ip="::", port=51000),
        ),
    ]
    monkeypatch.setattr(psutil, "Process", lambda _pid: _Process(rows))
    monkeypatch.setattr(
        psutil,
        "net_connections",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("host-wide enumeration is not used"),
        ),
    )

    assert io_helpers.server_owns_port(51000, 4321) is False

    rows.append(
        SimpleNamespace(
            status=psutil.CONN_LISTEN,
            family=socket_module.AF_INET,
            laddr=SimpleNamespace(ip="127.0.0.1", port=51000),
        ),
    )
    assert io_helpers.server_owns_port(51000, 4321) is True


@pytest.mark.skipif(os.name == "nt", reason="pidfd is POSIX")
def test_pidfd_wait_does_not_use_fd_sets(monkeypatch) -> None:
    """A pidfd at or above FD_SETSIZE raised inside select and skipped SIGKILL."""
    import select as select_module

    sent = []
    monkeypatch.setattr(os, "pidfd_open", lambda _pid: 4000, raising=False)
    monkeypatch.setattr(
        signal,
        "pidfd_send_signal",
        lambda _fd, sig: sent.append(sig),
        raising=False,
    )
    monkeypatch.setattr(os, "close", lambda _fd: None)
    monkeypatch.setattr(
        io_helpers,
        "process_started_at",
        lambda *_args, **_kwargs: 1_000_000.0,
    )
    monkeypatch.setattr(
        io_helpers,
        "pid_is_alive",
        lambda *_args, **_kwargs: True,
    )

    class _Poller:
        def register(self, fd, events):
            assert fd == 4000
            assert events == select_module.POLLIN

        def poll(self, timeout=None):
            assert timeout is not None and timeout > 0
            return [(4000, select_module.POLLIN)]

    monkeypatch.setattr(
        select_module,
        "poll",
        lambda: _Poller(),
        raising=False,
    )

    def no_select(*_args, **_kwargs):
        raise AssertionError("select() cannot take a pidfd above FD_SETSIZE")

    monkeypatch.setattr(select_module, "select", no_select)

    stop_server_by_pid(
        4321,
        kill_timeout=1.0,
        expected_started_at=1_000_000.0,
    )

    assert sent == [signal.SIGTERM]


@pytest.mark.skipif(os.name == "nt", reason="pidfd is POSIX")
def test_no_bare_pid_signal_without_a_pidfd(monkeypatch) -> None:
    """Without a pidfd the stop is reported as failed, not as done.

    The check and the kill would be two separate reads of a number that may be
    reused in between. Returning normally would let the caller clear the
    record while the old server keeps running, so this raises instead.
    """

    def no_pidfd(_pid):
        raise OSError("pidfd unavailable")

    monkeypatch.setattr(os, "pidfd_open", no_pidfd, raising=False)
    monkeypatch.setattr(
        io_helpers,
        "pid_is_alive",
        lambda *_args, **_kwargs: True,
    )
    killed = []
    monkeypatch.setattr(
        os,
        "kill",
        lambda pid, sig: killed.append((pid, sig)),
    )

    with pytest.raises(io_helpers.ProcessReferenceUnavailable):
        stop_server_by_pid(
            4321,
            kill_timeout=1.0,
            expected_started_at=1_000_000.0,
        )

    assert killed == [], "a bare pid must not be signalled without a pidfd"


@pytest.mark.skipif(os.name == "nt", reason="pidfd is POSIX")
async def test_start_is_refused_when_the_recorded_pidfd_cannot_be_opened(
    monkeypatch,
    tmp_path,
) -> None:
    """Having the API is not the same as being allowed to use it.

    ``pidfd_open`` can be present and still fail (ENOSYS on an old kernel).
    The recorded server cannot be adopted or stopped without a descriptor.
    Starting a second server would leave the recorded one running and then
    overwrite the only record naming it, so the start is refused and the
    record is kept for the next attempt.
    """
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch)
    # Isolate the pidfd: the job would accept the pid, so a refusal here can
    # only come from the missing descriptor.
    _accept_job(monkeypatch, backend)
    # The capability check still says yes; the open itself is what fails.
    monkeypatch.setattr(
        downloader_module,
        "open_process_reference",
        lambda _pid: None,
    )
    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )

    spawned = []

    async def create(**_kwargs):
        spawned.append(True)
        return _FakeServerProcess()

    async def ready(**_kwargs):
        return True

    monkeypatch.setattr(backend, "_create_server_process", create)
    monkeypatch.setattr(backend, "server_ready", ready)
    monkeypatch.setattr(backend, "_resolve_server_port", lambda _port: 51001)

    with pytest.raises(
        io_helpers.ProcessReferenceUnavailable,
        match="no pidfd is available",
    ):
        await backend.setup_server(model, "A")

    assert backend._adopted_pid is None
    assert backend._adopted_pidfd is None
    assert spawned == [], "a second server must not start beside the record"
    assert backend.server_record_path.exists()


async def test_a_failed_stop_keeps_the_adopted_record(
    monkeypatch,
    tmp_path,
) -> None:
    """A stop that cannot run must not look like a stopped server.

    The shutdown context clears the memory state and the record after the body
    returns. If the stop raised, that body must not return: the next run still
    needs the record to know the old server exists, otherwise a second copy
    starts beside it and memory doubles.
    """
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch)
    backend._server_process = None
    backend._adopted_pid = 4321
    backend._adopted_started_at = _RECORD_STARTED_AT_EPOCH
    backend._adopted_pidfd = 99
    backend._server_port = 51000
    backend._server_model_name = "A"

    def cannot_stop(*_args, **_kwargs):
        raise io_helpers.ProcessReferenceUnavailable(
            "cannot stop pid 4321: no pidfd is available on this host",
        )

    monkeypatch.setattr(downloader_module, "stop_server_by_pid", cannot_stop)

    with pytest.raises(io_helpers.ProcessReferenceUnavailable):
        await backend.shutdown_server()

    assert backend._adopted_pid == 4321
    assert backend._server_port == 51000
    assert backend.server_record_path.exists()


async def test_a_second_start_reuses_the_adopted_server(
    monkeypatch,
    tmp_path,
) -> None:
    """Starting the same model twice must not adopt the same server twice.

    An adopted server has no Popen, so the reuse branch skipped it and the
    second start went through adoption again: another pidfd was opened and
    the one held for the first start was overwritten, leaking a descriptor
    per start. Reuse the live, matching adoption instead.
    """
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch)
    _accept_job(monkeypatch, backend)
    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )
    calls = []
    original = backend._try_adopt_recorded_server

    async def counting(**kwargs):
        calls.append(kwargs)
        return await original(**kwargs)

    monkeypatch.setattr(backend, "_try_adopt_recorded_server", counting)

    first = await backend.setup_server(model, "A")
    second = await backend.setup_server(model, "A")

    assert first.port == 51000
    assert second.port == 51000
    assert len(calls) == 1, "the second start re-probed the record"
    assert backend._adopted_pid == 4321


@pytest.mark.skipif(os.name == "nt", reason="pidfd is POSIX")
async def test_a_second_start_opens_only_one_pidfd(
    monkeypatch,
    tmp_path,
) -> None:
    """Two starts, one descriptor: the held one is reused, not replaced."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch)
    _accept_job(monkeypatch, backend)
    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )
    opened = []

    def open_fd(pid):
        opened.append(pid)
        return 90 + len(opened)

    monkeypatch.setattr(
        downloader_module,
        "open_process_reference",
        open_fd,
    )

    await backend.setup_server(model, "A")
    await backend.setup_server(model, "A")

    assert opened == [4321], "a descriptor was opened for a reused server"
    assert backend._adopted_pidfd == 91


@pytest.mark.skipif(os.name == "nt", reason="pidfd is POSIX")
async def test_cancelling_the_wait_does_not_lose_the_pidfd(
    monkeypatch,
    tmp_path,
) -> None:
    """A cancelled open must not leave the descriptor unowned.

    ``run_io`` waits for its worker even after the awaiting task is cancelled,
    then raises. The worker has already opened the descriptor by then, and the
    caller never receives it, so it leaks. Opening inline and assigning on the
    next line puts it into the backend before any await can cancel.
    """
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    _record(backend, pid=4321, port=51000, model_name="A", model_path=model)
    _trust_record(monkeypatch)
    _accept_job(monkeypatch, backend)
    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        downloader_module.httpx,
        "AsyncClient",
        lambda **_kwargs: _FakeProbeClient(model_ids=["A"]),
    )
    opened = []

    def open_fd(pid):
        opened.append(pid)
        return 90

    monkeypatch.setattr(downloader_module, "open_process_reference", open_fd)

    original_run_io = downloader_module.run_io

    async def cancelling_run_io(func, *args, **kwargs):
        if func is open_fd:
            # This is what cancellation does to run_io: the worker finished,
            # the await raises, and the result is dropped.
            raise asyncio.CancelledError()
        return await original_run_io(func, *args, **kwargs)

    monkeypatch.setattr(downloader_module, "run_io", cancelling_run_io)

    result = await backend.setup_server(model, "A")

    assert result.port == 51000
    assert opened == [4321]
    assert backend._adopted_pidfd == 90
