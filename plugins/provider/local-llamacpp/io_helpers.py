# -*- coding: utf-8 -*-
"""Blocking local I/O and bounded native process shutdown."""

import asyncio
import logging
import os
import select
import signal
import socket
import subprocess
import sys
import time

logger = logging.getLogger(__name__)

if sys.platform.startswith("linux"):
    import ctypes

    # Resolve prctl once, in the parent. Doing the attribute lookup inside the
    # child costs several times more under load: at 96 busy threads the
    # per-fork worst case went from 0.008s to 0.126s with the lookup and came
    # back to 0.016s when the pointer was taken up front.
    _LIBC = ctypes.CDLL("libc.so.6", use_errno=True)
    _PRCTL = _LIBC.prctl
    _PR_SET_PDEATHSIG = 1

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _JobBasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _JobIoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JobExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JobBasicLimitInformation),
            ("IoInfo", _JobIoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]


# Keep the actual waits and the provider's enclosing deadline on one policy.
# Downloads stop their process before joining the monitor; server shutdown
# has a separate graceful-exit and forced-exit phase.
DOWNLOAD_PROCESS_WAIT_SECONDS = 2.0
DOWNLOAD_MONITOR_WAIT_SECONDS = 2.0
SERVER_GRACE_SECONDS = 5.0
SERVER_KILL_SECONDS = 3.0

# A Linux /proc start time is quantised to one 10 ms clock tick. A 50 ms
# window spans several ticks, so a pid reused by a process started in a later
# tick could still compare equal. Keep the tolerance below one tick: it only
# absorbs float serialisation, and the pidfd/handle remains the authority once
# a signal is sent.
_PID_IDENTITY_SECONDS = 0.001
DOWNLOAD_CLOSE_SECONDS = (
    2 * DOWNLOAD_PROCESS_WAIT_SECONDS + DOWNLOAD_MONITOR_WAIT_SECONDS
)
SERVER_CLOSE_SECONDS = SERVER_GRACE_SECONDS + SERVER_KILL_SECONDS
# Independent stops run concurrently. Reserve another 2s for executor handoff,
# log-task cancellation and final bookkeeping; slow I/O still hits this guard
# and leaves ownership intact for a retry rather than claiming quiescence.
PROVIDER_CLOSE_SECONDS = (
    max(DOWNLOAD_CLOSE_SECONDS, SERVER_CLOSE_SECONDS) + 2.0
)


async def finish(operation):
    """Wait for completion before propagating caller cancellation."""
    task = asyncio.ensure_future(operation)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
        except BaseException:
            if not cancelled:
                raise
            break
    if cancelled:
        try:
            task.result()
        except BaseException:
            pass
        raise asyncio.CancelledError
    return task.result()


async def run_io(operation, *args, **kwargs):
    return await finish(asyncio.to_thread(operation, *args, **kwargs))


class ServerJob:
    """Keep llama-server from outliving this process.

    The server is started with ``CREATE_NO_WINDOW`` alone — no new process
    group and no job — so a crash or a forced kill of the provider tells the
    server nothing: it keeps its port and its memory, and the next start
    launches another one. A few restarts are enough to exhaust RAM (#8830).

    A job with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` hands that decision to
    the kernel: when this process's last job handle goes away — on any exit
    path, ``TerminateProcess`` included — every member is terminated. One job
    per backend: the handle is released once a stop succeeds, and the next
    start creates a fresh one, so a start/reload cycle cannot pile them up.

    POSIX is a no-op here: ``start_new_session`` gives the server its own
    process group, ``stop_server`` signals that group, and on Linux the child
    also arms ``PR_SET_PDEATHSIG`` so a ``SIGKILL`` of the provider takes it
    down. macOS has neither, so a hard kill of the provider there still
    orphans the server.
    """

    def __init__(self) -> None:
        self._handle = None

    def assign(self, process: subprocess.Popen) -> None:
        """Put *process* in the job, creating the job on first use."""
        if os.name != "nt":
            return
        # A real Popen carries the handle; test doubles and exotic launchers
        # may not, and a missing handle is not worth failing a start over.
        handle = getattr(process, "_handle", None)
        if handle is None:
            logger.debug(
                "No process handle on %r; the server job is skipped",
                process,
            )
            return
        if self._handle is None and not self._create():
            return
        if not _KERNEL32.AssignProcessToJobObject(
            self._handle,
            wintypes.HANDLE(int(handle)),
        ):
            logger.warning(
                "Could not put llama-server (pid %s) in its job; it may outlive "
                "a crash: %s",
                process.pid,
                ctypes.get_last_error(),
            )

    def assign_pid(
        self,
        pid: int,
        expected_started_at: float | None = None,
    ) -> bool:
        """Put an already-running server in the job, by pid.

        Adopting a server left behind by an earlier run means there is no
        ``Popen`` to take a handle from, so the handle is opened by pid
        instead. Without this the adopted process stays outside the job and
        the protection this class exists for does not cover it: it would
        outlive the next crash just like the original orphan did.

        A pid can be reused between the probe and ``OpenProcess``. Binding the
        new process would put an unrelated thing in the job, and closing the
        job would then terminate it. ``expected_started_at`` is compared
        against the handle's own creation time, so a handle that names a
        different process is never bound. Returns whether the process is now
        in the job.
        """
        if os.name != "nt":
            # No job on POSIX: the process group and PDEATHSIG cover it.
            return True
        if pid <= 0:
            return False
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        process_set_quota = 0x0100
        process_terminate = 0x0001
        process_query_limited_information = 0x1000
        handle = kernel32.OpenProcess(
            process_set_quota
            | process_terminate
            | process_query_limited_information,
            False,
            pid,
        )
        if not handle:
            logger.warning(
                "Could not open the adopted llama-server (pid %s) to bind it "
                "to its job; it may outlive a crash: %s",
                pid,
                ctypes.get_last_error(),
            )
            return False
        try:
            if expected_started_at is not None:
                created_at = _windows_creation_time(kernel32, handle)
                if created_at is None or (
                    abs(created_at - expected_started_at)
                    > _PID_IDENTITY_SECONDS
                ):
                    logger.warning(
                        "Not binding pid %s to its job: it is no longer the "
                        "adopted llama-server",
                        pid,
                    )
                    return False
            if self._handle is None and not self._create():
                return False
            if not _KERNEL32.AssignProcessToJobObject(
                self._handle,
                wintypes.HANDLE(handle),
            ):
                logger.warning(
                    "Could not put the adopted llama-server (pid %s) in its "
                    "job; it may outlive a crash: %s",
                    pid,
                    ctypes.get_last_error(),
                )
                return False
            return True
        finally:
            kernel32.CloseHandle(handle)

    def close(self) -> None:
        """Close the job. On Windows this terminates every member."""
        if self._handle is None:
            return
        _KERNEL32.CloseHandle(self._handle)
        self._handle = None

    def _create(self) -> bool:
        handle = _KERNEL32.CreateJobObjectW(None, None)
        if not handle:
            logger.warning(
                "Could not create a job for llama-server; it may outlive a "
                "crash: %s",
                ctypes.get_last_error(),
            )
            return False
        info = _JobExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = (
            _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        if not _KERNEL32.SetInformationJobObject(
            handle,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            logger.warning(
                "Could not make the llama-server job kill-on-close; it may "
                "outlive a crash: %s",
                ctypes.get_last_error(),
            )
            _KERNEL32.CloseHandle(handle)
            return False
        self._handle = handle
        return True


def create_server_job() -> ServerJob:
    """Return the job that binds llama-server's lifetime to this process."""
    return ServerJob()


if sys.platform.startswith("linux"):

    def _make_pdeathsig_hook(parent_pid: int):
        """Build the hook that binds this child's lifetime to *parent_pid*.

        Runs between fork and exec, so it stays to what cannot deadlock:
        threads that held locks at fork time are not in this process, and
        anything fancy here is how the documented ``preexec_fn`` deadlock
        starts. That is two kernel calls, not one — arm the signal, then read
        the parent — and the order matters. Arming first means a provider dying
        in between is still covered: the signal is already in place, and the
        pid read that follows sees the change and exits on the spot instead of
        running with a parent that will never be signalled.

        The pid compared against is the one captured before ``Popen``, not
        ``1``. ``1`` only means "orphaned" when the original parent died: a
        provider that is itself PID 1 (containers, some init setups) would make
        every child exit instantly, and a provider killed before the child
        armed its signal leaves the child adopted by some *other* supervisor,
        whose pid is not 1 — that child would run on unsupervised.
        """

        def _die_with_parent() -> None:
            _PRCTL(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
            if os.getppid() != parent_pid:
                os._exit(1)

        return _die_with_parent

    _PDEATHSIG_FACTORY = _make_pdeathsig_hook
else:
    _PDEATHSIG_FACTORY = None


def process_options():
    """Bind the child's lifetime to ours and hide consoles where needed.

    Windows: a kill-on-close job object (see ServerJob) plus no console.
    Linux: PR_SET_PDEATHSIG, since a SIGKILL of the provider skips every
    cleanup path we have. macOS has no such knob, so it stays a no-op there
    and relies on start_new_session + the process-group signal.
    """
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    options = {"start_new_session": True}
    if _PDEATHSIG_FACTORY is not None:
        # ``getpid`` here runs in the provider, before the fork, so the hook
        # compares against the pid the child is actually supposed to have.
        options["preexec_fn"] = _PDEATHSIG_FACTORY(os.getpid())
    return options


def stop_server(
    process,
    graceful_timeout=SERVER_GRACE_SECONDS,
    kill_timeout=SERVER_KILL_SECONDS,
):
    """Reap the server, retaining ownership if bounded shutdown fails."""
    for sig, timeout in (
        (signal.SIGTERM, graceful_timeout),
        (signal.SIGKILL if os.name != "nt" else None, kill_timeout),
    ):
        if process.poll() is not None:
            return
        try:
            if os.name != "nt":
                os.killpg(os.getpgid(process.pid), sig)
            elif sig == signal.SIGTERM:
                process.terminate()
            else:
                process.kill()
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=timeout)
            return
        except subprocess.TimeoutExpired:
            pass
    raise RuntimeError("llama.cpp did not exit")


def pid_is_alive(pid):
    """Say whether *pid* still names a running process.

    ``os.kill(pid, 0)`` is the POSIX idiom but on Windows it *terminates* the
    target regardless of the signal, so this checks the handle's exit code
    there instead.
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        process_query_limited_information = 0x1000
        still_active = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.OpenProcess(
            process_query_limited_information,
            False,
            pid,
        )
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def process_started_at(pid):
    """Return when *pid* was created, in epoch seconds, or ``None``.

    A pid alone does not identify a process: Windows and Linux both reuse the
    number once the previous holder exits. Comparing this value against the
    time recorded when the server started is what tells "our server" from "an
    unrelated process that inherited its pid".
    """
    try:
        import psutil
    except ImportError:
        return None
    try:
        return psutil.Process(pid).create_time()
    except (psutil.Error, OSError):
        return None


def pidfd_is_alive(pidfd):
    """Say whether the process behind *pidfd* is still running.

    A pidfd becomes readable when the process exits. Polling it is bound to
    the process object opened earlier, so it cannot be fooled by a pid that
    was reused while the creation-time value stayed the same.
    """
    if pidfd is None:
        return False
    try:
        poller = select.poll()
        poller.register(pidfd, select.POLLIN)
        return not poller.poll(0)
    except (OSError, ValueError):
        return False


def process_server_token(pid):
    """Return the server nonce in *pid*'s environment, or ``None``.

    A creation time is quantised to one Linux clock tick, so two processes that
    reused a pid inside the same tick can carry the same timestamp. The nonce
    is written into the server's environment by this backend and is not
    inherited by an unrelated process that merely reused the number.
    """
    try:
        import psutil
    except ImportError:
        return None
    try:
        process = psutil.Process(pid)
        return process.environ().get("QWENPAW_LLAMA_SERVER_TOKEN")
    except (psutil.Error, OSError):
        return None


def has_stable_process_reference():
    """Say whether this host *offers* a reference bound to a process object.

    A bare pid is only a number: between reading the creation time and calling
    ``os.kill`` the number can be reused, and the signal then reaches a process
    nobody verified. Windows gets a handle from ``OpenProcess`` and Linux a
    pidfd from ``pidfd_open``; both stay bound to the object they name. Where
    neither exists (macOS, older Linux) adoption is refused rather than
    accepted with a check that cannot cover the gap.

    This only answers whether the API is present. Presence is not success: the
    kernel can still refuse the call (``ENOSYS`` on an old kernel). Adoption
    therefore also opens the reference with :func:`open_process_reference` and
    refuses the record when that fails.
    """
    if os.name == "nt":
        return True
    return hasattr(os, "pidfd_open") and hasattr(
        signal,
        "pidfd_send_signal",
    )


class ProcessReferenceUnavailable(RuntimeError):
    """The process cannot be addressed by a reference that survives reuse."""


def open_process_reference(pid):
    """Open a pidfd bound to *pid*, or return ``None`` when unavailable.

    A pidfd keeps naming the process it was opened for even after the number is
    reused, so it is the only safe handle for a signal that is not already
    holding one. ``None`` means "this host cannot give such a handle" — the
    caller must not fall back to the bare pid.
    """
    opener = getattr(os, "pidfd_open", None)
    if not callable(opener):
        return None
    try:
        # pylint: disable=not-callable
        return opener(pid)
    except OSError:
        return None


def close_process_reference(fd) -> None:
    """Release a pidfd, ignoring an already-closed descriptor."""
    if fd is None:
        return
    try:
        os.close(fd)
    except OSError:
        pass


def server_owns_port(port, pid, host="127.0.0.1"):
    """Say whether *pid* is the process listening on *port* at *host*.

    ``True`` — the listening socket belongs to *pid*.
    ``False`` — the process holds no socket for that address; the record
    describes a server that is no longer the one answering there.
    ``None`` — the answer cannot be established here (psutil absent, or the OS
    refuses to enumerate this process's sockets). Callers must not read that as
    a denial: an unverifiable ownership is not the same as a proven mismatch.

    The lookup is scoped to the candidate process. Enumerating every socket on
    the host needs root on macOS, which made adoption always refuse there. The
    address must match exactly: the probe is fixed to 127.0.0.1 and this plugin
    only ever binds 127.0.0.1, so an IPv6 or wildcard listener on the same port
    is a different process answering a different address.
    """
    try:
        import psutil
    except ImportError:
        return None
    try:
        process = psutil.Process(pid)
        enumerate_connections = (
            getattr(
                process,
                "net_connections",
                None,
            )
            or process.connections
        )
        connections = enumerate_connections(kind="tcp")
    except (psutil.Error, OSError):
        return None
    for connection in connections:
        if connection.status != psutil.CONN_LISTEN:
            continue
        if not connection.laddr or connection.laddr.port != port:
            continue
        if connection.family != socket.AF_INET:
            continue
        if connection.laddr.ip != host:
            continue
        return True
    return False


def stop_server_by_pid(
    pid,
    graceful_timeout=SERVER_GRACE_SECONDS,
    kill_timeout=SERVER_KILL_SECONDS,
    expected_started_at=None,
    pidfd=None,
):
    """Reap a server this process holds no ``Popen`` for.

    The adopted case: the pid came from a record written by an earlier run, so
    there is nothing to ``wait`` on. Signalling the bare pid rather than a group
    is deliberate — the record cannot prove the process still leads the group it
    was started in, and signalling a recycled group id could reach unrelated
    processes.

    A pid is only a number: once the server exits the number can belong to
    another process, and that process must not receive the second signal. On
    Windows the kill and the wait both go through a handle to one process
    object, so a recycled pid cannot be addressed. On POSIX the signals go
    through a pidfd bound to that process — the one the caller opened at
    adoption, or one opened here. When neither is possible this raises
    :class:`ProcessReferenceUnavailable` instead of returning successfully:
    "could not stop it" is not "it is gone", and the caller must keep the
    record so the next run still knows the server exists.
    """
    if pid <= 0:
        raise ValueError(f"refusing to stop an invalid pid: {pid}")

    if os.name == "nt":
        _stop_windows_pid(pid, kill_timeout, expected_started_at)
        return

    opened_here = False
    if pidfd is None:
        pidfd = open_process_reference(pid)
        opened_here = pidfd is not None
    if pidfd is not None:
        try:
            _stop_through_pidfd(
                pid,
                pidfd,
                expected_started_at,
                graceful_timeout,
                kill_timeout,
            )
            return
        finally:
            if opened_here:
                close_process_reference(pidfd)

    if expected_started_at is not None:
        # Without a pidfd the only signal left would address a bare pid —
        # exactly the window this function exists to avoid: the number can be
        # reused between the check and the kill.
        raise ProcessReferenceUnavailable(
            f"cannot stop pid {pid}: no pidfd is available on this host",
        )

    def wait_gone(timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not pid_is_alive(pid):
                return True
            time.sleep(0.1)
        return not pid_is_alive(pid)

    for sig, timeout in (
        (signal.SIGTERM, graceful_timeout),
        (signal.SIGKILL, kill_timeout),
    ):
        if not pid_is_alive(pid):
            return
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return
        if wait_gone(timeout):
            return
    raise RuntimeError("llama.cpp did not exit")


def _stop_through_pidfd(
    pid,
    pidfd,
    expected_started_at,
    graceful_timeout,
    kill_timeout,
):
    """Signal and wait through a pidfd, after confirming who it names.

    A pidfd opened after the pid was reused already names the wrong process:
    it keeps both signals on that process, but that process is not the server.
    The creation time of the process the pid points at now must therefore
    match the recorded one before anything is signalled.
    """
    import select

    if expected_started_at is not None:
        current = process_started_at(pid)
        if current is None or (
            abs(current - expected_started_at) > _PID_IDENTITY_SECONDS
        ):
            return

    for sig, timeout in (
        (signal.SIGTERM, graceful_timeout),
        (signal.SIGKILL, kill_timeout),
    ):
        try:
            signal.pidfd_send_signal(pidfd, sig)
        except ProcessLookupError:
            return
        # ``select`` refuses descriptors at or above ``FD_SETSIZE`` (1024 on
        # Linux): a pidfd numbered that high raised ``ValueError`` inside the
        # graceful phase and the forced exit never ran. ``poll`` has no such
        # limit and a 0 timeout would block forever, hence the minimum of 1.
        poller = select.poll()
        poller.register(pidfd, select.POLLIN)
        if poller.poll(max(1, int(timeout * 1000))):
            return
    raise RuntimeError("llama.cpp did not exit")


def _stop_windows_pid(pid, timeout, expected_started_at=None):
    """Terminate and wait for *pid* through a handle to the process object.

    ``taskkill /PID`` resolves the number again at signal time, so a pid
    recycled between the caller's identity check and the kill receives the
    signal. ``OpenProcess`` gives a handle to one specific process object
    instead: the handle stays bound to it after it exits,
    ``WaitForSingleObject`` returns immediately then, and ``TerminateProcess``
    on a dead process does nothing.

    Opening the handle is itself a race: the number can be reused after the
    caller's check and before ``OpenProcess``. ``GetProcessTimes`` reads the
    creation time from the handle, so a handle that belongs to a different
    process object is recognised and left alone.
    """
    import ctypes
    from ctypes import wintypes

    process_terminate = 0x0001
    synchronize = 0x00100000
    process_query_limited_information = 0x1000
    wait_object_0 = 0
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    kernel32.GetProcessTimes.restype = wintypes.BOOL

    handle = kernel32.OpenProcess(
        process_terminate | synchronize | process_query_limited_information,
        False,
        pid,
    )
    if not handle:
        # Already exited, or access denied. Either way there is no handle to
        # the process the caller verified, so nothing is signalled.
        return
    try:
        if expected_started_at is not None:
            created_at = _windows_creation_time(kernel32, handle)
            if created_at is None or (
                abs(created_at - expected_started_at) > _PID_IDENTITY_SECONDS
            ):
                return
        kernel32.TerminateProcess(handle, 1)
        if (
            kernel32.WaitForSingleObject(handle, int(timeout * 1000))
            == wait_object_0
        ):
            return
        raise RuntimeError("llama.cpp did not exit")
    finally:
        kernel32.CloseHandle(handle)


def _windows_creation_time(kernel32, handle):
    """Creation time, in epoch seconds, of the process *handle* names."""
    import ctypes
    from ctypes import wintypes

    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    created = wintypes.FILETIME()
    exited = wintypes.FILETIME()
    kernel = wintypes.FILETIME()
    user = wintypes.FILETIME()
    if not kernel32.GetProcessTimes(
        handle,
        ctypes.byref(created),
        ctypes.byref(exited),
        ctypes.byref(kernel),
        ctypes.byref(user),
    ):
        return None
    ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
    # FILETIME counts 100 ns intervals since 1601-01-01; epoch is 1970-01-01.
    return ticks / 10_000_000 - 11_644_473_600


def stop_download(
    process,
    graceful_timeout=DOWNLOAD_PROCESS_WAIT_SECONDS,
    kill_timeout=DOWNLOAD_PROCESS_WAIT_SECONDS,
):
    """Terminate and reap a multiprocessing download worker."""
    if process.is_alive():
        process.terminate()
        process.join(timeout=graceful_timeout)
    if process.is_alive():
        process.kill()
        process.join(timeout=kill_timeout)
    if process.is_alive():
        raise RuntimeError("Download worker did not exit")
    process.join(timeout=0)
