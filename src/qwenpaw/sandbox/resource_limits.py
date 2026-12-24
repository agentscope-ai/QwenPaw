# -*- coding: utf-8 -*-
"""Kernel-enforced process and memory caps for the Linux backends.

``max_processes`` and ``max_memory_mb`` map to the cgroup v2 ``pids`` and
``memory`` controllers. A cgroup managed by systemd must not be edited
behind its back, so the sandboxed command is started inside a transient
systemd scope instead of a hand-made cgroup. ``systemd-run --scope`` joins
the scope and then ``exec``s the command, so the PID, process group, stdio
and exit status the backends rely on are unchanged.

Hosts without a usable systemd manager (most containers) or without a
delegated controller cannot apply the caps. A one-time probe reads the
limits back from the kernel, so a cap is only claimed as enforced when it
really was applied.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import signal
import subprocess
import sys
from functools import lru_cache
from typing import Dict, FrozenSet, List, Mapping, Optional, Tuple

from .config import SandboxConfig

logger = logging.getLogger(__name__)

_PROBE_TIMEOUT_SECONDS = 5
_PROBE_TASKS = 64
_PROBE_MEMORY_MB = 64
# Prints the caps of the cgroup the probe runs in, one per line.
_PROBE_SCRIPT = (
    "d=/sys/fs/cgroup$(sed -n 's/^0:://p' /proc/self/cgroup); "
    'for f in pids.max memory.max; do cat "$d/$f" || echo missing; done'
)

# systemd-run needs these to find the user manager. They are restored to
# the values the backend asked for before the command itself starts.
_BUS_VARS = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")

RESOURCE_LIMIT_HINT = (
    "Resource caps need cgroup v2 and a systemd manager that delegates "
    "the pids and memory controllers."
)
RESOURCE_LIMIT_HINTS = {
    "max_processes": RESOURCE_LIMIT_HINT,
    "max_memory_mb": RESOURCE_LIMIT_HINT,
}


def _scope_command() -> Optional[List[str]]:
    """Return the ``systemd-run`` prefix for this host, without caps."""
    systemd_run = shutil.which("systemd-run")
    if not systemd_run:
        return None
    version_output = subprocess.run(
        [systemd_run, "--version"],
        capture_output=True,
        text=True,
        timeout=_PROBE_TIMEOUT_SECONDS,
        check=True,
    ).stdout
    match = re.match(r"systemd (\d+)", version_output)
    version = int(match.group(1)) if match else 0

    manager = "--system" if os.geteuid() == 0 else "--user"
    command = [systemd_run, manager, "--scope", "--quiet", "--collect"]
    if version >= 246:
        # Stay under any limit already set on QwenPaw's own slice.
        command.append("--slice-inherit")
    if version >= 253:
        # Let the shell report an OOM-killed child, as older versions do.
        command += ["-p", "OOMPolicy=continue"]
    if version >= 254:
        # "$VAR" in the command belongs to the sandboxed shell.
        command.append("--expand-environment=no")
    return command


def _limit_properties(
    max_tasks: Optional[int],
    max_memory_mb: Optional[int],
) -> List[str]:
    properties: List[str] = []
    if max_tasks is not None:
        properties += ["-p", f"TasksMax={max_tasks}"]
    if max_memory_mb is not None:
        # Without the swap cap the command could spill past the limit.
        properties += [
            "-p",
            f"MemoryMax={max_memory_mb}M",
            "-p",
            "MemorySwapMax=0",
        ]
    return properties


@lru_cache(maxsize=1)
def _probe_scope() -> Tuple[Tuple[str, ...], FrozenSet[str]]:
    """Start one capped scope and read its limits back from the kernel.

    Returns:
        The ``systemd-run`` prefix and the config fields it can enforce.
    """
    unavailable: Tuple[Tuple[str, ...], FrozenSet[str]] = ((), frozenset())
    if sys.platform != "linux" or not os.path.exists(
        "/sys/fs/cgroup/cgroup.controllers",
    ):
        return unavailable
    try:
        command = _scope_command()
        if command is None:
            return unavailable
        result = subprocess.run(
            [
                *command,
                *_limit_properties(_PROBE_TASKS, _PROBE_MEMORY_MB),
                "--",
                "/bin/sh",
                "-c",
                _PROBE_SCRIPT,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("systemd scope probe failed: %s", exc)
        return unavailable

    applied = result.stdout.split()
    if result.returncode != 0 or len(applied) != 2:
        logger.debug("systemd scope probe failed: %s", result.stderr.strip())
        return unavailable
    fields = set()
    if applied[0] == str(_PROBE_TASKS):
        fields.add("max_processes")
    if applied[1] == str(_PROBE_MEMORY_MB * 1024 * 1024):
        fields.add("max_memory_mb")
    return tuple(command), frozenset(fields)


def enforced_limit_fields(config: SandboxConfig) -> FrozenSet[str]:
    """Return the resource caps in *config* that this host can enforce.

    The host is only probed when a cap is requested.
    """
    requested = {
        name
        for name in ("max_processes", "max_memory_mb")
        if getattr(config, name) is not None
    }
    if not requested:
        return frozenset()
    return _probe_scope()[1] & requested


def apply_resource_limits(
    config: SandboxConfig,
    command: List[str],
    env: Mapping[str, str],
    *,
    helper_processes: int = 0,
) -> Tuple[List[str], Dict[str, str]]:
    """Wrap *command* so the kernel applies the caps in *config*.

    Args:
        config: Sandbox configuration.
        command: Backend command line.
        env: Environment the backend wants for *command*.
        helper_processes: Processes the backend itself keeps alive in the
            scope. They are added to ``max_processes`` so the cap counts
            only the sandboxed command.

    Returns:
        The command line and environment to start. Both are unchanged when
        no enforceable cap is requested.
    """
    fields = enforced_limit_fields(config)
    launch_env = dict(env)
    if not fields:
        return command, launch_env

    max_tasks = None
    if "max_processes" in fields and config.max_processes is not None:
        max_tasks = config.max_processes + helper_processes
    max_memory_mb = config.max_memory_mb if "max_memory_mb" in fields else None

    unset: List[str] = []
    assign: List[str] = []
    for name in _BUS_VARS:
        host_value = os.environ.get(name)
        if host_value is None or env.get(name) == host_value:
            continue
        launch_env[name] = host_value
        if name in env:
            assign.append(f"{name}={env[name]}")
        else:
            unset += ["-u", name]
    if unset or assign:
        command = ["/usr/bin/env", *unset, *assign, *command]

    return [
        *_probe_scope()[0],
        *_limit_properties(max_tasks, max_memory_mb),
        "--",
        *command,
    ], launch_env


def explain_memory_kill(
    config: SandboxConfig,
    returncode: Optional[int],
    stderr: str,
) -> str:
    """Add a note to *stderr* when the memory cap may have killed a command.

    The kernel only sends SIGKILL, so without the note the agent sees an
    unexplained exit status and is likely to retry the same command.
    """
    if returncode not in (-signal.SIGKILL, 128 + signal.SIGKILL):
        return stderr
    if "max_memory_mb" not in enforced_limit_fields(config):
        return stderr
    note = (
        "Command was killed; it may have exceeded the sandbox memory limit "
        f"(max_memory_mb={config.max_memory_mb})."
    )
    return f"{stderr.rstrip()}\n{note}".lstrip()
