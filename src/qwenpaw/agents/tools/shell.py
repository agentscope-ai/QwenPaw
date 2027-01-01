# -*- coding: utf-8 -*-
# flake8: noqa: E501
# pylint: disable=line-too-long
"""The shell command tool."""

import asyncio
import locale
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, replace
from functools import wraps
from pathlib import Path
from typing import Any, BinaryIO, Optional

from agentscope.message import TextBlock, ToolResultState
from agentscope.tool import ToolChunk

from ...config.context import (
    get_all_project_dir_paths,
    get_current_shell_command_executable,
    get_current_shell_command_timeout,
    get_tool_base_dir,
)
from ...runtime.tool_registry import tool_descriptor
from ...sandbox import ExecutionResult
from ...sandbox.config import SandboxConfig
from ...utils.io_utils import run_async_to_completion, run_sync_io
from ...utils.shell_resources import (
    SHELL_GUARD,
    ShellGuard,
    watch_shell_process,
    watch_shell_process_async,
)
from ...utils.shell_normalization import (
    normalize_posix_line_continuations,
    shell_execution_path,
)

_logger = logging.getLogger(__name__)

_SHELL_OUTPUT_MAX_BYTES = 1024 * 1024
_SHELL_OUTPUT_DRAIN_GRACE_SECS = 10.0
_WINDOWS_PROCESS_REAP_SECS = 0.5
_WINDOWS_PROCESS_KILL_REAP_SECS = 5.0

# Maximum combined disk usage for stdout + stderr temp files (default 10 MB).
# When exceeded during the poll loop the process tree is killed.
# Configurable via environment variable QWENPAW_SHELL_MAX_OUTPUT_BYTES.
_SHELL_MAX_DISK_BYTES: int = int(
    os.environ.get("QWENPAW_SHELL_MAX_OUTPUT_BYTES", 10 * 1024 * 1024),
)
# Completion-time read budget for output snapshots: read the whole
# post-capture snapshot (the temp files are bounded by the disk cap — the
# process tree is killed past it) and apply the character-level truncation
# policy at format time. The separate 1 MiB ``_SHELL_OUTPUT_MAX_BYTES``
# stays the in-memory drain bound for timeout/cancel paths.
_SHELL_SNAPSHOT_READ_BYTES = _SHELL_MAX_DISK_BYTES


def _with_shell_guard(function):
    """Apply opt-in resource protection without changing the tool schema."""

    @wraps(function)
    async def guarded(*args, **kwargs):
        try:
            guard = await ShellGuard.from_environment(
                _SHELL_MAX_DISK_BYTES,
            )
        except ValueError as error:
            return ToolChunk(
                is_last=True,
                state=ToolResultState.ERROR,
                content=[TextBlock(type="text", text=str(error))],
            )
        except RuntimeError as error:
            _logger.warning("%s", error)
            return await function(*args, **kwargs)
        if guard is None:
            return await function(*args, **kwargs)
        token = SHELL_GUARD.set(guard)
        completed = False
        try:
            result = await function(*args, **kwargs)
            completed = True
        finally:
            SHELL_GUARD.reset(token)
            await asyncio.to_thread(guard.close, not completed)
            if guard.warning:
                _logger.warning("%s", guard.warning)
        if guard.failure:
            result.state = ToolResultState.ERROR
            result.content.append(
                TextBlock(
                    type="text",
                    text=f"[resource protection] {guard.failure}",
                ),
            )
        return result

    return guarded


# ─── Windows Job Object helpers ──────────────────────────────────────────
# A Job Object ensures that ALL descendants (even those that break the PID
# tree via CREATE_NEW_PROCESS_GROUP or CREATE_BREAKAWAY_FROM_JOB) are killed
# reliably on timeout/cancel via TerminateJobObject.


def _create_job_object_win32():
    """Create a Windows Job Object for child process containment.

    Returns the job handle, or None on failure (graceful degradation).
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        import ctypes.wintypes

        kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
        h_job = kernel32.CreateJobObjectW(None, None)
        if not h_job:
            return None

        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.wintypes.DWORD),
                ("SchedulingClass", ctypes.wintypes.DWORD),
            ]

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0x2000
        # JobObjectExtendedLimitInformation = 9
        ok = kernel32.SetInformationJobObject(
            h_job,
            9,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            kernel32.CloseHandle(h_job)
            return None
        return h_job
    except Exception as e:
        _logger.debug(
            "Job object creation failed (degrading gracefully): %s",
            e,
        )
        return None


def _assign_process_to_job_win32(job_handle, proc_handle) -> bool:
    """Assign a process to an existing job object. Returns True on success."""
    if job_handle is None:
        return False
    try:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
        return bool(kernel32.AssignProcessToJobObject(job_handle, proc_handle))
    except Exception:
        return False


def _terminate_job_win32(job_handle) -> None:
    """Terminate all processes in the job object."""
    if job_handle is None:
        return
    try:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
        kernel32.TerminateJobObject(job_handle, 1)
    except Exception as e:
        _logger.warning("TerminateJobObject failed: %s", e)


def _close_job_handle_win32(job_handle) -> None:
    """Close the job object handle (if KILL_ON_JOB_CLOSE is set, this
    also terminates all remaining members)."""
    if job_handle is None:
        return
    try:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
        kernel32.CloseHandle(job_handle)
    except Exception:
        pass


def _get_process_handle_from_popen(proc: subprocess.Popen):
    """Extract the native Windows process handle from a Popen object."""
    if sys.platform != "win32":
        return None
    # CPython exposes _handle on Windows Popen objects
    return getattr(proc, "_handle", None)


def _kill_process_tree_win32(pid: int) -> None:
    """Kill a process and all its descendants on Windows via taskkill.

    Uses ``taskkill /F /T`` which forcefully terminates the entire process
    tree, including grandchild processes that ``Popen.kill()`` would miss.
    Logs failures instead of silently swallowing them.
    """
    try:
        result = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=10,
            check=False,
        )
        if result.returncode != 0:
            stderr_text = result.stderr.decode(
                "utf-8",
                errors="replace",
            ).strip()
            _logger.debug(
                "taskkill /F /T /PID %d returned %d: %s",
                pid,
                result.returncode,
                stderr_text,
            )
    except subprocess.TimeoutExpired:
        _logger.warning("taskkill /F /T /PID %d timed out", pid)
    except OSError as e:
        _logger.warning("taskkill /F /T /PID %d failed: %s", pid, e)


def _windows_shell_creationflags() -> int:
    """Return Windows flags that isolate shell commands from the host."""
    return getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
        subprocess,
        "CREATE_NO_WINDOW",
        0,
    )


def _collapse_embedded_newlines(
    cmd: str,
    shell_executable: str | None = None,
) -> str:
    r"""Normalize embedded newlines for the configured shell.

    Unix-like shells natively assign meaning to newlines in command lists,
    control structures, comments, and heredocs.  Rewriting those newlines
    changes the program, so ordinary newlines are preserved. POSIX
    backslash-newline continuations are removed using the same normalization
    as the security checks.

    On Windows, PowerShell also supports multiline scripts and keeps the
    original command.  ``cmd.exe`` (and unknown cmd-like shells) can truncate
    at embedded line breaks, so that path retains the existing CRLF/LF
    normalization behavior.
    """
    if "\n" not in cmd:
        return cmd
    if sys.platform != "win32":
        return normalize_posix_line_continuations(cmd)
    if shell_executable and _is_powershell(shell_executable):
        return cmd
    return cmd.replace("\r\n", " ").replace("\n", " ")


def _sanitize_win_cmd(cmd: str) -> str:
    """Fix common LLM escaping artefacts for Windows ``cmd.exe``.

    LLMs sometimes produce commands with backslash-escaped double quotes
    (``\\"``) — valid in bash/JSON but meaningless to ``cmd.exe``.  When
    *every* double-quote in the command is preceded by a backslash, it is
    almost certainly a double-escape artefact, so we strip them.
    """
    if '\\"' in cmd and '"' not in cmd.replace('\\"', ""):
        return cmd.replace('\\"', '"')
    return cmd


def _list_user_python_dirs(local_apps: str) -> list[str]:
    """Return per-user Python version/Scripts directories (Windows)."""
    if not local_apps:
        return []
    python_base = os.path.join(local_apps, "Programs", "Python")
    if not os.path.isdir(python_base):
        return []
    dirs: list[str] = []
    try:
        entries = sorted(os.listdir(python_base))
    except OSError:
        return []
    for entry in entries:
        ver_dir = os.path.join(python_base, entry)
        if not os.path.isdir(ver_dir):
            continue
        dirs.append(ver_dir)
        scripts_dir = os.path.join(ver_dir, "Scripts")
        if os.path.isdir(scripts_dir):
            dirs.append(scripts_dir)
    return dirs


def _ensure_user_bins_on_path(
    env: dict[str, str],
    user_home: str | None = None,
) -> dict[str, str]:
    """Prepend standard user-level bin directories onto ``env["PATH"]``.

    When QwenPaw runs under a service manager (systemd, Launchd, Docker with
    a stripped ``PATH``), the inherited ``PATH`` often omits the directories
    where single-user toolchains install their CLIs:

    * ``~/.local/bin`` on Unix — the standard location for user-installed
      binaries (``gh``, ``cmake``, ``lark-cli``, etc.).
    * ``%LOCALAPPDATA%\\Programs\\Python\\<version>\\Scripts`` on Windows —
      where per-user Python installs place their ``Scripts`` directory.
    * ``~/.local/share/fnm`` and ``~/.nvm`` on Unix — base directories used
      by the most common single-user Node.js managers. These are added so
      their shims (which resolve to real binaries at runtime) are
      discoverable without changing the Python venv.

    Only directories that *exist* on disk are added, and duplicates against
    the existing ``PATH`` are skipped.  This keeps daemon subprocesses
    consistent with what a logged-in user would see, while leaving the
    already-configured ``python_bin_dir`` and existing ``PATH`` entries
    untouched.
    """
    home = user_home if user_home is not None else str(Path.home())
    candidate_dirs: list[str] = []
    existing_path = env.get("PATH", "")
    existing_lower = (
        {os.path.normpath(p).lower() for p in existing_path.split(os.pathsep)}
        if existing_path
        else set()
    )

    if sys.platform != "win32":
        candidate_dirs.extend(
            [
                os.path.join(home, ".local", "bin"),
                os.path.join(home, ".local", "share", "fnm"),
                os.path.join(home, ".nvm"),
            ],
        )
    else:
        local_apps = env.get("LOCALAPPDATA") or ""
        candidate_dirs.extend(_list_user_python_dirs(local_apps))

    additions: list[str] = []
    for d in candidate_dirs:
        if not d:
            continue
        d = os.path.normpath(d)
        if d.lower() in existing_lower:
            continue
        if not os.path.isdir(d):
            continue
        additions.append(d)

    if not additions:
        return env

    # Keep existing PATH casing intact; just prepend new user-bin dirs.
    existing_first: list[str] = (
        existing_path.split(os.pathsep) if existing_path else []
    )
    env["PATH"] = os.pathsep.join(additions + existing_first)
    return env


def _read_output_snapshot(
    output_file: BinaryIO,
    max_bytes: int = _SHELL_OUTPUT_MAX_BYTES,
) -> str:
    """Read one fixed, bounded snapshot from a temporary output file."""
    try:
        snapshot_size = os.fstat(output_file.fileno()).st_size
        capture_limit = max(0, max_bytes)
        capture_size = min(snapshot_size, capture_limit)
        output_file.seek(0)
        data = output_file.read(capture_size)
    except OSError:
        return ""

    text = smart_decode(data)
    if snapshot_size > len(data):
        notice = (
            f"⚠️ Output truncated: captured the first {len(data)} bytes "
            f"from a {snapshot_size}-byte snapshot "
            f"(limit: {capture_limit} bytes)."
        )
        return f"{text}\n{notice}" if text else notice
    return text


def _read_temp_file(
    path: str,
    max_bytes: int = _SHELL_OUTPUT_MAX_BYTES,
) -> str:
    """Read one fixed, bounded snapshot from a temporary output path."""
    try:
        with open(path, "rb") as output_file:
            return _read_output_snapshot(output_file, max_bytes)
    except OSError:
        return ""


def _open_temp_output(prefix: str) -> tuple[BinaryIO, str]:
    """Create a temporary output file without leaking its raw descriptor."""
    fd, path = tempfile.mkstemp(prefix=prefix)
    try:
        return os.fdopen(fd, "wb"), path
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(path)
        except OSError:
            pass
        raise


@dataclass
class _PosixTempOutputs:
    """POSIX temporary output resources managed in a worker thread."""

    stdout_file: BinaryIO | None = None
    stderr_file: BinaryIO | None = None
    stdout_path: str | None = None
    stderr_path: str | None = None
    merged: bool = False

    @classmethod
    def create(cls, separate_stderr: bool = True) -> "_PosixTempOutputs":
        outputs = cls()
        try:
            if separate_stderr:
                outputs.stdout_file, outputs.stdout_path = _open_temp_output(
                    "qwenpaw_out_",
                )
                outputs.stderr_file, outputs.stderr_path = _open_temp_output(
                    "qwenpaw_err_",
                )
            else:
                # Rec 2b merged capture: one shared open file description —
                # the child's fd 1 and fd 2 point at the same offset, so
                # writes interleave in arrival order and the tuple's stdout
                # carries the faithful ordering. Still a regular file, so
                # the no-pipe-inheritance design survives.
                (
                    outputs.stdout_file,
                    outputs.stdout_path,
                ) = _open_temp_output("qwenpaw_all_")
                outputs.stderr_file = outputs.stdout_file
                outputs.stderr_path = outputs.stdout_path
                outputs.merged = True
            return outputs
        except BaseException:
            outputs.cleanup()
            raise

    def close_writers(self) -> None:
        """Close parent writer copies after the shell inherits them."""
        for attr in ("stdout_file", "stderr_file"):
            output_file = getattr(self, attr)
            if output_file is not None:
                try:
                    output_file.close()
                except OSError:
                    pass
                setattr(self, attr, None)

    def read_snapshot(
        self,
        max_bytes: int = _SHELL_OUTPUT_MAX_BYTES,
    ) -> tuple[str, str]:
        """Read bounded stdout and stderr snapshots."""
        stdout = (
            _read_temp_file(self.stdout_path, max_bytes)
            if self.stdout_path is not None
            else ""
        )
        stderr = (
            _read_temp_file(self.stderr_path, max_bytes)
            if self.stderr_path is not None
            and self.stderr_path != self.stdout_path
            else ""
        )
        return stdout, stderr

    def cleanup(self) -> None:
        """Close writers and unlink both temporary paths."""
        self.close_writers()
        for attr in ("stdout_path", "stderr_path"):
            path = getattr(self, attr)
            if path is not None:
                try:
                    os.unlink(path)
                except OSError:
                    pass
                setattr(self, attr, None)


def _open_windows_temp_output(prefix: str) -> tuple[Any, BinaryIO]:
    """Create Windows output handles that delete after the last close.

    The writer is inherited by the shell and possibly its background
    descendants.  Opening both handles with ``O_TEMPORARY`` gives them delete
    sharing and marks the file for automatic deletion when the final inherited
    handle closes.  The separate reader has its own file position, so reading
    captured output cannot disturb a descendant that still holds the writer.

    We avoid ``NamedTemporaryFile(delete=True)`` because on Python < 3.12 its
    ``close()`` calls ``os.unlink()`` which removes the directory entry even
    while inherited handles keep the file alive — breaking the delete-on-close
    contract we rely on.
    """
    # Create the temp file path without auto-delete; we rely solely on
    # O_TEMPORARY (FILE_FLAG_DELETE_ON_CLOSE) for cleanup.
    fd, name = tempfile.mkstemp(prefix=prefix)
    os.close(fd)
    writer = None
    writer_fd: int | None = None
    reader_fd: int | None = None
    try:
        w_flags = (
            os.O_RDWR
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_TEMPORARY", 0)
        )
        writer_fd = os.open(name, w_flags)
        writer = os.fdopen(writer_fd, "w+b")
        writer_fd = None

        r_flags = (
            os.O_RDONLY
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_TEMPORARY", 0)
        )
        reader_fd = os.open(name, r_flags)
        reader = os.fdopen(reader_fd, "rb")
        reader_fd = None
        return writer, reader
    except BaseException:
        if reader_fd is not None:
            try:
                os.close(reader_fd)
            except OSError:
                pass
        if writer_fd is not None:
            try:
                os.close(writer_fd)
            except OSError:
                pass
        if writer is not None:
            try:
                writer.close()
            except OSError:
                pass
        try:
            os.unlink(name)
        except OSError:
            pass
        raise


def _read_temp_output(
    output_file: BinaryIO,
    max_bytes: int = _SHELL_OUTPUT_MAX_BYTES,
) -> str:
    """Read a bounded snapshot from an independent Windows handle."""
    return _read_output_snapshot(output_file, max_bytes)


def _consume_background_task(task: asyncio.Task[Any]) -> None:
    """Consume a detached task result so late I/O errors are not reported."""
    try:
        task.result()
    except BaseException:
        pass


async def _drain_output_snapshot(
    snapshot_task: asyncio.Task[tuple[str, str]],
) -> tuple[str, str]:
    """Wait briefly for bounded snapshot I/O after timeout or cancellation."""
    try:
        return await asyncio.wait_for(
            asyncio.shield(snapshot_task),
            timeout=_SHELL_OUTPUT_DRAIN_GRACE_SECS,
        )
    except asyncio.TimeoutError:
        snapshot_task.add_done_callback(_consume_background_task)
        notice = (
            "⚠️ Output collection omitted: snapshot I/O did not finish "
            f"within {_SHELL_OUTPUT_DRAIN_GRACE_SECS:g} seconds."
        )
        return "", notice
    except asyncio.CancelledError:
        snapshot_task.add_done_callback(_consume_background_task)
        raise


def _shell_basename(executable: str) -> str:
    """Extract lowercase basename from a path using both / and \\ separators."""
    return executable.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _is_powershell(executable: str) -> bool:
    """Check if the given executable path is a PowerShell variant."""
    return _shell_basename(executable) in (
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
    )


def _is_cmd(executable: str) -> bool:
    """Check if the given executable path is cmd.exe."""
    return _shell_basename(executable) in ("cmd", "cmd.exe")


_PS_CMD_RE = re.compile(
    r"^(powershell(?:\.exe)?|pwsh(?:\.exe)?)"
    r"((?:\s+-(?:NoProfile|NonInteractive|NoLogo))*)"
    r"(?:\s+-ExecutionPolicy\s+\S+)?"
    r"\s+-Command\s+",
    re.IGNORECASE,
)


def _extract_powershell_command(cmd: str) -> tuple[str | None, str]:
    """Detect ``powershell -Command <body>`` and return (exe, inner_body).

    When *cmd* starts with a PowerShell invocation followed by ``-Command``,
    extract the executable name and the inner command body (with a single
    layer of surrounding double-quotes removed if present).

    Returns ``(None, cmd)`` unchanged when no PowerShell prefix is found.
    """
    m = _PS_CMD_RE.match(cmd)
    if not m:
        return None, cmd
    ps_exe = m.group(1)
    inner = cmd[m.end() :]
    if len(inner) >= 2 and inner[0] == '"' and inner[-1] == '"':
        inner = inner[1:-1]
    return ps_exe, inner


def _check_output_disk_size(
    stdout_path: str | None,
    stderr_path: str | None,
    stdout_reader: BinaryIO | None,
    stderr_reader: BinaryIO | None,
) -> int:
    """Return combined byte size of stdout + stderr temp output on disk.

    Uses fstat on readers (Windows) or stat on paths (POSIX) to avoid
    opening new file descriptors.
    """
    total = 0
    if stdout_reader is not None:
        try:
            total += os.fstat(stdout_reader.fileno()).st_size
        except OSError:
            pass
    elif stdout_path is not None:
        try:
            total += os.stat(stdout_path).st_size
        except OSError:
            pass
    if stderr_reader is not None:
        try:
            total += os.fstat(stderr_reader.fileno()).st_size
        except OSError:
            pass
    elif stderr_path is not None and stderr_path != stdout_path:
        try:
            total += os.stat(stderr_path).st_size
        except OSError:
            pass
    return total


# pylint: disable=too-many-branches, too-many-statements, too-many-locals
def _execute_subprocess_sync(
    cmd: str,
    cwd: str,
    timeout: float | None,
    env: dict | None = None,
    shell_executable: str | None = None,
    stop_event: threading.Event | None = None,
) -> tuple[int, str, str]:
    """Execute subprocess synchronously in a thread.

    This function runs in a separate thread to avoid Windows asyncio
    subprocess limitations.

    stdout/stderr are redirected to temporary files instead of pipes.
    On Windows, child processes inherit pipe handles and keep them open
    even after the parent exits, which causes ``communicate()`` to block
    until *all* holders close (e.g. a Chrome process launched via
    ``Start-Process``).  With temp-file redirection, ``proc.wait()``
    only waits for the direct child (``cmd.exe``) to exit, so commands
    that spawn background processes return immediately.

    When *stop_event* is set (bridged from ``cancel_event`` / kill
    deadline), the process tree is killed via
    :func:`_kill_process_tree_win32` so host cancel is not ignored.

    When *timeout* is ``None``, only *stop_event* or natural process exit
    ends the wait — used under ``ToolCallContext`` so ``extend_kill`` /
    ``no_deadline`` can update lifetime without a frozen sync ceiling.

    .. note::

       Callers must pre-process *cmd* through
       :func:`_collapse_embedded_newlines` before passing it here.
       ``execute_shell_command`` already does this.

    Args:
        cmd (`str`):
            The shell command to execute. PowerShell commands may contain
            embedded newlines; other Windows shell commands are normalized
            by the caller as described above.
        cwd (`str`):
            The working directory for the command execution.
        timeout (`float | None`):
            Hard wall-clock limit, or ``None`` to wait until stop/exit.
        env (`dict | None`):
            Environment variables for the subprocess.
        shell_executable (`str | None`):
            Path to the shell executable. When ``None``, defaults to
            ``cmd.exe``.
        stop_event (`threading.Event | None`):
            Optional cooperative stop signal from the asyncio side.

    Returns:
        `tuple[int, str, str]`:
            A tuple containing the return code, standard output, and
            standard error of the executed command. If timeout occurs, the
            return code will be -1 and stderr will contain timeout information.
    """
    stdout_path: str | None = None
    stderr_path: str | None = None
    stdout_file = None
    stderr_file = None
    stdout_reader = None
    stderr_reader = None
    proc: subprocess.Popen | None = None
    job_handle = None
    guard = None

    try:
        if shell_executable and _is_powershell(shell_executable):
            # Strip redundant powershell/pwsh -Command wrapper that the
            # LLM may emit even though the shell is already PowerShell.
            _, cmd = _extract_powershell_command(cmd)
            wrapped = [
                shell_executable,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                cmd,
            ]
        elif not shell_executable or _is_cmd(shell_executable):
            cmd = _sanitize_win_cmd(cmd)
            shell_name = shell_executable or "cmd"
            wrapped = f'{shell_name} /D /S /C "{cmd}"'
        else:
            # POSIX-like shell on Windows (e.g. Git Bash, MSYS2)
            wrapped = [shell_executable, "-c", cmd]

        if sys.platform == "win32":
            stdout_file, stdout_reader = _open_windows_temp_output(
                "qwenpaw_out_",
            )
            stderr_file, stderr_reader = _open_windows_temp_output(
                "qwenpaw_err_",
            )
        else:
            stdout_file, stdout_path = _open_temp_output("qwenpaw_out_")
            stderr_file, stderr_path = _open_temp_output("qwenpaw_err_")

        proc = subprocess.Popen(  # pylint: disable=consider-using-with
            wrapped,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=stdout_file,
            stderr=stderr_file,
            text=False,
            cwd=cwd,
            env=env,
            creationflags=_windows_shell_creationflags(),
        )

        guard = watch_shell_process(
            proc.pid,
            lambda: _check_output_disk_size(
                stdout_path,
                stderr_path,
                stdout_reader,
                stderr_reader,
            ),
        )

        # Assign to a Job Object for reliable tree kill (Windows only).
        # Degradation: if this fails, taskkill is still used as fallback.
        if sys.platform == "win32":
            job_handle = _create_job_object_win32()
            proc_handle = _get_process_handle_from_popen(proc)
            if job_handle and proc_handle:
                _assign_process_to_job_win32(job_handle, proc_handle)

        # Parent copies are no longer needed — the child inherited its own
        # handles via CreateProcess.  Closing here avoids holding the files
        # open longer than necessary.
        stdout_file.close()
        stdout_file = None
        stderr_file.close()
        stderr_file = None

        timed_out = False
        stopped = False
        output_exceeded = False
        deadline = (
            None if timeout is None else time.monotonic() + max(0.0, timeout)
        )
        poll_secs = 0.2
        # Check disk size every ~1s (every 5 poll iterations)
        disk_check_counter = 0
        while True:
            if stop_event is not None and stop_event.is_set():
                stopped = True
                break
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                wait_for = min(poll_secs, remaining)
            else:
                wait_for = poll_secs
            try:
                proc.wait(timeout=wait_for)
                break
            except subprocess.TimeoutExpired:
                pass

            # Periodic disk usage check for output temp files
            disk_check_counter += 1
            if disk_check_counter >= 5:
                disk_check_counter = 0
                disk_size = _check_output_disk_size(
                    stdout_path,
                    stderr_path,
                    stdout_reader,
                    stderr_reader,
                )
                if disk_size > _SHELL_MAX_DISK_BYTES:
                    _logger.warning(
                        "Shell output exceeded disk cap (%d > %d bytes), "
                        "killing process tree (pid=%d)",
                        disk_size,
                        _SHELL_MAX_DISK_BYTES,
                        proc.pid,
                    )
                    output_exceeded = True
                    break

        if timed_out or stopped or output_exceeded:
            # Prefer job object termination (kills all descendants)
            if job_handle:
                _terminate_job_win32(job_handle)
            _kill_process_tree_win32(proc.pid)
            try:
                proc.wait(timeout=_WINDOWS_PROCESS_REAP_SECS)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    # Bounded: a child stuck in uninterruptible kernel
                    # I/O must cost a leaked handle, not a worker thread
                    # parked forever.
                    proc.wait(timeout=_WINDOWS_PROCESS_KILL_REAP_SECS)
                except (OSError, subprocess.TimeoutExpired):
                    pass

        if stdout_reader is not None and stderr_reader is not None:
            stdout_str = _read_temp_output(
                stdout_reader,
                _SHELL_SNAPSHOT_READ_BYTES,
            )
            stderr_str = _read_temp_output(
                stderr_reader,
                _SHELL_SNAPSHOT_READ_BYTES,
            )
        else:
            stdout_str = _read_temp_file(
                stdout_path,
                _SHELL_SNAPSHOT_READ_BYTES,
            )
            stderr_str = _read_temp_file(
                stderr_path,
                _SHELL_SNAPSHOT_READ_BYTES,
            )

        if stopped:
            # Async side replaces with cancel/timeout stderr via cancel_reason.
            return -1, stdout_str, stderr_str
        if output_exceeded:
            cap_msg = (
                f"Command output exceeded the disk cap of "
                f"{_SHELL_MAX_DISK_BYTES} bytes and was terminated."
            )
            if stderr_str:
                stderr_str = f"{stderr_str}\n{cap_msg}"
            else:
                stderr_str = cap_msg
            return -1, stdout_str, stderr_str
        if timed_out:
            timeout_msg = (
                f"Command execution exceeded the timeout of {timeout} seconds."
            )
            if stderr_str:
                stderr_str = f"{stderr_str}\n{timeout_msg}"
            else:
                stderr_str = timeout_msg
            return -1, stdout_str, stderr_str

        returncode = proc.returncode if proc.returncode is not None else -1
        return returncode, stdout_str, stderr_str

    except Exception as e:
        # Kill child if it was spawned but an unexpected error occurred
        if proc is not None:
            try:
                if job_handle:
                    _terminate_job_win32(job_handle)
                _kill_process_tree_win32(proc.pid)
                proc.kill()
            except OSError:
                pass
        return -1, "", str(e)
    finally:
        if guard is not None:
            guard.close()
        _close_job_handle_win32(job_handle)
        for f in (
            stdout_file,
            stderr_file,
            stdout_reader,
            stderr_reader,
        ):
            if f is not None:
                try:
                    f.close()
                except OSError:
                    pass
        for path in (stdout_path, stderr_path):
            if path is not None:
                try:
                    os.unlink(path)
                except OSError as unlink_err:
                    _logger.warning(
                        "Failed to unlink temp file %s: %s",
                        path,
                        unlink_err,
                    )


# Extra seconds added to the tool-call deadline to accommodate first-time
# sandbox creation (user provisioning, profile creation, firewall rules, ACLs).
# Subsequent calls hit the cache and need no extension.
_SANDBOX_SETUP_DEADLINE_EXTENSION = 180.0


def _cancel_stderr_message(timeout: float) -> str:
    """Stderr suffix for CancelledError from cancellable_wait.

    Coordinator kill_deadline expiry sets ``CancelReason.TIMEOUT``; outer
    task timeout sets ``CancelReason.TASK_TIMEOUT``; user/API cancel sets
    ``CancelReason.USER``. Distinguish them for LLM-facing text.
    """
    from ...tool_calls import get_call_context
    from ...tool_calls._context import CancelReason

    ctx = get_call_context()
    if ctx is not None and ctx.cancel_reason == CancelReason.TIMEOUT:
        return (
            f"⚠️ TimeoutError: The command execution exceeded "
            f"the timeout of {timeout} seconds. "
            f"Please consider increasing the timeout value if this "
            f"command requires more time to complete."
        )
    if ctx is not None and ctx.cancel_reason == CancelReason.TASK_TIMEOUT:
        return (
            "⚠️ Command execution was cancelled because the task timed out. "
            "Do not retry this command unless a new task is started."
        )
    if ctx is not None and ctx.cancel_reason == CancelReason.USER:
        return (
            "⚠️ Command execution was cancelled by the user. "
            "Do not retry this command unless the user explicitly asks."
        )
    return "⚠️ Command execution was cancelled."


async def _execute_windows_host(
    cmd: str,
    cwd: str,
    timeout: float,
    env: dict[str, str],
    shell_executable: str | None,
) -> tuple[int, str, str]:
    """Windows host shell with kill_deadline + cancel_event process kill.

    ``asyncio.to_thread`` alone ignores cancel, and wrapping it in
    ``cancellable_wait`` can cancel the awaitable before the worker thread
    observes stop. Instead: arm ``kill_deadline``, bridge ``cancel_event`` to
    a ``threading.Event``, and let the sync helper kill the process tree.

    Under ``ToolCallContext``, the sync helper gets ``timeout=None`` so
    lifetime follows ``kill_deadline`` (extend / ``no_deadline`` / cancel)
    rather than a frozen copy of the original command timeout.
    """
    from ...tool_calls import arm_kill_deadline, get_call_context

    stop_event = threading.Event()
    ctx = get_call_context()
    if ctx is not None:
        arm_kill_deadline(ctx, timeout)

    # Context present: coordinator owns kill via cancel_event → stop_event.
    # No context (SDK/direct): keep a local sync wall-clock timeout.
    sync_timeout: float | None = None if ctx is not None else timeout

    async def _bridge_cancel() -> None:
        if ctx is None:
            return
        await ctx.cancel_event.wait()
        stop_event.set()

    bridge = asyncio.create_task(_bridge_cancel())
    try:
        returncode, stdout_str, stderr_str = await asyncio.to_thread(
            _execute_subprocess_sync,
            cmd,
            cwd,
            sync_timeout,
            env,
            shell_executable,
            stop_event,
        )
        if ctx is not None and ctx.cancel_event.is_set():
            return -1, stdout_str, _cancel_stderr_message(timeout)
        return returncode, stdout_str, stderr_str
    finally:
        # Always arm stop: if the awaiting task is cancelled (force cancel)
        # without cancel_event, the worker thread must still kill the tree.
        stop_event.set()
        if not bridge.done():
            bridge.cancel()
            try:
                await bridge
            except asyncio.CancelledError:
                pass


async def _execute_in_sandbox(
    cmd: str,
    sandbox_config: Any,
    timeout: float,
    cwd: str,
    env: dict[str, str],
) -> ExecutionResult:
    """Execute a shell command inside the sandbox and return raw result.

    On first invocation the sandbox setup (user creation, profile, ACLs,
    firewall rules) can take 5-100+ seconds. During setup we temporarily
    extend existing coordinator deadlines; after setup we restore them by
    shifting absolute deadlines forward by the setup elapsed time so the
    remaining offload/kill budgets are unchanged. Then we register
    ``kill_deadline`` for the command ``timeout`` only around
    ``sandbox.execute`` (never rewrite ``offload_deadline`` to the command
    timeout — that would collapse offload and kill into the same instant).
    """
    from ...sandbox import create_sandbox
    from ...tool_calls import (
        COORDINATOR_OWNED_EXEC_TIMEOUT_SECS,
        cancellable_wait,
        get_call_context,
    )

    # Sandbox backends rebuild their environment from os.environ. Carry over
    # the PATH adjusted by the shell entrypoint unless policy set one itself.
    sandbox_env = dict(sandbox_config.env_vars)
    if not any(key.upper() == "PATH" for key in sandbox_env):
        path_key = next(
            (key for key in env if key.upper() == "PATH"),
            "PATH",
        )
        sandbox_env[path_key] = env[path_key]

    ctx = get_call_context()
    # Under ToolCallContext the coordinator owns kill via cancellable_wait /
    # cancel_event. Do not freeze sandbox wait_for to the original timeout or
    # ``extend_kill_deadline`` cannot actually prolong execution.
    sandbox_timeout = (
        COORDINATOR_OWNED_EXEC_TIMEOUT_SECS
        if ctx is not None
        else int(timeout)
    )
    effective_config = replace(
        sandbox_config,
        timeout_seconds=sandbox_timeout,
        env_vars=sandbox_env,
    )
    loop = asyncio.get_running_loop()
    setup_started_at = loop.time()
    original_offload = None
    original_kill = None
    if ctx is not None:
        if ctx.offload_deadline is not None:
            original_offload = ctx.offload_deadline
            ctx.offload_deadline += _SANDBOX_SETUP_DEADLINE_EXTENSION
        if ctx.kill_deadline is not None:
            original_kill = ctx.kill_deadline
            ctx.kill_deadline += _SANDBOX_SETUP_DEADLINE_EXTENSION
        if original_offload is not None or original_kill is not None:
            ctx.deadline_changed_event.set()

    def _restore_setup_deadlines() -> None:
        """Restore deadlines so remaining time matches pre-setup remaining.

        Writing back the pre-setup absolute timestamp would still charge
        setup duration against the budget; shift forward by elapsed setup.
        """
        if ctx is None:
            return
        elapsed = max(
            0.0,
            asyncio.get_running_loop().time() - setup_started_at,
        )
        changed = False
        if original_offload is not None:
            ctx.offload_deadline = original_offload + elapsed
            changed = True
        if original_kill is not None:
            ctx.kill_deadline = original_kill + elapsed
            changed = True
        if changed:
            ctx.deadline_changed_event.set()

    guard = SHELL_GUARD.get()
    try:
        async with create_sandbox(effective_config) as sandbox:
            # Setup finished: compensate setup elapsed on borrowed deadlines,
            # then arm kill_deadline for the command timeout only.
            _restore_setup_deadlines()
            result = await cancellable_wait(
                sandbox.execute(cmd, cwd=cwd),
                fallback_secs=timeout,
                as_kill_deadline=True,
            )
            if result.timed_out and guard is not None:
                await asyncio.to_thread(guard.close, True)
            return result
    except BaseException:
        _restore_setup_deadlines()
        if guard is not None:
            await asyncio.to_thread(guard.close, True)
        raise


_DANGER_NAMES = {
    "python",
    "pythonw",
    "cmd",
    "powershell",
    "pwsh",
    "conhost",
}

# Prefix: kill/taskkill at command start or after &&, ;, |
_KILL_PREFIX = r"(?:^|[;&|]\s*)\s*"

# Matches PID-based kills: taskkill /PID 123, kill -9 123, kill 123.
_KILL_PID_RE = re.compile(
    rf"{_KILL_PREFIX}(?:taskkill|kill|stop-process)\b"
    rf".*(?:/PID|-p|-pid|\b)\s*(\d+)",
    re.IGNORECASE,
)

# Matches dangerous process names as /IM targets or bare kill targets.
_DANGER_NAME_RE = re.compile(
    rf"{_KILL_PREFIX}(?:taskkill|kill|stop-process)\b"
    rf".*?\b({'|'.join(_DANGER_NAMES)})(?:\.exe)?\b",
    re.IGNORECASE,
)

# Shell variables that reference the current/parent PID.
_SHELL_PID_VARS = {"$$", "$ppid", "$pid"}


def _is_dangerous_self_kill(cmd: str) -> bool:
    """Return True if *cmd* would kill the current process or its parent.

    Uses token-based regex matching to avoid false positives from
    substring matching (e.g. ``echo "do not kill python"`` is safe).

    Blocks three patterns:
    1. ``taskkill /IM <dangerous_name>`` — kills by image name.
    2. ``kill <pid>`` / ``taskkill /PID <pid>`` targeting our PID or
       parent.
    3. Shell variable self-kill: ``kill -9 $$``, ``kill $PPID``.
    """
    lower = cmd.lower()

    if _DANGER_NAME_RE.search(lower):
        return True

    if "kill" in lower or "stop-process" in lower:
        if any(var in lower for var in _SHELL_PID_VARS):
            return True

    m = _KILL_PID_RE.search(lower)
    if m:
        try:
            target_pid = int(m.group(1))
            protected_pids = {os.getpid()}
            if hasattr(os, "getppid"):
                protected_pids.add(os.getppid())
            if target_pid in protected_pids:
                return True
        except ValueError:
            pass

    return False


async def _cleanup_proc(proc: asyncio.subprocess.Process) -> None:
    """Kill a timed-out or cancelled POSIX subprocess group."""
    guard = SHELL_GUARD.get()
    if guard is not None:
        await asyncio.to_thread(guard.close, True)
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), timeout=2)
        except asyncio.TimeoutError:
            os.killpg(pgid, signal.SIGKILL)
            await asyncio.wait_for(proc.wait(), timeout=2)
    except (ProcessLookupError, OSError):
        try:
            proc.kill()
            await proc.wait()
        except (ProcessLookupError, OSError):
            pass


async def _execute_posix_host(
    cmd: str,
    cwd: str,
    timeout: float,
    env: dict[str, str],
    shell_executable: str | None,
    merge_streams: bool = False,
) -> tuple[int, str, str]:
    """Execute a POSIX host command without pipe-inheritance hangs.

    A background descendant can inherit stdout/stderr pipe descriptors after
    the direct shell exits.  Waiting on ``communicate()`` would then wait for
    every such descendant to close the descriptors.  Redirect output to
    regular temporary files instead, and wait only for the direct shell.
    Once it exits, capture at most ``_SHELL_OUTPUT_MAX_BYTES`` from the fixed
    file-size snapshot observed at that moment.  Background services must
    redirect their own stdout/stderr; inherited descriptors can otherwise keep
    consuming storage even after the temporary path is unlinked.
    """
    outputs: _PosixTempOutputs | None = None
    proc: asyncio.subprocess.Process | None = None
    loop = asyncio.get_running_loop()
    local_deadline = loop.time() + max(0.0, timeout)

    def remaining_timeout() -> float:
        """Return the direct-call budget left for the next async phase."""
        return max(0.0, local_deadline - loop.time())

    async def start() -> None:
        """Acquire resources before allowing cancellation to propagate."""
        nonlocal outputs, proc
        outputs = await run_sync_io(
            _PosixTempOutputs.create,
            not merge_streams,
        )
        if outputs.stdout_file is None or outputs.stderr_file is None:
            raise RuntimeError("Temporary output files were not created")

        proc = await asyncio.create_subprocess_exec(
            shell_executable or "/bin/sh",
            "-c",
            cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=outputs.stdout_file,
            stderr=outputs.stderr_file,
            bufsize=0,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )

    try:
        await run_async_to_completion(start())
        assert proc is not None and outputs is not None
        await watch_shell_process_async(
            proc.pid,
            lambda: _check_output_disk_size(
                outputs.stdout_path,
                outputs.stderr_path,
                None,
                None,
            ),
        )

        # The child inherited its own descriptors.  Close the parent copies
        # before waiting, then reopen the paths for reading after the shell
        # exits.  Background descendants may keep their descriptors open, but
        # regular files do not have pipe EOF semantics and cannot block wait().
        await run_sync_io(outputs.close_writers)

        stderr_suffix = ""
        try:
            from ...tool_calls import cancellable_wait

            returncode = await cancellable_wait(
                proc.wait(),
                fallback_secs=remaining_timeout(),
                as_kill_deadline=True,
            )
        except asyncio.TimeoutError:
            stderr_suffix = (
                f"⚠️ TimeoutError: The command execution exceeded "
                f"the timeout of {timeout} seconds. "
                f"Please consider increasing the timeout value if this "
                f"command requires more time to complete."
            )
            returncode = -1
            await _cleanup_proc(proc)
        except asyncio.CancelledError:
            stderr_suffix = _cancel_stderr_message(timeout)
            returncode = -1
            await _cleanup_proc(proc)

        # Monitor the same cancellation source while collecting output.  The
        # worker itself cannot be interrupted safely, so shield it, wait for
        # the bounded snapshot to finish, then surface cancel/timeout and
        # clean up.  This avoids leaving a reader racing with unlink().
        snapshot_task = asyncio.create_task(
            run_sync_io(
                outputs.read_snapshot,
                _SHELL_SNAPSHOT_READ_BYTES,
            ),
        )
        try:
            stdout_str, stderr_str = await cancellable_wait(
                asyncio.shield(snapshot_task),
                fallback_secs=remaining_timeout(),
            )
        except asyncio.TimeoutError:
            stdout_str, stderr_str = await _drain_output_snapshot(
                snapshot_task,
            )
            stderr_suffix = (
                f"⚠️ TimeoutError: The command execution exceeded "
                f"the timeout of {timeout} seconds. "
                f"Please consider increasing the timeout value if this "
                f"command requires more time to complete."
            )
            returncode = -1
        except asyncio.CancelledError:
            stdout_str, stderr_str = await _drain_output_snapshot(
                snapshot_task,
            )
            from ...tool_calls import get_call_context

            ctx = get_call_context()
            if ctx is None or not ctx.cancel_event.is_set():
                raise
            stderr_suffix = _cancel_stderr_message(timeout)
            returncode = -1
        if stderr_suffix:
            if merge_streams:
                stdout_str = (
                    f"{stdout_str}\n{stderr_suffix}"
                    if stdout_str
                    else stderr_suffix
                )
            elif stderr_str:
                stderr_str += f"\n{stderr_suffix}"
            else:
                stderr_str = stderr_suffix
        return returncode, stdout_str, stderr_str
    finally:
        try:
            if proc is not None and proc.returncode is None:
                await run_async_to_completion(_cleanup_proc(proc))
        finally:
            if outputs is not None:
                await run_sync_io(outputs.cleanup)


_SHELL_OUTPUT_CHAR_LIMIT_DEFAULT = 10_000
_TRUNCATION_WARNING = (
    "The output of your last command was too long. Produce less output: use "
    "`head`/`tail`/`sed` to view a range, narrow your `grep`/`find` pattern, "
    "or redirect to a file and search the file."
)
_ANSI_ESCAPE_RE = re.compile(
    r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)",
)


def _strip_ansi_escapes(text: str) -> str:
    """Remove CSI/OSC escape sequences so length limits measure real text."""
    return _ANSI_ESCAPE_RE.sub("", text)


def _shell_output_char_limit() -> int:
    """Character budget for shell output fed to the model context."""
    raw = os.environ.get("QWENPAW_SHELL_OUTPUT_CHARS")
    if not raw:
        return _SHELL_OUTPUT_CHAR_LIMIT_DEFAULT
    try:
        return int(raw)
    except ValueError:
        return _SHELL_OUTPUT_CHAR_LIMIT_DEFAULT


def _shell_truncation_mode() -> str:
    # "head_tail" preserves the tail where tracebacks end; "head" restores
    # the pre-patch behaviour without a code rollback.
    mode = (os.environ.get("QWENPAW_SHELL_TRUNCATION_MODE") or "").lower()
    if mode in ("head", "head_tail"):
        return mode
    return "head_tail"


def _shell_merge_streams_default() -> bool:
    """Stream presentation default: merged (order-faithful) or attributed."""
    raw = (os.environ.get("QWENPAW_SHELL_MERGE_STREAMS") or "").lower()
    if raw == "attributed":
        return False
    return True


def _shell_wants_merge(separate_stderr: Optional[bool]) -> bool:
    if separate_stderr is True:
        return False
    if separate_stderr is False:
        return True
    return _shell_merge_streams_default()


def _truncate_cmd_output(
    text: str,
    *,
    char_limit: Optional[int] = None,
    truncation_mode: Optional[str] = None,
) -> str:
    """Apply the character truncation policy to assembled shell output.

    Applied ONCE to the final text (stdout plus any ``[stderr]`` section
    together) so a single limit governs the whole result. Slices are
    character-based over already-decoded text, so multi-byte UTF-8
    sequences are never split at a boundary.
    """
    text = _strip_ansi_escapes(text)
    if char_limit is None:
        char_limit = _shell_output_char_limit()
    else:
        char_limit = int(char_limit)
    if char_limit <= 0:
        return text
    if truncation_mode is None:
        truncation_mode = _shell_truncation_mode()
    if len(text) <= char_limit:
        return text
    if truncation_mode == "head":
        return (
            f'<output_head>{text[:char_limit]}</output_head>\n'
            f'<output_truncated elided_chars="{len(text) - char_limit}" '
            f'elided_side="tail">\n'
            f"{_TRUNCATION_WARNING}\n"
            f"</output_truncated>"
        )
    half = char_limit // 2
    head = text[:half]
    tail = text[-half:]
    elided = len(text) - char_limit
    return (
        f"<output_head>{head}</output_head>\n"
        f'<output_truncated elided_chars="{elided}" elided_side="middle">\n'
        f"{_TRUNCATION_WARNING}\n"
        f"</output_truncated>\n"
        f"<output_tail>{tail}</output_tail>"
    )


def resolve_shell_command_timeout(timeout: float = 60.0) -> float:
    """Resolve the native shell default before choosing an execution route."""
    if isinstance(timeout, str):
        try:
            timeout = float(timeout)
        except (ValueError, TypeError):
            timeout = 60.0
    if timeout == 60.0:
        configured = get_current_shell_command_timeout()
        if configured is not None:
            timeout = configured
    return timeout


# TODO: Add dedicated support for long-running processes through a managed
#  session model. Keep processes under framework ownership, return a session ID
#  while they are running, capture stdout and stderr in bounded head-and-tail
#  buffers, allow callers to poll new output and stop sessions explicitly,
#  limit active sessions, and terminate the entire process tree when a
#  session  stops or expires, or when the application shuts down.
# pylint: disable=too-many-branches, too-many-statements
@tool_descriptor(
    requires_sandbox=("shell_exec",),
    async_execution=True,
    tool_type="shell",
    target_param="command",
    policy_name="Bash",
    ui_description="Execute shell commands",
    ui_icon="💻",
)
@_with_shell_guard
async def execute_shell_command(
    command: str,
    *,
    title: str = "",
    timeout: float = 60.0,
    cwd: Optional[Path] = None,
    sandbox_config: Optional[Any] = None,
    separate_stderr: Optional[bool] = None,
) -> ToolChunk:
    """Execute a shell command and return its output.

    Each call runs in a fresh subprocess — `cd`, `export`, `source`,
    etc. do NOT persist. Pass `cwd=` or chain in one call
    (`cd /repo && pytest`).

    IMPORTANT: Check the 'Default Shell' field to
    determine which shell is active, and generate commands using the
    appropriate syntax (e.g. bash vs PowerShell vs cmd.exe).

    The title is display-only. It does not affect command execution, security
    checks, or the returned result.

    IMPORTANT: Do not use nohup or other commands to start long-running
    background processes. If unavoidable, explicitly redirect stdin,
    stdout, and stderr.

    Args:
        command (`str`):
            The shell command to execute.
        title (`str`, defaults to `""`):
            Always provide a concise, single-line description of the command's
            intent. Use the current conversation language and active voice.
            Prefer 5-10 words for languages that use spaces, or an equivalently
            concise phrase otherwise. Describe only what the command will do;
            never claim success, failure, completion, or another result, and
            never include secrets. Examples: "Inspect the current Git status",
            "Run the targeted shell tests", "检查当前 Git 状态".
        timeout (`float`, defaults to `60.0`):
            The maximum time (in seconds) allowed for the command to run.
            Default is 60.0 seconds.
        cwd (`Optional[Path]`, defaults to `None`):
            The working directory for the command execution.
            If None, defaults to the agent workspace.
        sandbox_config (`Optional[Any]`, defaults to `None`):
            Sandbox execution configuration compiled from governance policy.
            When provided, the command executes within a sandboxed environment
            with the specified mount permissions and network restrictions.

    Returns:
        `ToolChunk`:
            The tool response containing the return code, standard output, and
            standard error of the executed command. If timeout occurs, the
            return code will be -1 and stderr will contain timeout information.
    """

    shell_executable = (
        get_current_shell_command_executable()
        or os.environ.get("SHELL")
        or None
    )
    cmd = _collapse_embedded_newlines(
        (command or "").strip(),
        shell_executable=shell_executable,
    )

    if _is_dangerous_self_kill(cmd):
        return ToolChunk(
            is_last=True,
            state=ToolResultState.ERROR,
            content=[
                TextBlock(
                    type="text",
                    text=(
                        "Blocked: this command would terminate the "
                        "QwenPaw process or its parent. "
                        "Refusing to execute."
                    ),
                ),
            ],
        )

    timeout = resolve_shell_command_timeout(timeout)

    if cwd is not None:
        # A relative cwd is taken from the primary directory; an absolute one
        # is used as given. Not a permission boundary — the governance rules
        # and guard chain decide what a command may touch, and a shell can
        # `cd` anywhere regardless, so blocking here only broke ordinary use.
        roots = get_all_project_dir_paths() or [get_tool_base_dir()]
        candidate = Path(str(cwd)).expanduser()
        if not candidate.is_absolute():
            candidate = roots[0] / candidate
        # ``resolve()`` walks the filesystem, and the subprocess it feeds is
        # already spawned in a worker thread — leaving this one call on the
        # event loop would make an unresponsive mount stall every other
        # connection while nothing else about this path does.
        working_dir = await run_sync_io(candidate.resolve)
    else:
        working_dir = get_tool_base_dir()

    # Ensure the venv Python is on PATH for subprocesses.  User-level bins
    # (``~/.local/bin`` etc.) are added first so that daemon subprocesses can
    # locate user-installed CLIs — see ``_ensure_user_bins_on_path``.
    env = _ensure_user_bins_on_path(os.environ.copy())
    env["PATH"] = await run_sync_io(shell_execution_path, env.get("PATH"))

    if sandbox_config is not None and not isinstance(
        sandbox_config,
        SandboxConfig,
    ):
        _logger.warning(
            "[sandbox] Received sandbox_config of type %s instead of "
            "SandboxConfig dataclass; discarding and falling back to "
            "direct execution (no sandbox). If this was intended to "
            "enforce sandboxing, pass a SandboxConfig instance.",
            type(sandbox_config).__qualname__,
        )
        sandbox_config = None

    if sandbox_config is not None:
        # Create a copy with resolved shell and timeout to avoid mutating
        # the shared config object (it may be reused across tool calls).
        sandbox_config = replace(
            sandbox_config,
            shell_executable=shell_executable,
            timeout_seconds=int(timeout),
        )
        try:
            # kill_deadline is armed inside _execute_in_sandbox after setup,
            # so setup time does not consume the command timeout budget and
            # offload_deadline keeps the coordinator's offload semantics.
            result = await _execute_in_sandbox(
                cmd,
                sandbox_config,
                timeout,
                str(working_dir),
                env,
            )
        except asyncio.CancelledError:
            stderr_msg = _cancel_stderr_message(timeout)
            return ToolChunk(
                is_last=True,
                state=ToolResultState.ERROR,
                content=[
                    TextBlock(
                        type="text",
                        text=(
                            f"Command failed with exit code -1."
                            f"\n[stderr]\n{stderr_msg}\nexit_code: -1"
                        ),
                    ),
                ],
            )
        # Sandbox violation: command tried to access something not permitted
        if result.sandbox_violation:
            return ToolChunk(
                is_last=True,
                state=ToolResultState.DENIED,
                content=[
                    TextBlock(
                        type="text",
                        text=f"Sandbox violation: {result.sandbox_violation}\n"
                        f"Command was blocked by sandbox security policy.",
                    ),
                ],
                metadata={"sandbox_violation": result.sandbox_violation},
            )
        if result.exit_code == 0:
            response_text = (
                result.stdout or "Command executed successfully (no output)."
            )
            if result.stderr:
                response_text += f"\n[stderr]\n{result.stderr}"
        else:
            parts = [f"Command failed with exit code {result.exit_code}."]
            if result.stdout:
                parts.append(f"\n[stdout]\n{result.stdout}")
            if result.stderr:
                parts.append(f"\n[stderr]\n{result.stderr}")
            response_text = "".join(parts)
        response_text = _truncate_cmd_output(response_text)
        response_text = f"{response_text}\nexit_code: {result.exit_code}"
        return ToolChunk(
            is_last=True,
            state=ToolResultState.SUCCESS,
            content=[
                TextBlock(
                    type="text",
                    text=response_text,
                ),
            ],
        )

    _logger.debug(
        "[sandbox] SKIP: sandbox_config is None, executing directly",
    )

    # Rec 2b: merged stream capture preserves real-world ordering (what the
    # model reasons with). Attribution stays available via separate_stderr.
    merged = _shell_wants_merge(separate_stderr) and sys.platform != "win32"

    try:
        if sys.platform == "win32":
            (
                returncode,
                stdout_str,
                stderr_str,
            ) = await _execute_windows_host(
                cmd,
                str(working_dir),
                timeout,
                env,
                shell_executable,
            )
        else:
            (
                returncode,
                stdout_str,
                stderr_str,
            ) = await _execute_posix_host(
                cmd,
                str(working_dir),
                timeout,
                env,
                shell_executable,
                merged,
            )

        if merged:
            if returncode == 0:
                response_text = (
                    stdout_str or "Command executed successfully (no output)."
                )
            else:
                response_text = f"Command failed with exit code {returncode}."
                if stdout_str:
                    response_text += f"\n{stdout_str}"
        elif returncode == 0:
            if stdout_str:
                response_text = stdout_str
            else:
                response_text = "Command executed successfully (no output)."
            if stderr_str:
                response_text += f"\n[stderr]\n{stderr_str}"
        else:
            response_parts = [f"Command failed with exit code {returncode}."]
            if stdout_str:
                response_parts.append(f"\n[stdout]\n{stdout_str}")
            if stderr_str:
                response_parts.append(f"\n[stderr]\n{stderr_str}")
            response_text = "".join(response_parts)
        response_text = _truncate_cmd_output(response_text)
        response_text = f"{response_text}\nexit_code: {returncode}"

        return ToolChunk(
            is_last=True,
            state=ToolResultState.SUCCESS,
            content=[
                TextBlock(
                    type="text",
                    text=response_text,
                ),
            ],
        )

    except Exception as e:
        return ToolChunk(
            is_last=True,
            state=ToolResultState.SUCCESS,
            content=[
                TextBlock(
                    type="text",
                    text=f"Error: Shell command execution failed due to \n{e}",
                ),
            ],
        )


def smart_decode(data: bytes) -> str:
    try:
        decoded_str = data.decode("utf-8")
    except UnicodeDecodeError:
        encoding = locale.getpreferredencoding(False) or "utf-8"
        decoded_str = data.decode(encoding, errors="replace")

    return decoded_str.strip("\r\n")
