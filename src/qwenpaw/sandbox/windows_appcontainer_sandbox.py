# -*- coding: utf-8 -*-
"""Windows AppContainer sandbox implementation.

Uses the Windows AppContainer isolation mechanism (SID ``S-1-15-2-*``)
for native process isolation. Only paths with explicit ACEs for the
container SID are accessible — all other filesystem access is denied.

Selected when ``allow_read_all=False``. When ``allow_read_all=True``,
``WindowsElevatedSandbox`` or ``WindowsUnelevatedSandbox`` is used
instead.

Requires Windows 10 1507+ (build 10240) and Python ctypes.
"""

import asyncio
import atexit
import ctypes
import ctypes.wintypes
import hashlib
import json
import logging
import os
import subprocess
import time
from contextlib import ExitStack
from contextvars import copy_context
from pathlib import Path
from typing import IO, Any, Dict, List, Optional, Sequence, Tuple

from ..utils.io_utils import run_async_to_completion
from ..utils.shell_resources import watch_shell_process_async

from . import _appcontainer_acl as acl
from .config import ExecutionResult, SandboxConfig
from .windows_unelevated_sandbox import (
    _PROCESS_INFORMATION,
    _SID_AND_ATTRIBUTES,
    _STARTUPINFOW,
    _WC,
    WindowsSandboxBase,
    _build_shell_command_line,
    _create_stdio_pipes,
    _decode_pipe_output,
    _get_python_install_dir,
    _is_admin,
    _is_pid_alive,
    _create_job_object,
    _read_pipe,
    _set_path_ace,
    _sid_to_string,
    _string_to_sid,
)

from ._cleanup_logging import cleanup_errors, cleanup_logging

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════════════════
# Constants
# ═══════════════════════════════════════════════════════════════════════════

# AppContainer network capability well-known SIDs
_CAP_INTERNET_CLIENT = "internetClient"
_CAP_INTERNET_CLIENT_SERVER = "internetClientServer"
_CAP_PRIVATE_NETWORK = "privateNetworkClientServer"

_CAPABILITY_SIDS: Dict[str, str] = {
    _CAP_INTERNET_CLIENT: "S-1-15-3-1",
    _CAP_INTERNET_CLIENT_SERVER: "S-1-15-3-2",
    _CAP_PRIVATE_NETWORK: "S-1-15-3-3",
}

# Win32 constants (AppContainer-specific only; shared ones via _WC)
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
_WAIT_OBJECT_0 = 0
_INFINITE = 0xFFFFFFFF
_HRESULT_ERROR_ALREADY_EXISTS = (
    0x800700B7  # HRESULT_FROM_WIN32(ERROR_ALREADY_EXISTS=183)
)


# ═══════════════════════════════════════════════════════════════════════════
# Cached DLL accessors (module-local — different argtypes from shared)
# ═══════════════════════════════════════════════════════════════════════════

_dll_kernel32: Optional[Any] = None
_dll_userenv: Optional[Any] = None
_dll_advapi32: Optional[Any] = None


def _get_kernel32():
    global _dll_kernel32
    if _dll_kernel32 is None:
        _dll_kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
    return _dll_kernel32


def _get_userenv():
    global _dll_userenv
    if _dll_userenv is None:
        _dll_userenv = ctypes.WinDLL("userenv.dll", use_last_error=True)
    return _dll_userenv


def _get_advapi32():
    global _dll_advapi32
    if _dll_advapi32 is None:
        _dll_advapi32 = ctypes.WinDLL("advapi32.dll", use_last_error=True)
    return _dll_advapi32


# ═══════════════════════════════════════════════════════════════════════════
# Win32 API wrappers (ctypes)
# ═══════════════════════════════════════════════════════════════════════════


def _create_appcontainer_profile(
    container_name: str,
    display_name: str,
    description: str,
) -> str:
    """Creates an AppContainer profile and returns its SID string.

    Existing profiles must pass the metadata checks before reuse.

    Args:
        container_name: Unique name for the container profile.
        display_name: Human-readable display name.
        description: Profile description.

    Returns:
        SID string for the new profile.

    Raises:
        OSError: If profile creation fails with an unexpected HRESULT.
    """
    userenv = _get_userenv()
    advapi32 = _get_advapi32()

    psid = ctypes.c_void_p()
    hr = userenv.CreateAppContainerProfile(
        ctypes.c_wchar_p(container_name),
        ctypes.c_wchar_p(display_name),
        ctypes.c_wchar_p(description),
        None,
        ctypes.c_uint32(0),
        ctypes.byref(psid),
    )

    hr_unsigned = hr & 0xFFFFFFFF

    if hr_unsigned not in (0, _HRESULT_ERROR_ALREADY_EXISTS):
        raise OSError(
            f"CreateAppContainerProfile failed: HRESULT=0x{hr_unsigned:08x}",
        )

    if hr_unsigned == _HRESULT_ERROR_ALREADY_EXISTS:
        raise FileExistsError("AppContainer already exists; check metadata")

    try:
        sid_str = _sid_to_string(psid, advapi32)
    finally:
        advapi32.FreeSid(psid)

    if sid_str is None:
        raise OSError("Unable to convert the AppContainer SID")
    return sid_str


def _delete_appcontainer_profile(container_name: str) -> bool:
    """Deletes an AppContainer profile by name.

    Args:
        container_name: Profile name to delete.

    Returns:
        True if deletion succeeded.
    """
    try:
        userenv = _get_userenv()
        hr = userenv.DeleteAppContainerProfile(
            ctypes.c_wchar_p(container_name),
        )
        return hr == 0
    except OSError:
        return False


def _get_appcontainer_sid(container_name: str) -> Optional[str]:
    """Derives the SID string for an existing AppContainer profile.

    Args:
        container_name: Profile name.

    Returns:
        SID string, or None if the profile does not exist.
    """
    try:
        userenv = _get_userenv()
        advapi32 = _get_advapi32()

        psid = ctypes.c_void_p()
        hr = userenv.DeriveAppContainerSidFromAppContainerName(
            ctypes.c_wchar_p(container_name),
            ctypes.byref(psid),
        )
        if hr != 0:
            return None

        try:
            return _sid_to_string(psid, advapi32)
        finally:
            advapi32.FreeSid(psid)
    except OSError:
        return None


# ═══════════════════════════════════════════════════════════════════════════
# ACL management (Win32 API — aligned with unelevated / restricted sandboxes)
# ═══════════════════════════════════════════════════════════════════════════

_ACL_FULL_ACCESS = (
    _WC.FILE_GENERIC_READ
    | _WC.FILE_GENERIC_WRITE
    | _WC.FILE_GENERIC_EXECUTE
    | _WC.DELETE
    | _WC.FILE_DELETE_CHILD
)

_ACL_READ_EXECUTE = _WC.FILE_GENERIC_READ | _WC.FILE_GENERIC_EXECUTE

_ACL_DENY_ALL = _ACL_FULL_ACCESS | _WC.GENERIC_ALL


_AclPlan = List[Tuple[str, int, int]]


def _sensitive_roots(state_dir: Path) -> set[Path]:
    """Protect shared roots, including redirected profile locations."""
    home = state_dir.parent
    drive = Path(os.environ.get("SystemDrive", "C:") + "/")
    roots = {
        *state_dir.resolve().parents,
        *state_dir.parents,
        home / "AppData",
        home / "AppData" / "Local",
        home / "AppData" / "Local" / "Programs",
        home / "AppData" / "LocalLow",
        home / "AppData" / "Roaming",
        drive / "Users",
        drive / "Windows",
        drive / "Program Files",
        drive / "Program Files (x86)",
        drive / "ProgramData",
    }
    for key in (
        "LOCALAPPDATA",
        "APPDATA",
        "SystemRoot",
        "WINDIR",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "ProgramW6432",
        "ProgramData",
    ):
        if os.environ.get(key):
            roots.add(Path(os.environ[key]))
    if os.environ.get("LOCALAPPDATA"):
        roots.add(Path(os.environ["LOCALAPPDATA"]) / "Programs")
    return {root.resolve() for root in roots}


def _plan_acls(config: SandboxConfig, state_dir: Path) -> _AclPlan:
    """Validate every inheritable target before creating or reusing a SID."""
    workspace = config.workspace_dir
    plan = [(workspace, _ACL_FULL_ACCESS, _WC.SET_ACCESS)]
    for mount in config.mounts:
        if Path(mount.path) != Path(workspace):
            mask = _ACL_FULL_ACCESS if mount.writable else _ACL_READ_EXECUTE
            plan.append((mount.path, mask, _WC.SET_ACCESS))

    python_dir = _get_python_install_dir()
    if python_dir and os.path.isdir(python_dir):
        if Path(python_dir) != Path(workspace):
            plan.append((python_dir, _ACL_READ_EXECUTE, _WC.SET_ACCESS))

    for path in config.deny_paths:
        expanded = os.path.expanduser(path)
        if os.path.exists(expanded):
            plan.append((expanded, _ACL_DENY_ALL, _WC.DENY_ACCESS))

    sensitive = _sensitive_roots(state_dir)
    resolved: _AclPlan = []
    for path, mask, mode in plan:
        # Reject device namespaces before resolution. Extended DOS and UNC
        # spellings may otherwise compare unequal to ordinary Windows paths.
        if (
            os.fspath(path)
            .replace("/", "\\")
            .startswith(("\\\\?\\", "\\\\.\\"))
        ):
            raise ValueError(f"Refusing sensitive device path {path}")
        target = Path(path).resolve()
        if target == target.parent or target in sensitive:
            raise ValueError(
                f"Refusing AppContainer ACL on sensitive path {path}. "
                "Use a dedicated subdirectory.",
            )
        resolved.append((str(target), mask, mode))
    return resolved


def _apply_all_acls(plan: _AclPlan, sid: str, handles: dict) -> None:
    """Apply exactly the entries recorded in the cleanup manifest."""
    kernel32 = _get_kernel32()
    psid = _string_to_sid(sid)
    try:
        for path, mask, mode in plan:
            if not _set_path_ace(path, psid, mask, mode, handle=handles[path]):
                raise OSError(f"Failed to set AppContainer ACL on {path}")
    finally:
        kernel32.LocalFree(psid)


def _acl_manifest(plan: _AclPlan) -> Dict[str, List[str]]:
    """Include even the last attempted write if setup is interrupted."""
    return {
        "grant_paths": [p for p, _, m in plan if m == _WC.SET_ACCESS],
        "deny_paths": [p for p, _, m in plan if m == _WC.DENY_ACCESS],
    }


# ═══════════════════════════════════════════════════════════════════════════
# Network capability computation
# ═══════════════════════════════════════════════════════════════════════════


def _compute_network_capabilities(
    config: SandboxConfig,
) -> List[str]:
    """Determines AppContainer network capabilities from sandbox config.

    Args:
        config: Sandbox configuration.

    Returns:
        List of capability names to grant (empty if network is blocked).
    """
    if not config.network_allow:
        return []

    # A domain allowlist cannot be honoured here; the fail-open outcome is
    # reported by report_unenforced_config at construction time.
    return [
        _CAP_INTERNET_CLIENT,
        _CAP_INTERNET_CLIENT_SERVER,
        _CAP_PRIVATE_NETWORK,
    ]


# ═══════════════════════════════════════════════════════════════════════════
# AppContainer-specific ctypes structures
# ═══════════════════════════════════════════════════════════════════════════


class _SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", ctypes.c_void_p),
        ("Capabilities", ctypes.POINTER(_SID_AND_ATTRIBUTES)),
        ("CapabilityCount", ctypes.wintypes.DWORD),
        ("Reserved", ctypes.wintypes.DWORD),
    ]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [
        ("StartupInfo", _STARTUPINFOW),
        ("lpAttributeList", ctypes.c_void_p),
    ]


# ═══════════════════════════════════════════════════════════════════════════
# Process launch with AppContainer token
# ═══════════════════════════════════════════════════════════════════════════


def _setup_security_capabilities(
    kernel32: Any,
    container_sid: str,
    capabilities: List[str],
) -> Tuple[ctypes.c_void_p, List[ctypes.c_void_p], Any, Any, Any]:
    """Builds SECURITY_CAPABILITIES and a proc-thread attribute list.

    Args:
        kernel32: Loaded kernel32 DLL handle.
        container_sid: AppContainer SID string.
        capabilities: Network capability names to include.

    Returns:
        Tuple of ``(app_container_psid, cap_psids, sec_cap,
        attr_list, attr_list_buffer)``. All PSIDs must be freed by the
        caller. The buffer must remain alive until process creation ends.

    Raises:
        OSError: If attribute list initialization or update fails.
    """
    app_container_psid = _string_to_sid(container_sid)

    cap_sids = []
    cap_psids: List[ctypes.c_void_p] = []
    for cap_name in capabilities:
        cap_sid_str = _CAPABILITY_SIDS.get(cap_name)
        if cap_sid_str:
            cap_psid = _string_to_sid(cap_sid_str)
            cap_psids.append(cap_psid)
            cap_sids.append(
                _SID_AND_ATTRIBUTES(Sid=cap_psid, Attributes=0x00000004),
            )

    sec_cap = _SECURITY_CAPABILITIES()
    sec_cap.AppContainerSid = app_container_psid
    sec_cap.CapabilityCount = len(cap_sids)
    sec_cap.Reserved = 0
    if cap_sids:
        cap_array = (_SID_AND_ATTRIBUTES * len(cap_sids))(*cap_sids)
        sec_cap.Capabilities = ctypes.cast(
            cap_array,
            ctypes.POINTER(_SID_AND_ATTRIBUTES),
        )
    else:
        sec_cap.Capabilities = None

    size = ctypes.c_size_t(0)
    kernel32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
    attr_list_buf = (ctypes.c_byte * size.value)()
    attr_list = ctypes.cast(attr_list_buf, ctypes.c_void_p)

    if not kernel32.InitializeProcThreadAttributeList(
        attr_list,
        1,
        0,
        ctypes.byref(size),
    ):
        raise OSError(
            f"InitializeProcThreadAttributeList failed: "
            f"error={ctypes.get_last_error()}",
        )

    if not kernel32.UpdateProcThreadAttribute(
        attr_list,
        0,
        _PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
        ctypes.byref(sec_cap),
        ctypes.sizeof(sec_cap),
        None,
        None,
    ):
        kernel32.DeleteProcThreadAttributeList(attr_list)
        raise OSError(
            f"UpdateProcThreadAttribute failed: "
            f"error={ctypes.get_last_error()}",
        )

    return app_container_psid, cap_psids, sec_cap, attr_list, attr_list_buf


def _create_process_in_appcontainer(
    cmd: str,
    container_sid: str,
    capabilities: List[str],
    cwd: str,
    env: Optional[Dict[str, str]] = None,
    shell_executable: Optional[str] = None,
) -> Tuple[
    int,
    ctypes.wintypes.HANDLE,
    ctypes.wintypes.HANDLE,
    ctypes.wintypes.HANDLE,
]:
    """Launches a process inside the AppContainer via ``CreateProcessW``.

    Args:
        cmd: Command to execute.
        container_sid: AppContainer SID string.
        capabilities: Network capability names.
        cwd: Working directory for the child process.
        env: Optional environment variables.
        shell_executable: Shell binary path.

    Returns:
        Tuple of ``(pid, process_handle, stdout_read, stderr_read)``.

    Raises:
        OSError: If ``CreateProcessW`` fails.
    """
    kernel32 = _get_kernel32()

    stdout_read, stdout_write, stderr_read, stderr_write = _create_stdio_pipes(
        kernel32,
    )
    with ExitStack() as readers, ExitStack() as cleanup:
        readers.callback(kernel32.CloseHandle, stdout_read)
        readers.callback(kernel32.CloseHandle, stderr_read)
        cleanup.callback(kernel32.CloseHandle, stdout_write)
        cleanup.callback(kernel32.CloseHandle, stderr_write)
        (
            app_container_psid,
            cap_psids,
            _sec_cap,
            attr_list,
            _attr_list_buffer,
        ) = _setup_security_capabilities(kernel32, container_sid, capabilities)

        cleanup.callback(kernel32.LocalFree, app_container_psid)
        for psid in cap_psids:
            cleanup.callback(kernel32.LocalFree, psid)
        cleanup.callback(kernel32.DeleteProcThreadAttributeList, attr_list)

        si_ex = _STARTUPINFOEXW()
        si_ex.StartupInfo.cb = ctypes.sizeof(si_ex)
        si_ex.StartupInfo.dwFlags = _WC.STARTF_USESTDHANDLES
        si_ex.StartupInfo.hStdInput = None
        si_ex.StartupInfo.hStdOutput = stdout_write
        si_ex.StartupInfo.hStdError = stderr_write
        si_ex.lpAttributeList = attr_list

        env_block = None
        if env:
            env_str = (
                "\x00".join(f"{k}={v}" for k, v in env.items()) + "\x00\x00"
            )
            env_block = ctypes.create_unicode_buffer(env_str)

        pi = _PROCESS_INFORMATION()
        creation_flags = (
            _EXTENDED_STARTUPINFO_PRESENT
            | _WC.CREATE_UNICODE_ENVIRONMENT
            | _WC.CREATE_NO_WINDOW
        )

        cmd_line = _build_shell_command_line(cmd, shell_executable)

        success = kernel32.CreateProcessW(
            None,
            ctypes.c_wchar_p(cmd_line),
            None,
            None,
            True,
            creation_flags,
            ctypes.cast(env_block, ctypes.c_void_p) if env_block else None,
            ctypes.c_wchar_p(cwd),
            ctypes.byref(si_ex),
            ctypes.byref(pi),
        )

        if not success:
            raise OSError(
                f"CreateProcessW failed: error={ctypes.get_last_error()}",
            )
        kernel32.CloseHandle(pi.hThread)
        readers.pop_all()

    return (pi.dwProcessId, pi.hProcess, stdout_read, stderr_read)


class WindowsSandboxProcess:
    """Long-running native process with optional Windows Job ownership."""

    def __init__(
        self,
        pid: int,
        process_handle: ctypes.wintypes.HANDLE,
        job_handle: ctypes.wintypes.HANDLE | None,
    ) -> None:
        self.pid = pid
        self._process_handle = process_handle
        self._job_handle = job_handle
        self.returncode: int | None = None

    def poll(self) -> int | None:
        """Return the process exit code without blocking."""
        if self.returncode is not None:
            return self.returncode
        kernel32 = _get_kernel32()
        result = kernel32.WaitForSingleObject(self._process_handle, 0)
        if result == _WC.WAIT_TIMEOUT:
            return None
        if result != _WAIT_OBJECT_0:
            raise OSError(
                f"WaitForSingleObject failed: error={ctypes.get_last_error()}",
            )
        return self._finish()

    def terminate(self) -> None:
        """Terminate the owned process or its complete Job Object tree."""
        if self.poll() is not None:
            return
        kernel32 = _get_kernel32()
        terminated = (
            kernel32.TerminateJobObject(self._job_handle, 1)
            if self._job_handle
            else kernel32.TerminateProcess(self._process_handle, 1)
        )
        if not terminated:
            raise OSError(
                f"Process termination failed: error={ctypes.get_last_error()}",
            )

    def kill(self) -> None:
        """Force termination using the native process ownership."""
        self.terminate()

    def wait(self, timeout: float | None = None) -> int:
        """Wait for the root process and close retained Win32 handles."""
        if self.returncode is not None:
            return self.returncode
        timeout_ms = (
            _INFINITE
            if timeout is None
            else max(0, min(int(timeout * 1000), _INFINITE - 1))
        )
        kernel32 = _get_kernel32()
        result = kernel32.WaitForSingleObject(
            self._process_handle,
            timeout_ms,
        )
        if result == _WC.WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired(
                cmd=f"Sandbox process {self.pid}",
                timeout=timeout or 0,
            )
        if result != _WAIT_OBJECT_0:
            raise OSError(
                f"WaitForSingleObject failed: error={ctypes.get_last_error()}",
            )
        return self._finish()

    def _finish(self) -> int:
        kernel32 = _get_kernel32()
        exit_code = ctypes.wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(
            self._process_handle,
            ctypes.byref(exit_code),
        ):
            raise OSError(
                f"GetExitCodeProcess failed: error={ctypes.get_last_error()}",
            )
        self.returncode = int(exit_code.value)
        if self._job_handle:
            kernel32.CloseHandle(self._job_handle)
        kernel32.CloseHandle(self._process_handle)
        self._job_handle = None
        self._process_handle = None
        return self.returncode


def _spawn_managed_process_in_appcontainer(
    command: Sequence[str],
    container_sid: str,
    capabilities: List[str],
    cwd: str,
    env: Dict[str, str],
    log_handle: IO[str] | IO[bytes],
    stdin_handle: IO[bytes] | None = None,
) -> WindowsSandboxProcess:
    # pylint: disable=too-many-statements
    """Create a suspended AppContainer process inside a kill-on-close job."""
    import msvcrt

    kernel32 = _get_kernel32()
    (
        app_container_psid,
        cap_psids,
        _sec_cap,
        attr_list,
        _attr_list_buffer,
    ) = _setup_security_capabilities(kernel32, container_sid, capabilities)
    windows_log_handle = msvcrt.get_osfhandle(log_handle.fileno())
    os.set_handle_inheritable(windows_log_handle, True)
    windows_input_handle = (
        msvcrt.get_osfhandle(stdin_handle.fileno()) if stdin_handle else None
    )
    if windows_input_handle is not None:
        os.set_handle_inheritable(windows_input_handle, True)
    si_ex = _STARTUPINFOEXW()
    si_ex.StartupInfo.cb = ctypes.sizeof(si_ex)
    si_ex.StartupInfo.dwFlags = _WC.STARTF_USESTDHANDLES
    si_ex.StartupInfo.hStdInput = windows_input_handle
    si_ex.StartupInfo.hStdOutput = windows_log_handle
    si_ex.StartupInfo.hStdError = windows_log_handle
    si_ex.lpAttributeList = attr_list
    environment = "\x00".join(
        f"{key}={value}" for key, value in sorted(env.items())
    )
    env_block = ctypes.create_unicode_buffer(f"{environment}\x00\x00")
    command_line = ctypes.create_unicode_buffer(
        subprocess.list2cmdline(list(command)),
    )
    process_info = _PROCESS_INFORMATION()
    flags = (
        _EXTENDED_STARTUPINFO_PRESENT
        | _WC.CREATE_UNICODE_ENVIRONMENT
        | _WC.CREATE_NO_WINDOW
        | _WC.CREATE_SUSPENDED
    )
    try:
        created = kernel32.CreateProcessW(
            None,
            command_line,
            None,
            None,
            True,
            flags,
            ctypes.cast(env_block, ctypes.c_void_p),
            ctypes.c_wchar_p(cwd),
            ctypes.byref(si_ex),
            ctypes.byref(process_info),
        )
    finally:
        os.set_handle_inheritable(windows_log_handle, False)
        if windows_input_handle is not None:
            os.set_handle_inheritable(windows_input_handle, False)
        kernel32.DeleteProcThreadAttributeList(attr_list)
        kernel32.LocalFree(app_container_psid)
        for psid in cap_psids:
            kernel32.LocalFree(psid)
    if not created:
        raise OSError(
            f"CreateProcessW failed: error={ctypes.get_last_error()}",
        )
    job_handle = _create_job_object()
    if not job_handle:
        kernel32.TerminateProcess(process_info.hProcess, 1)
        kernel32.CloseHandle(process_info.hThread)
        kernel32.CloseHandle(process_info.hProcess)
        raise OSError("Unable to create a kill-on-close Windows Job Object")
    if not kernel32.AssignProcessToJobObject(
        job_handle,
        process_info.hProcess,
    ):
        error = ctypes.get_last_error()
        kernel32.TerminateProcess(process_info.hProcess, 1)
        kernel32.CloseHandle(job_handle)
        kernel32.CloseHandle(process_info.hThread)
        kernel32.CloseHandle(process_info.hProcess)
        raise OSError(f"AssignProcessToJobObject failed: error={error}")
    if kernel32.ResumeThread(process_info.hThread) == 0xFFFFFFFF:
        error = ctypes.get_last_error()
        kernel32.TerminateJobObject(job_handle, 1)
        kernel32.CloseHandle(job_handle)
        kernel32.CloseHandle(process_info.hThread)
        kernel32.CloseHandle(process_info.hProcess)
        raise OSError(f"ResumeThread failed: error={error}")
    kernel32.CloseHandle(process_info.hThread)
    return WindowsSandboxProcess(
        int(process_info.dwProcessId),
        process_info.hProcess,
        job_handle,
    )


async def _wait_and_read_process(
    process_handle: ctypes.wintypes.HANDLE,
    stdout_handle: ctypes.wintypes.HANDLE,
    stderr_handle: ctypes.wintypes.HANDLE,
    timeout_seconds: int,
) -> Tuple[int, str, str, bool]:
    """Waits for process completion and reads pipe output.

    Drains stdout/stderr in parallel with the process wait. Terminates
    the process on timeout.

    Args:
        process_handle: Handle to the child process.
        stdout_handle: Read end of the stdout pipe.
        stderr_handle: Read end of the stderr pipe.
        timeout_seconds: Maximum seconds to wait.

    Returns:
        Tuple of ``(exit_code, stdout, stderr, timed_out)``.
    """
    kernel32 = _get_kernel32()
    loop = asyncio.get_event_loop()

    def _drain_stdout():
        return _read_pipe(stdout_handle, kernel32)

    def _drain_stderr():
        return _read_pipe(stderr_handle, kernel32)

    def _wait_process():
        timeout_ms = timeout_seconds * 1000
        result = kernel32.WaitForSingleObject(process_handle, timeout_ms)
        timed_out = result == _WC.WAIT_TIMEOUT
        if timed_out:
            kernel32.TerminateProcess(process_handle, 1)
            kernel32.WaitForSingleObject(process_handle, 5000)
        return timed_out

    waiter = loop.run_in_executor(None, _wait_process)
    stdout = loop.run_in_executor(None, copy_context().run, _drain_stdout)
    stderr = loop.run_in_executor(None, copy_context().run, _drain_stderr)
    workers = asyncio.gather(waiter, stdout, stderr, return_exceptions=True)
    try:
        try:
            await asyncio.shield(workers)
        except asyncio.CancelledError:
            # Do not close handles out from under the native wait/read calls.
            if not workers.done():
                kernel32.TerminateProcess(process_handle, 1)
                await run_async_to_completion(workers)
            raise
        # Propagate errors only once all three workers have relinquished
        # their handles.
        timed_out = waiter.result()
        stdout_data = stdout.result()
        stderr_data = stderr.result()
        exit_code = ctypes.wintypes.DWORD(0)
        kernel32.GetExitCodeProcess(process_handle, ctypes.byref(exit_code))
        return (
            exit_code.value,
            _decode_pipe_output(stdout_data),
            _decode_pipe_output(stderr_data),
            timed_out,
        )
    finally:
        kernel32.CloseHandle(stdout_handle)
        kernel32.CloseHandle(stderr_handle)
        kernel32.CloseHandle(process_handle)


# ═══════════════════════════════════════════════════════════════════════════
# Sandbox reuse (fingerprint + metadata)
# ═══════════════════════════════════════════════════════════════════════════


def _compute_acl_fingerprint(config: SandboxConfig) -> str:
    """Computes a deterministic hash of ACL-relevant configuration.

    Used to derive a stable container name for profile reuse across
    invocations with identical sandbox constraints.

    Args:
        config: Sandbox configuration.

    Returns:
        16-character hex fingerprint string.
    """
    python_dir = _get_python_install_dir()
    data = {
        "workspace_dir": os.path.normpath(config.workspace_dir),
        "deny_paths": sorted(
            os.path.normpath(os.path.expanduser(p)) for p in config.deny_paths
        ),
        "mounts": sorted(
            (os.path.normpath(m.path), m.writable, m.executable)
            for m in config.mounts
        ),
        "network_allow": sorted(config.network_allow),
        "python_dir": os.path.normpath(python_dir) if python_dir else None,
    }
    return hashlib.sha256(
        json.dumps(data, sort_keys=True).encode(),
    ).hexdigest()[:16]


def _find_reusable_container(
    container_name: str,
) -> Optional[str]:
    """Checks if an AppContainer profile already exists.

    Args:
        container_name: Profile name to look up.

    Returns:
        SID string if the profile exists, None otherwise.
    """
    try:
        userenv = _get_userenv()
        sid = _get_appcontainer_sid(container_name)
        if not sid:
            return None
        path_ptr = ctypes.c_wchar_p()
        hr = userenv.GetAppContainerFolderPath(
            ctypes.c_wchar_p(sid),
            ctypes.byref(path_ptr),
        )
        if hr != 0:
            return None
        ctypes.windll.ole32.CoTaskMemFree(path_ptr)
    except OSError:
        return None
    return sid


def _save_container_metadata(
    state_dir: Path,
    container_name: str,
    sid: str,
    workspace_dir: str,
    acl_manifest: Optional[Dict[str, Any]] = None,
    *,
    pending: bool = False,
) -> Tuple[dict, Path]:
    """Persists AppContainer metadata for the cleanup script.

    Args:
        state_dir: Base state directory (``~/.qwenpaw``).
        container_name: AppContainer profile name.
        sid: Container SID string.
        workspace_dir: Workspace directory path.
        acl_manifest: Optional dict of granted/denied paths.
        pending: Whether ACL setup is incomplete.
    """
    containers_dir = state_dir / "containers"
    containers_dir.mkdir(parents=True, exist_ok=True)

    meta: Dict[str, Any] = {
        "container_name": container_name,
        "sid": sid,
        "workspace_dir": workspace_dir,
        "owner_pid": os.getpid(),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if acl_manifest is not None:
        meta["acl_manifest"] = acl_manifest

    meta_file = containers_dir / f"{container_name}.json"
    meta["acl_pending"] = pending
    acl.save_record(meta, meta_file, create=pending)
    return meta, meta_file


# ═══════════════════════════════════════════════════════════════════════════
# WindowsAppContainerSandbox class
# ═══════════════════════════════════════════════════════════════════════════


class WindowsAppContainerSandbox(WindowsSandboxBase):
    """Windows AppContainer sandbox providing native process isolation.

    Filesystem access is controlled via Win32 API ACLs on the
    AppContainer SID. Network access is controlled via AppContainer
    capabilities.

    Only used when ``allow_read_all=False``. Raises ``ValueError``
    if instantiated with ``allow_read_all=True``.

    Lifecycle:
        ``__aenter__``: Creates or reuses an AppContainer profile and
            applies filesystem ACLs (only on first creation).
            Shared roots such as the profile and AppData are rejected
            even for read-only mounts. Use scoped subdirectories instead.
            Setup errors abort launch and leave incomplete ACL manifests
            available for cleanup if rollback fails.
        ``execute``: Launches a command with the AppContainer security
            token.
        ``__aexit__`` / ``stop``: Terminates any running child process.
            The AppContainer profile is preserved for reuse.
    """

    def __init__(self, config: SandboxConfig):
        if config.allow_read_all:
            raise ValueError(
                "WindowsAppContainerSandbox (AppContainer"
                " backend) does not support"
                " allow_read_all=True — it would require"
                " granting read access "
                "on a large set of system directories. Use "
                "WindowsElevatedSandbox (the allow_read_all=True backend) "
                "instead, or let create_sandbox() pick the right backend.",
            )
        super().__init__(config)
        self._process_id: Optional[int] = None
        self._container_name: Optional[str] = None
        self._container_sid: Optional[str] = None
        self._lease = ExitStack()
        self._commands: set[asyncio.Task] = set()
        self._state_dir = (
            Path(os.environ.get("USERPROFILE", os.path.expanduser("~")))
            / ".qwenpaw"
        )

    async def __aenter__(self):
        """Sets up the AppContainer sandbox (creates or reuses a profile)."""
        if not _is_admin():
            print(
                "[QwenPaw Sandbox] WARNING: Not running as administrator. "
                "Sandbox ACL setup may fail.",
            )

        plan = _plan_acls(self._config, self._state_dir)
        fingerprint = _compute_acl_fingerprint(self._config)
        self._container_name = f"qwenpaw_{fingerprint[:12]}"

        metadata = (
            self._state_dir / "containers" / f"{self._container_name}.json"
        )
        created_sid = None
        if not metadata.exists():
            print(
                "[QwenPaw Sandbox] Initializing new sandbox "
                "(first run may take longer due to ACL setup)...",
            )
            created_sid = await asyncio.to_thread(
                self._create_locked,
                metadata,
                plan,
            )

        # Revalidate even after creation: cleanup may have won the interval
        # between releasing the exclusive lock and acquiring shared access.
        with ExitStack() as lease:
            lease.enter_context(acl.profile_lock(metadata, shared=True))
            sid = created_sid or _find_reusable_container(self._container_name)
            try:
                snapshot = metadata.read_bytes()
                meta = json.loads(snapshot)
                paths, expected = acl.validate_record(meta, metadata)
                if not sid or meta["acl_pending"] or meta["sid"] != sid:
                    raise ValueError("Profile unavailable or pending cleanup")
                manifest = dict(_acl_manifest(plan), file_ids=expected)
                if meta["acl_manifest"] != manifest:
                    raise ValueError("AppContainer ACL plan changed")
                with acl.open_targets(paths, expected):
                    # Also detect a non-cooperating legacy writer.
                    if metadata.read_bytes() != snapshot:
                        raise ValueError("AppContainer record changed")
            except ValueError as exc:
                raise OSError("Incomplete AppContainer ACL setup") from exc
            self._lease = lease.pop_all()
            self._container_sid = sid
        if created_sid:
            print(
                f"[QwenPaw Sandbox] Sandbox '{self._container_name}' "
                "initialized successfully.",
            )
        else:
            print(
                f"[QwenPaw Sandbox] Reusing existing sandbox "
                f"'{self._container_name}'.",
            )
        logger.debug(
            "Using AppContainer '%s' (sid=%s, fingerprint=%s)",
            self._container_name,
            self._container_sid,
            fingerprint,
        )
        return self

    def _create_locked(self, metadata: Path, plan: _AclPlan) -> str:
        """Keep the lock in the worker even if the awaiter is cancelled."""
        with acl.profile_lock(metadata):
            if metadata.exists():
                raise FileExistsError("Concurrent AppContainer initialization")
            sid = _create_appcontainer_profile(
                metadata.stem,
                "QwenPaw Sandbox",
                "Sandboxed execution environment for QwenPaw",
            )
            self._initialize_acls(plan, sid)
            return sid

    def _initialize_acls(self, plan: _AclPlan, sid: str) -> None:
        """Keep manifest updates, writes and rollback in the same worker."""
        assert self._container_name is not None
        record = None
        try:
            with acl.open_targets(p for p, _, _ in plan) as (handles, ids):
                args = (
                    self._state_dir,
                    self._container_name,
                    sid,
                    plan[0][0],
                    dict(_acl_manifest(plan), file_ids=ids),
                )
                record = _save_container_metadata(*args, pending=True)
                _apply_all_acls(plan, sid, handles)
                _save_container_metadata(*args)
        except Exception:
            if record is None:
                _delete_appcontainer_profile(self._container_name)
            else:
                _cleanup_locked(*record)
            raise

    async def execute(
        self,
        cmd: str,
        cwd: Optional[str] = None,
    ) -> ExecutionResult:
        """Executes a command inside the AppContainer."""
        if not self._container_sid:
            await self.__aenter__()

        assert self._container_sid is not None
        start = time.monotonic()

        command = asyncio.create_task(
            self._run_command(cmd, cwd or self._config.workspace_dir),
        )
        self._commands.add(command)
        try:
            try:
                exit_code, stdout, stderr, timed_out = await command
            finally:
                self._commands.discard(command)

            duration_ms = int((time.monotonic() - start) * 1000)
            violation = self._detect_violation(exit_code, stdout, stderr)

            return ExecutionResult(
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                timed_out=timed_out,
                duration_ms=duration_ms,
                sandbox_violation=violation,
            )
        except OSError as e:
            duration_ms = int((time.monotonic() - start) * 1000)
            await self.stop()
            return ExecutionResult(
                exit_code=-1,
                stdout="",
                stderr=str(e),
                duration_ms=duration_ms,
            )
        except BaseException:
            await self.stop()
            raise

    async def _run_command(self, cmd: str, cwd: str):
        """Keep ownership of a late launch result until it can be disposed."""
        loop = asyncio.get_running_loop()
        sid = self._container_sid
        assert sid is not None
        capabilities = _compute_network_capabilities(self._config)
        env = self._build_base_env()

        def launch():
            return _create_process_in_appcontainer(
                cmd,
                sid,
                capabilities,
                cwd,
                env,
                shell_executable=self._config.shell_executable,
            )

        # A native CreateProcessW cannot be cancelled. Keep the executor
        # future itself so even a cancelled awaiter can retrieve its handles.
        worker = loop.run_in_executor(None, copy_context().run, launch)
        try:
            try:
                pid, proc, stdout, stderr = await run_async_to_completion(
                    worker,
                )
                self._process_handle = proc
                self._process_id = pid
                await watch_shell_process_async(pid)
            except BaseException:
                if not worker.cancelled() and worker.exception() is None:
                    _, proc, stdout, stderr = worker.result()
                    kernel = _get_kernel32()
                    with ExitStack() as cleanup:
                        for handle in (proc, stdout, stderr):
                            cleanup.callback(kernel.CloseHandle, handle)
                        kernel.TerminateProcess(proc, 1)
                        await run_async_to_completion(
                            loop.run_in_executor(
                                None,
                                kernel.WaitForSingleObject,
                                proc,
                                _INFINITE,
                            ),
                        )
                raise
            # Ownership transfers to the waiter, which drains before closing.
            return await _wait_and_read_process(
                proc,
                stdout,
                stderr,
                self._config.timeout_seconds,
            )
        finally:
            self._process_handle = None

    @property
    def container_name(self) -> str:
        """Return the initialized AppContainer profile name."""
        if self._container_name is None:
            raise RuntimeError("AppContainer sandbox is not initialized")
        return self._container_name

    @property
    def container_sid(self) -> str:
        """Return the initialized AppContainer profile SID."""
        if self._container_sid is None:
            raise RuntimeError("AppContainer sandbox is not initialized")
        return self._container_sid

    def spawn_process(
        self,
        command: Sequence[str],
        *,
        cwd: str,
        env: Dict[str, str],
        log_handle: IO[str] | IO[bytes],
        stdin_handle: IO[bytes] | None = None,
    ) -> WindowsSandboxProcess:
        """Start a long-running process in a kill-on-close Job Object."""
        if self._container_sid is None:
            raise RuntimeError("AppContainer sandbox is not initialized")
        return _spawn_managed_process_in_appcontainer(
            command,
            self._container_sid,
            _compute_network_capabilities(self._config),
            cwd,
            env,
            log_handle,
            stdin_handle,
        )

    async def stop(self) -> None:
        """Terminates any running child process.

        Does NOT delete the AppContainer profile (preserved for reuse).
        """
        commands = list(self._commands)
        for command in commands:
            command.cancel()
        try:
            if commands:
                await run_async_to_completion(
                    asyncio.gather(*commands, return_exceptions=True),
                )
        finally:
            if all(task.done() for task in self._commands):
                self._container_sid = None
                self._lease.close()

    async def __aexit__(self, exc_type, exc, tb):
        await self.stop()

    async def destroy(self) -> None:
        """Remove an exclusively owned ephemeral profile and its ACLs."""
        await self.stop()
        if self._container_name is None:
            return
        metadata = (
            self._state_dir / "containers" / f"{self._container_name}.json"
        )
        if metadata.is_file():
            await asyncio.to_thread(
                _cleanup_single_container,
                json.loads(metadata.read_text(encoding="utf-8")),
                metadata,
            )


# ═══════════════════════════════════════════════════════════════════════════
# Shutdown cleanup
# ═══════════════════════════════════════════════════════════════════════════

_state_dir = (
    Path(os.environ.get("USERPROFILE", os.path.expanduser("~"))) / ".qwenpaw"
)


def _cleanup_single_container(meta: dict, meta_file: Path) -> None:
    """Keep the original manifest on any identity, ACL or profile failure."""
    try:
        with acl.profile_lock(meta_file):
            # Shutdown may have inspected the owner before acquiring the lock.
            current = json.loads(meta_file.read_text(encoding="utf-8"))
            if current != meta:
                raise ValueError("AppContainer record changed")
            _cleanup_locked(current, meta_file)
    except (OSError, ValueError) as exc:
        logger.warning("Preserving AppContainer record %s: %s", meta_file, exc)


def _cleanup_locked(meta: dict, meta_file: Path) -> None:
    """Run cleanup or setup rollback with exclusive profile ownership."""
    try:
        acl.cleanup(meta, meta_file)
        if not _delete_appcontainer_profile(meta["container_name"]):
            raise OSError("Profile deletion failed")
        meta_file.unlink()
    except (OSError, ValueError) as exc:
        logger.warning("Preserving AppContainer record %s: %s", meta_file, exc)


def shutdown_cleanup(*, log_progress: bool = True) -> None:
    """Clean containers, silencing the entire sandbox call chain at exit."""
    with (
        cleanup_logging(log_progress),
        cleanup_errors(
            logger,
            "Unexpected sandbox shutdown failure",
        ),
    ):
        _shutdown_cleanup(log_progress=log_progress)


def _shutdown_cleanup(*, log_progress: bool) -> None:
    """Destroys AppContainer sandboxes owned by this process or orphaned.

    Iterates metadata files under ``~/.qwenpaw/containers/``, skips
    containers whose owner process is still alive, and cleans up the
    rest.
    """
    containers_dir = _state_dir / "containers"
    if not containers_dir.exists() or not list(containers_dir.glob("*.json")):
        return

    my_pid = os.getpid()

    for meta_file in containers_dir.glob("*.json"):
        with cleanup_errors(logger, "Failed to clean metadata %s", meta_file):
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                raise ValueError("Sandbox metadata must be an object")
            owner_pid = meta.get("owner_pid")
            if owner_pid is not None and (
                not isinstance(owner_pid, int)
                or isinstance(owner_pid, bool)
                or owner_pid <= 0
            ):
                raise ValueError("Invalid sandbox owner PID")

            if owner_pid is not None and owner_pid != my_pid:
                if _is_pid_alive(owner_pid):
                    if log_progress:
                        logger.debug(
                            "Skipping container %s — owner pid %d still alive",
                            meta.get("container_name", "?"),
                            owner_pid,
                        )
                    continue

            container_name = meta.get("container_name", "")
            if container_name:
                if log_progress:
                    logger.info("Cleaning AppContainer: %s", container_name)
                _cleanup_single_container(meta, meta_file)

    if containers_dir.exists() and not list(containers_dir.glob("*.json")):
        try:
            containers_dir.rmdir()
        except OSError:
            pass


# Logging streams (including pytest capture) may already be closed at exit.
# Keep cleanup active, but omit routine progress messages from this callback.
atexit.register(shutdown_cleanup, log_progress=False)
