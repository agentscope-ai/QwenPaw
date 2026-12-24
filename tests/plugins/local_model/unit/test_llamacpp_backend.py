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
from llamacpp.io_helpers import create_server_job, process_options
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
async def test_get_accelerator_info_detects_metal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)
    calls: list[str] = []

    async def fake_list_devices() -> list[str]:
        calls.append("list")
        return ["MTL0: Apple M5 Max (110100 MiB, 110100 MiB free)"]

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(downloader, "list_devices", fake_list_devices)

    expected = {"accelerator": "metal", "device_name": "Apple M5 Max"}
    assert await downloader.get_accelerator_info() == expected
    # The probe is cached so repeated status polls do not spawn a process.
    assert await downloader.get_accelerator_info() == expected
    assert calls == ["list"]


@pytest.mark.asyncio
async def test_get_accelerator_info_ignores_unknown_backends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)

    async def fake_list_devices() -> list[str]:
        return ["Vulkan0: AMD Radeon (16384 MiB, 16384 MiB free)"]

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(downloader, "list_devices", fake_list_devices)

    assert await downloader.get_accelerator_info() == {
        "accelerator": "cpu",
        "device_name": None,
    }


@pytest.mark.asyncio
async def test_get_accelerator_info_reports_cpu_without_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)

    async def fail_list_devices() -> list[str]:
        raise AssertionError("devices must not be probed without a runtime")

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (False, "llama.cpp is not installed"),
    )
    monkeypatch.setattr(downloader, "list_devices", fail_list_devices)

    assert await downloader.get_accelerator_info() == {
        "accelerator": "cpu",
        "device_name": None,
    }


@pytest.mark.asyncio
async def test_get_accelerator_info_retries_after_temporary_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)
    calls: list[str] = []

    async def flaky_list_devices() -> list[str]:
        calls.append("list")
        if len(calls) == 1:
            raise RuntimeError("temporary device probe failure")
        return ["MTL0: Apple M5 Max (110100 MiB, 110100 MiB free)"]

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(downloader, "list_devices", flaky_list_devices)

    assert await downloader.get_accelerator_info() == {
        "accelerator": None,
        "device_name": None,
    }
    assert await downloader.get_accelerator_info() == {
        "accelerator": "metal",
        "device_name": "Apple M5 Max",
    }
    assert calls == ["list", "list"]


@pytest.mark.asyncio
async def test_accelerator_snapshot_does_not_wait_and_shares_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def slow_list_devices() -> list[str]:
        calls.append("list")
        started.set()
        await release.wait()
        return ["MTL0: Apple M5 Max (110100 MiB, 110100 MiB free)"]

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(downloader, "list_devices", slow_list_devices)

    pending = {"accelerator": None, "device_name": None}
    assert await downloader.get_accelerator_snapshot() == pending
    await asyncio.wait_for(started.wait(), timeout=5)
    assert await downloader.get_accelerator_snapshot() == pending
    assert calls == ["list"]

    release.set()
    task = downloader._accelerator_probe.task
    assert task is not None
    await asyncio.wait_for(asyncio.shield(task), timeout=5)
    assert await downloader.get_accelerator_snapshot() == {
        "accelerator": "metal",
        "device_name": "Apple M5 Max",
    }
    assert calls == ["list"]


@pytest.mark.asyncio
async def test_version_snapshot_does_not_wait_and_shares_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)
    started = threading.Event()
    release = threading.Event()
    calls: list[list[str]] = []

    def slow_run(
        command: list[str],
        **_kwargs: Any,
    ) -> subprocess.CompletedProcess:
        calls.append(command)
        started.set()
        assert release.wait(timeout=5)
        return subprocess.CompletedProcess(
            args=command,
            returncode=0,
            stdout="",
            stderr="version: 8514 (406f4e3f6)\n",
        )

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(downloader_module.subprocess, "run", slow_run)

    try:
        assert await downloader.get_version_snapshot() is None
        assert await asyncio.to_thread(started.wait, 5)
        assert await downloader.get_version_snapshot() is None
        assert len(calls) == 1
    finally:
        release.set()
    task = downloader._version_probe.task
    assert task is not None
    await asyncio.wait_for(asyncio.shield(task), timeout=5)
    assert await downloader.get_version_snapshot() == "8514"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_stale_accelerator_probe_cannot_overwrite_new_runtime_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    downloader.target_dir = tmp_path / "install"
    downloader.__dict__["_download_controller"] = _FakeDownloadController()
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def changing_devices() -> list[str]:
        calls.append("list")
        if len(calls) == 1:
            started.set()
            await release.wait()
            return ["MTL0: Old GPU (1024 MiB, 1024 MiB free)"]
        return ["CUDA0: New GPU (2048 MiB, 2048 MiB free)"]

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(downloader, "list_devices", changing_devices)
    probe = asyncio.create_task(downloader.get_accelerator_info())
    await asyncio.wait_for(started.wait(), timeout=5)

    downloader.start_download(
        base_url="https://example.com/releases",
        tag="b1234",
    )
    release.set()
    assert await asyncio.wait_for(probe, timeout=5) == {
        "accelerator": "metal",
        "device_name": "Old GPU",
    }
    assert downloader._accelerator_info is None

    assert await downloader.get_accelerator_info() == {
        "accelerator": "cuda",
        "device_name": "New GPU",
    }
    assert calls == ["list", "list"]


@pytest.mark.asyncio
async def test_stale_version_probe_cannot_overwrite_new_runtime_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = _build_downloader(monkeypatch)
    downloader.target_dir = tmp_path / "install"
    downloader.__dict__["_download_controller"] = _FakeDownloadController()
    started = threading.Event()
    release = threading.Event()
    calls: list[list[str]] = []

    def changing_version(
        command: list[str],
        **_kwargs: Any,
    ) -> subprocess.CompletedProcess:
        calls.append(command)
        if len(calls) == 1:
            started.set()
            assert release.wait(timeout=5)
            version = "8514"
        else:
            version = "9000"
        return subprocess.CompletedProcess(
            args=command,
            returncode=0,
            stdout="",
            stderr=f"version: {version} (deadbeef)\n",
        )

    monkeypatch.setattr(
        downloader,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(downloader_module.subprocess, "run", changing_version)
    probe = asyncio.create_task(downloader.get_version())
    assert await asyncio.to_thread(started.wait, 5)

    downloader.start_download(
        base_url="https://example.com/releases",
        tag="b1234",
    )
    release.set()
    assert await asyncio.wait_for(probe, timeout=5) == "8514"
    assert downloader._version is None

    assert await downloader.get_version() == "9000"
    assert len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("gpu_acceleration", "projector", "gpu_layers", "projector_flag"),
    [
        (False, None, "0", None),
        (True, "mmproj.gguf", "auto", None),
        (False, "mmproj.gguf", "0", "--no-mmproj-offload"),
        (None, "mmproj.gguf", "auto", None),
    ],
)
async def test_create_server_process_builds_gpu_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    gpu_acceleration: bool | None,
    projector: str | None,
    gpu_layers: str,
    projector_flag: str | None,
) -> None:
    downloader = _build_downloader(monkeypatch)
    commands: list[list[str]] = []

    def fake_popen(command, **_kwargs):
        commands.append(list(command))
        return _FakeServerProcess()

    monkeypatch.setattr(downloader_module.subprocess, "Popen", fake_popen)
    await downloader._create_server_process(
        tmp_path / "demo.gguf",
        tmp_path / projector if projector else None,
        "demo-model",
        9001,
        4096,
        gpu_acceleration=gpu_acceleration,
    )

    command = commands[0]
    assert command[command.index("--gpu-layers") + 1] == gpu_layers
    if projector_flag is None:
        assert "--no-mmproj-offload" not in command
    else:
        assert projector_flag in command
    if projector is not None:
        assert command[command.index("--mmproj") + 1] == str(
            tmp_path / projector,
        )


@pytest.mark.asyncio
async def test_get_version_reads_stderr_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)
    calls: list[list[str]] = []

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
    # Status polling reuses the cached value instead of spawning the runtime.
    assert await downloader.get_version() == "8514"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_get_version_raises_when_command_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloader = _build_downloader(monkeypatch)
    attempts = 0

    def fake_run(
        command: list[str],
        **_kwargs: Any,
    ) -> subprocess.CompletedProcess:
        del _kwargs
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("boom")
        return subprocess.CompletedProcess(
            args=command,
            returncode=0,
            stdout="",
            stderr="version: 8514 (406f4e3f6)\n",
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

    with pytest.raises(RuntimeError, match="boom"):
        await downloader.get_version()
    assert await downloader.get_version() == "8514"
    assert attempts == 2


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
    downloader._accelerator_info = {
        "accelerator": "metal",
        "device_name": "Old GPU",
    }
    downloader._version = "8514"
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
    assert downloader._accelerator_info is None
    assert downloader._version is None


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
    start_calls: list[tuple[list[str], dict[str, object]]] = []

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
    assert start_calls == [
        (
            [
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
            ],
            {
                "stdout": downloader_module.asyncio.subprocess.PIPE,
                "stderr": downloader_module.asyncio.subprocess.STDOUT,
            },
        ),
    ]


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


@pytest.mark.parametrize(
    ("returncode", "stdout_bytes", "expected_parts", "unexpected_parts"),
    [
        (
            137,
            (
                "\n".join(f"line {index}" for index in range(1, 31))
                + "\nfatal: failed to load model: out of memory\n"
            ).encode("utf-8"),
            ("exit code 137", "fatal: failed to load model: out of memory"),
            ("line 1\n",),
        ),
        (
            2,
            ("x" * 10000 + "tail-marker\n").encode("utf-8"),
            ("exit code 2", "tail-marker"),
            ("x" * 9000,),
        ),
        (
            127,
            b"",
            ("exit code 127", "No server output was captured"),
            (),
        ),
        (
            1,
            None,
            ("exit code 1", "No server output was captured"),
            (),
        ),
    ],
    ids=["bounded_tail", "byte_limit", "empty_output", "no_stdout"],
)
async def test_early_exit_message_reports_process_output(
    monkeypatch,
    tmp_path,
    returncode: int,
    stdout_bytes: bytes | None,
    expected_parts: tuple[str, ...],
    unexpected_parts: tuple[str, ...],
) -> None:
    """Early server exit reports exit code and bounded current-process logs."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    process = _FakeServerProcess()
    process.returncode = returncode
    process.stdout = (
        io.BytesIO(stdout_bytes) if stdout_bytes is not None else None
    )

    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(backend, "_resolve_server_port", lambda _port: 9001)
    monkeypatch.setattr(downloader_module, "process_options", lambda: {})
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: process)

    with pytest.raises(RuntimeError) as excinfo:
        await backend.setup_server(model, "A")

    message = str(excinfo.value)
    for expected in expected_parts:
        assert expected in message
    for unexpected in unexpected_parts:
        assert unexpected not in message


async def test_repeated_equal_length_failure_still_reports_error(
    monkeypatch,
    tmp_path,
) -> None:
    """Repeated equal-length failures still report logs; empty runs do not."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "bad.gguf"
    model.write_bytes(b"NOT_A_GGUF")
    error_text = "error: failed to load model: invalid GGUF magic\n"
    runs = [
        (1, error_text.encode("utf-8"), error_text),
        (1, error_text.encode("utf-8"), error_text),
        (1, b"", None),
    ]
    run_index = 0

    def fake_popen(*_args, **_kwargs):
        nonlocal run_index
        code, output, log_overwrite = runs[run_index]
        run_index += 1
        if log_overwrite is not None:
            backend.server_log_path.write_text(log_overwrite, encoding="utf-8")
        process = _FakeServerProcess(pid=4320 + run_index)
        process.returncode = code
        process.stdout = io.BytesIO(output)
        return process

    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(backend, "_resolve_server_port", lambda _port: 9001)
    monkeypatch.setattr(downloader_module, "process_options", lambda: {})
    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    # First failure reports the error.
    with pytest.raises(RuntimeError) as first_exc:
        await backend.setup_server(model, "bad-model")
    assert "exit code 1" in str(first_exc.value)
    assert "invalid GGUF magic" in str(first_exc.value)

    # Second failure overwrites llama-server.log with the exact same length
    # and must still report the error instead of an empty log.
    with pytest.raises(RuntimeError) as second_exc:
        await backend.setup_server(model, "bad-model")
    assert "exit code 1" in str(second_exc.value)
    assert "invalid GGUF magic" in str(second_exc.value)

    # Third failure emits no output while the previous log file remains on
    # disk; it must not leak the previous run's error.
    with pytest.raises(RuntimeError) as third_exc:
        await backend.setup_server(model, "bad-model")
    assert "invalid GGUF magic" not in str(third_exc.value)
    assert "No server output was captured" in str(third_exc.value)


async def test_setup_validates_replacement_port_before_stopping_server(
    monkeypatch,
    tmp_path,
) -> None:
    """An unavailable target port must fail before stopping the live server."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    running = _FakeServerProcess(pid=4321)
    backend._server_process = running
    backend._server_port = 51000
    backend._server_model_name = "A"

    before_restart_calls: list[int] = []
    shutdown_calls: list[bool] = []

    async def fake_shutdown() -> None:
        shutdown_calls.append(True)

    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(
        backend,
        "_is_port_available",
        lambda port, *_a, **_k: port != 51001,
    )
    monkeypatch.setattr(backend, "shutdown_server", fake_shutdown)

    with pytest.raises(ValueError, match="unavailable: 51001"):
        await backend.setup_server(
            model,
            "B",
            port=51001,
            before_restart=before_restart_calls.append,
        )

    assert before_restart_calls == []
    assert shutdown_calls == []
    assert backend._server_process is running
    assert backend._server_port == 51000
    assert backend._server_model_name == "A"


async def test_setup_reuses_same_port_and_prevalidates_free_replacement_port(
    monkeypatch,
    tmp_path,
) -> None:
    """Same-port switch waits for shutdown; new free port validates once."""
    backend = _build_downloader(monkeypatch)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    first = _FakeServerProcess(pid=1001)
    backend._server_process = first
    backend._server_port = 51000
    backend._server_model_name = "A"

    events: list[str] = []
    created: list[_FakeServerProcess] = []
    next_pid = 2000

    def fake_resolve_port(requested_port: int | None) -> int:
        events.append(f"resolve:{requested_port}")
        assert requested_port is not None
        return requested_port

    async def fake_shutdown() -> None:
        events.append("shutdown")
        backend._reset_server_state()

    async def fake_create(**_kwargs):
        nonlocal next_pid
        next_pid += 1
        process = _FakeServerProcess(pid=next_pid)
        created.append(process)
        return process

    async def fake_ready() -> bool:
        return True

    monkeypatch.setattr(
        backend,
        "check_llamacpp_installation",
        lambda: (True, ""),
    )
    monkeypatch.setattr(backend, "_resolve_server_port", fake_resolve_port)
    monkeypatch.setattr(backend, "shutdown_server", fake_shutdown)
    monkeypatch.setattr(backend, "_create_server_process", fake_create)
    monkeypatch.setattr(backend, "server_ready", fake_ready)

    # Switching models on the same port must stop first, then resolve port.
    same_port_result = await backend.setup_server(
        model,
        "B",
        port=51000,
        before_restart=lambda pid: events.append(f"before_restart:{pid}"),
    )
    assert same_port_result.port == 51000
    assert events == ["before_restart:1001", "shutdown", "resolve:51000"]

    # Switching to a different free port validates once before stopping.
    events.clear()
    new_port_result = await backend.setup_server(
        model,
        "C",
        port=51002,
        before_restart=lambda pid: events.append(f"before_restart:{pid}"),
    )
    assert new_port_result.port == 51002
    assert events == ["resolve:51002", "before_restart:2001", "shutdown"]
    assert len(created) == 2
