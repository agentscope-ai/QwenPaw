# -*- coding: utf-8 -*-
"""Coordinate one background heartbeat per work session across CLI invocations."""

from contextlib import contextmanager, ExitStack
import errno
from hashlib import sha256
from http.client import HTTPException
import json
import os
from time import monotonic, sleep
from urllib.error import HTTPError

from . import PairingConflict


def write_atomic(path, text):
    pending = path.with_suffix(".new")
    pending.write_text(text, encoding="ascii")
    pending.replace(path)


@contextmanager
def locked(path, *, blocking=True):
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as error:
                    if error.errno not in {
                        errno.EACCES,
                        errno.EAGAIN,
                        errno.EDEADLK,
                    }:
                        raise
                    if not blocking:
                        yield None
                        return
                    sleep(0.05)
        else:
            import fcntl

            flags = (
                fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
            )
            try:
                fcntl.flock(handle, flags)
            except BlockingIOError:
                yield None
                return
        yield handle


class Heartbeat:
    def __init__(
        self,
        directory,
        site,
        project,
        session,
        report,
        interval,
        current_login,
    ):
        key = sha256(json.dumps([site, project, session]).encode()).hexdigest()
        self.directory = directory / "work-heartbeats" / key
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.control = self.directory / "control.lock"
        self.owner = self.directory / "worker.lock"
        self.state = self.directory / "state"
        self.pid_file = self.directory / "pid"
        self.session = session
        self.report = report
        self.interval = interval
        self.current_login = current_login

    def mode(self):
        try:
            return self.state.read_text(encoding="ascii")
        except FileNotFoundError:
            return ""

    def set_mode(self, mode):
        write_atomic(self.state, mode)

    def worker_pid(self):
        with locked(self.owner, blocking=False) as available:
            if available is not None:
                self.pid_file.unlink(missing_ok=True)
                return None
        return (
            self.registered_pid()
        )  # Zero means the process is still registering.

    def registered_pid(self):
        try:
            return int(self.pid_file.read_text(encoding="ascii"))
        except FileNotFoundError:
            return 0

    def ensure_worker(self, launch):
        pid = self.worker_pid()
        if pid:
            return pid
        process = launch() if pid is None else None
        deadline = monotonic() + 3
        while monotonic() < deadline:
            # Poll the registration file so a probe cannot block the new worker's lock.
            pid = self.registered_pid()
            if pid:
                return pid
            if (
                process is not None
                and process.poll() is not None
                and self.worker_pid() is None
            ):
                break
            sleep(0.025)
        if process is not None and process.poll() is None:
            process.terminate()
            process.wait()
        raise ValueError(
            "Could not start the CoBranch heartbeat process. Retry keepalive to reconnect it.",
        )

    def keepalive(self, launch):
        with locked(self.control):
            mode = self.mode()
            if mode != "waiting" and (
                mode != "running" or self.worker_pid() is None
            ):
                # A dead worker may have left a running marker after a terminal response.
                mode = self.report("heartbeat")["status"]
                if mode not in {"working", "waiting"}:
                    raise ValueError(
                        "CoBranch did not confirm the heartbeat status.",
                    )
                self.set_mode("waiting" if mode == "waiting" else "running")
            if mode == "waiting":
                return {
                    "id": self.session,
                    "pid": self.worker_pid() or None,
                    "interval_seconds": self.interval,
                    "paused": True,
                }
            # The child must load this login before logout can replace it.
            with self.current_login():
                pid = self.ensure_worker(launch)
            return {
                "id": self.session,
                "pid": pid,
                "interval_seconds": self.interval,
            }

    def pause(self, mode, report):
        with locked(self.control):
            self.set_mode(mode)
            return report()

    def resume(self, report, launch):
        with locked(self.control):
            result = report()
            self.set_mode("running")
            with self.current_login():
                self.ensure_worker(launch)
            return result

    def mark_owner(self):
        write_atomic(self.pid_file, str(os.getpid()))

    def foreground(self):
        with ExitStack() as locks:
            with locked(self.control):
                if self.worker_pid() is not None:
                    return 0
                owner = locks.enter_context(locked(self.owner, blocking=False))
                if owner is None:
                    return 0
                self.mark_owner()
                if self.mode() != "waiting":
                    self.set_mode("running")
            return self.loop(owner)

    def background(self):
        # The launcher waits for ownership while holding the control lock.
        with locked(self.owner, blocking=False) as owner:
            if owner is None:
                return 0
            self.mark_owner()
            return self.loop(owner)

    def loop(self, owner):
        due = 0.0
        previous = None
        while True:
            with locked(self.control):
                mode = self.mode()
                stop = mode not in {"running", "waiting"}
                if not stop and (mode != previous or monotonic() >= due):
                    stop = not self.beat(mode)
                    due = monotonic() + self.interval
                previous = mode
                if stop:
                    # Release ownership before letting a concurrent resume inspect it.
                    self.pid_file.unlink(missing_ok=True)
                    owner.close()
                    return 0
            sleep(min(self.interval, 0.5))

    def beat(self, mode):
        try:
            if mode == "waiting":
                with self.current_login():
                    return True
            response = self.report("heartbeat")
            if response.get("status") == "waiting":
                self.set_mode("waiting")
        except PairingConflict:
            return False
        except HTTPError as error:
            error.close()
            if error.code in {401, 403, 404, 409, 410}:
                return False
            if error.code not in {408, 429} and error.code < 500:
                raise
        except (OSError, ValueError, HTTPException):
            pass
        return True
