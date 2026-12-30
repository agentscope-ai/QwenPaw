# -*- coding: utf-8 -*-
"""Report work status and explicitly opted-in work conversations."""

import argparse
from http.client import HTTPException
from math import isfinite
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Event, Thread
from urllib.error import HTTPError
from urllib.parse import quote
from uuid import uuid4

from . import pairing, transcript
from .heartbeat import Heartbeat


HEARTBEAT_SECONDS = 45
UPDATES = {
    "heartbeat": (
        "heartbeat",
        "Refresh the session without changing its state.",
    ),
    "wait": ("waiting", "Mark the session as waiting for a person."),
    "resume": ("working", "Mark the session as working again."),
    "stop": ("ended", "End the session."),
}


def add_commands(groups):
    actions = groups.add_parser(
        "work",
        help="Report or view live task activity.",
    ).add_subparsers(
        dest="action",
        required=True,
    )
    start = actions.add_parser("start", help="Start a work session.")
    start.add_argument("project")
    start.add_argument("task", nargs="?", default="")
    start.add_argument(
        "--handoff",
        help="Work handoff code issued by CoBranch.",
    )
    keepalive = actions.add_parser(
        "keepalive",
        help="Start automatic heartbeats for an existing work session.",
    )
    keepalive.add_argument("project")
    keepalive.add_argument("session")
    execution = keepalive.add_mutually_exclusive_group()
    execution.add_argument(
        "--foreground",
        action="store_true",
        help="Keep the heartbeat loop in this terminal.",
    )
    execution.add_argument("--worker", type=float, help=argparse.SUPPRESS)
    for name, (_, help_text) in UPDATES.items():
        update = actions.add_parser(name, help=help_text)
        update.add_argument("project")
        if name == "resume":
            target = update.add_mutually_exclusive_group(required=True)
            target.add_argument("session", nargs="?")
            target.add_argument(
                "--handoff",
                help="Recover the original session using its work handoff code.",
            )
        else:
            update.add_argument("session")
    actions.add_parser(
        "status",
        help="Show live sessions for a project.",
    ).add_argument("project")
    managed = actions.add_parser(
        "run",
        help="Report activity while a non-interactive command runs.",
    )
    managed.add_argument("project")
    managed.add_argument("task")
    managed.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="-- COMMAND [ARG ...]",
    )
    publish = actions.add_parser(
        "publish",
        help="Send visible messages to an opted-in session.",
    )
    publish.add_argument("project")
    publish.add_argument("session")
    publish.add_argument(
        "--handoff",
        required=True,
        help="The code used to start this public work session.",
    )
    publish.add_argument(
        "--from",
        dest="file",
        required=True,
        help="Structured JSON of visible conversation items.",
    )


def sessions_path(project):
    return f"/projects/{quote(project, safe='')}/work-sessions"


def start_session(
    client,
    project,
    task,
    request_id=None,
    handoff_code=None,
    *,
    login=None,
):
    body = {"task_id": task}
    if request_id is not None:
        body["request_id"] = request_id
    if handoff_code is not None:
        body["handoff_code"] = handoff_code
    with pairing.accepting_work(client, project, login=login):
        result = client.request(
            "POST",
            sessions_path(project),
            body,
            timeout=12,
        )
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("id"), str)
            or not result["id"]
        ):
            raise ValueError("CoBranch did not return a work session ID.")
    return result


def start_handoff_session(client, project, task, handoff_code):
    if not re.fullmatch(r"cb_(?:live|work)_[A-Za-z0-9_-]+", handoff_code):
        raise ValueError("Provide the work handoff code issued by CoBranch.")
    request_id = uuid4().hex
    return transcript.retry_idempotent(
        lambda: start_session(client, project, task, request_id, handoff_code),
    )


def update_session(client, project, session, status, *, login=None):
    with pairing.accepting_work(client, project, login=login):
        return client.request(
            "PATCH",
            f"{sessions_path(project)}/{quote(session, safe='')}",
            {"status": status},
            timeout=5,
        )


def run(create_client, args):
    project = args.project
    path = sessions_path(project)
    if args.action == "run":
        command = args.command
        if command and command[0] == "--":
            command = command[1:]
        if not command:
            raise ValueError("Provide a non-interactive command after --.")
        return run_with_presence(create_client, project, args.task, command)
    client = create_client()
    if args.action == "status":
        return client.request(
            "GET",
            f"/projects/{quote(project, safe='')}/live",
        )
    if args.action == "start":
        if args.handoff is not None:
            return start_handoff_session(
                client,
                project,
                args.task,
                args.handoff,
            )
        return start_session(client, project, args.task)
    if args.action == "keepalive":
        interval = (
            args.worker if args.worker is not None else HEARTBEAT_SECONDS
        )
        if not isfinite(interval) or interval <= 0:
            raise ValueError(
                "The heartbeat interval must be positive and finite.",
            )
        heartbeat = work_heartbeat(
            client,
            args.project,
            args.session,
            interval,
        )
        if args.worker is not None:
            return heartbeat.background()
        if args.foreground:
            return heartbeat.foreground()
        return heartbeat.keepalive(
            lambda: launch_worker(
                client,
                args.project,
                args.session,
                interval,
            ),
        )
    if args.action == "publish":
        with pairing.accepting_work(client, project):
            return transcript.publish(
                client,
                transcript.endpoint(path, args.session),
                args.handoff,
                args.file,
            )
    if args.action == "resume":
        return resume_work(client, path, args)
    if args.action in {"wait", "stop"}:
        heartbeat = work_heartbeat(
            client,
            args.project,
            args.session,
            HEARTBEAT_SECONDS,
        )
        status = UPDATES[args.action][0]
        return heartbeat.pause(
            status,
            lambda: transcript.retry_idempotent(
                lambda: update_session(client, project, args.session, status),
            ),
        )
    return update_session(
        client,
        project,
        args.session,
        UPDATES[args.action][0],
    )


def work_heartbeat(client, project, session, interval):
    login = pairing.work_login(client)
    return Heartbeat(
        client.directory,
        client.config.get("url", "http://127.0.0.1:8000"),
        project,
        session,
        lambda status: update_session(
            client,
            project,
            session,
            status,
            login=login,
        ),
        interval,
        lambda: pairing.current_work_login(client, project, login),
    )


def resume_work(client, path, args):
    project = args.project
    session = args.session
    login = pairing.work_login(client)
    if args.handoff:
        body = {"handoff_code": args.handoff}
        resolved = client.request("POST", path + "/resolve", body, timeout=12)
        session = resolved.get("id")
        if not session:
            raise ValueError(
                "CoBranch did not return the original work session ID.",
            )

        def report():
            with pairing.accepting_work(client, project, login=login):
                return client.request(
                    "POST",
                    path + "/resume",
                    body,
                    timeout=12,
                )

    else:

        def report():
            return update_session(
                client,
                project,
                session,
                "working",
                login=login,
            )

    heartbeat = work_heartbeat(
        client,
        args.project,
        session,
        HEARTBEAT_SECONDS,
    )
    return heartbeat.resume(
        lambda: transcript.retry_idempotent(report),
        lambda: launch_worker(
            client,
            args.project,
            session,
            HEARTBEAT_SECONDS,
        ),
    )


def launch_worker(client, project, session, interval):
    archive = getattr(__loader__, "archive", None)
    entry = (
        [str(Path(archive).resolve())]
        if archive
        else ["-m", "cobranch_cli.main"]
    )
    if os.name == "nt":
        detach = {
            "creationflags": subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP,
        }
    else:
        detach = {"start_new_session": True}
    return subprocess.Popen(
        [
            sys.executable,
            *entry,
            "work",
            "keepalive",
            "--worker",
            str(interval),
            "--",
            project,
            session,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={
            **os.environ,
            "COBRANCH_CONFIG_DIR": str(client.directory.resolve()),
        },
        **detach,
    )


def report_while_running(create_client, project, task, finished):
    warned = False

    def warn(error):
        nonlocal warned
        if not warned:
            print(
                f"CoBranch could not report work status: {error}",
                file=sys.stderr,
            )
            warned = True

    try:
        client = create_client()
    except (OSError, ValueError) as error:
        warn(error)
        return
    session = None
    login = pairing.work_login(client)
    request_id = uuid4().hex
    try:
        while not finished.is_set():
            try:
                if session is None:
                    session = start_session(
                        client,
                        project,
                        task,
                        request_id,
                        login=login,
                    )["id"]
                else:
                    update_session(
                        client,
                        project,
                        session,
                        "heartbeat",
                        login=login,
                    )
            except pairing.PairingConflict as error:
                warn(error)
                session = None
                return
            except HTTPError as error:
                if error.code in {401, 403}:
                    warn(error)
                    error.close()
                    session = None
                    return
                if session is not None and error.code in {404, 409}:
                    session, request_id = None, uuid4().hex
                warn(error)
            except (OSError, ValueError, HTTPException) as error:
                warn(error)
            finished.wait(HEARTBEAT_SECONDS)
    finally:
        if session is not None:
            try:
                update_session(client, project, session, "ended", login=login)
            except (OSError, ValueError, HTTPException) as error:
                warn(error)


def run_with_presence(create_client, project, task, command):
    finished = Event()
    with subprocess.Popen(command) as process:
        reporter = Thread(
            target=report_while_running,
            args=(create_client, project, task, finished),
            daemon=True,
        )
        reporter.start()
        try:
            code = process.wait()
        finally:
            finished.set()
            reporter.join(timeout=2)
    return 128 - code if code < 0 else code
