# -*- coding: utf-8 -*-
"""System OpenSSH tunnels from this QwenPaw service to a remote loopback port.

The tunnel runs as the operating-system account of this service and uses its
OpenSSH configuration, keys, agent and known hosts. Both ends are pinned to
loopback: the local listener binds 127.0.0.1 and the remote target is the
remote host's 127.0.0.1.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shlex
import socket
from collections import deque
from pathlib import Path

SSH_COMMAND_ENV = "QWENPAW_SSH_COMMAND"
_HOST_RE = re.compile(r"^[A-Za-z0-9_.@\[\]:%-]{1,255}$")
_START_TIMEOUT_SECONDS = 20.0


class TunnelError(Exception):
    """SSH could not provide the forward; ``code`` is stable for the UI."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def validate_host(host: str) -> str:
    """Accept SSH host aliases, ``user@host`` and IP literals only."""
    host = (host or "").strip()
    if not host or host.startswith("-") or not _HOST_RE.fullmatch(host):
        raise ValueError("Invalid SSH host")
    return host


def validate_port(port: int) -> int:
    """Reject anything outside the TCP port range."""
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("Invalid port")
    return port


def ssh_command() -> list[str]:
    """The OpenSSH client argv prefix, overridable like ``GIT_SSH_COMMAND``."""
    configured = os.environ.get(SSH_COMMAND_ENV, "").strip()
    if not configured:
        return ["ssh"]
    return shlex.split(configured, posix=os.name != "nt")


def _config_path(command: list[str]) -> Path:
    for index, arg in enumerate(command):
        if arg == "-F" and index + 1 < len(command):
            return Path(command[index + 1]).expanduser()
        if arg.startswith("-F") and len(arg) > 2:
            return Path(arg[2:]).expanduser()
    return Path("~/.ssh/config").expanduser()


def list_ssh_hosts() -> list[str]:
    """Concrete ``Host`` aliases from the client config (never key files)."""
    path = _config_path(ssh_command())
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    hosts: list[str] = []
    for line in lines:
        parts = line.strip().split()
        if len(parts) < 2 or parts[0].lower() != "host":
            continue
        for alias in parts[1:]:
            if any(ch in alias for ch in "*?!") or alias in hosts:
                continue
            with contextlib.suppress(ValueError):
                hosts.append(validate_host(alias))
    return hosts


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _classify(stderr: str) -> TunnelError:
    text = stderr.strip()
    last = text.splitlines()[-1] if text else ""
    lowered = text.lower()
    if "host key verification failed" in lowered or (
        "host key" in lowered and "changed" in lowered
    ):
        return TunnelError("ssh_host_key", last or "Host key verification")
    if "permission denied" in lowered:
        return TunnelError("ssh_auth", last)
    if "could not resolve hostname" in lowered:
        return TunnelError("ssh_resolve", last)
    if "connection refused" in lowered or "timed out" in lowered:
        return TunnelError("ssh_unreachable", last)
    if "forwarding" in lowered or "administratively prohibited" in lowered:
        return TunnelError("ssh_forward", last)
    return TunnelError("ssh_failed", last or "SSH exited")


class SshTunnel:
    """One ``ssh -N -L`` process owned by this service."""

    def __init__(self, host: str, remote_port: int) -> None:
        self.host = validate_host(host)
        self.remote_port = validate_port(remote_port)
        self.local_port: int | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._stderr: deque[str] = deque(maxlen=20)
        self._drain: asyncio.Task | None = None

    @property
    def alive(self) -> bool:
        return self._process is not None and self._process.returncode is None

    def argv(self, local_port: int) -> list[str]:
        forward = f"127.0.0.1:{local_port}:127.0.0.1:{self.remote_port}"
        return [
            *ssh_command(),
            "-N",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ExitOnForwardFailure=yes",
            "-o",
            "ServerAliveInterval=15",
            "-o",
            "ServerAliveCountMax=3",
            "-L",
            forward,
            "--",
            self.host,
        ]

    async def start(self, timeout: float = _START_TIMEOUT_SECONDS) -> None:
        """Start SSH and wait until the local forward accepts connections."""
        await self.stop()
        port = _free_loopback_port()
        try:
            process = await asyncio.create_subprocess_exec(
                *self.argv(port),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise TunnelError(
                "ssh_missing",
                "OpenSSH client was not found on this service host",
            ) from exc
        self._process = process
        self._stderr.clear()
        self._drain = asyncio.create_task(self._read_stderr(process))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if process.returncode is not None:
                break
            try:
                _reader, writer = await asyncio.wait_for(
                    asyncio.open_connection("127.0.0.1", port),
                    timeout=1,
                )
            except (OSError, asyncio.TimeoutError):
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(process.wait(), timeout=0.2)
                continue
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
            self.local_port = port
            return
        if process.returncode is None:
            await self.stop()
            raise TunnelError("ssh_timeout", "SSH did not open the forward")
        if self._drain is not None:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._drain, timeout=2)
        self._process = None
        raise _classify("\n".join(self._stderr))

    async def _read_stderr(self, process: asyncio.subprocess.Process) -> None:
        if process.stderr is None:
            return
        while line := await process.stderr.readline():
            self._stderr.append(line.decode(errors="replace").rstrip())

    async def stop(self) -> None:
        """Terminate the SSH process started by this tunnel, if any."""
        process, self._process = self._process, None
        self.local_port = None
        if process is None or process.returncode is not None:
            return
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
