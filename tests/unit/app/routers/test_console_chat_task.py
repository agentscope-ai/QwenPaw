# -*- coding: utf-8 -*-
"""Regression tests for background console task completion."""
# pylint: disable=protected-access,unused-argument
from __future__ import annotations

import asyncio
import json
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncGenerator

import pytest
from starlette.requests import Request

from qwenpaw.agents import fork_project
from qwenpaw.agents.fork_project import (
    REGISTRY_REL,
    begin_fork_scope,
    register_fork,
)
from qwenpaw.app.routers import console


@dataclass(frozen=True)
class _Fork:
    project: Path
    worktree: Path
    branch: str
    scope: str
    base_head: str


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def _create_fork(tmp_path: Path, name: str) -> _Fork:
    project = tmp_path / "repo"
    project.mkdir()
    _git(project, "init", "-q")
    _git(project, "config", "user.name", "QwenPaw Test")
    _git(project, "config", "user.email", "test@example.invalid")
    (project / "README.md").write_text("base\n", encoding="utf-8")
    _git(project, "add", "README.md")
    _git(project, "commit", "-qm", "base")

    scope = begin_fork_scope(project)
    branch = f"fork/{name}"
    worktree = project / ".qwenpaw" / "worktrees" / name
    worktree.parent.mkdir(parents=True, exist_ok=True)
    _git(project, "worktree", "add", "-q", str(worktree), "-b", branch)
    assert register_fork(
        str(worktree),
        branch,
        workspace_dir=project,
        scope_id=scope,
    )
    base_head = _git(worktree, "rev-parse", "HEAD").stdout.strip()
    (worktree / "result.txt").write_text(
        "subagent output\n",
        encoding="utf-8",
    )
    return _Fork(project, worktree, branch, scope, base_head)


def _install_hook(fork: _Fork, tmp_path: Path, body: str) -> None:
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    hook = hooks / "pre-commit"
    hook.write_text(
        f"#!/bin/sh\n{body}",
        encoding="utf-8",
        newline="\n",
    )
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR)
    _git(fork.worktree, "config", "core.hooksPath", str(hooks))


class _ChatManager:
    async def get_or_create_chat(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> SimpleNamespace:
        return SimpleNamespace(id="test-chat", meta={})


class _ConsoleChannel:
    def resolve_session_id(
        self,
        *,
        sender_id: str,
        channel_meta: dict[str, Any],
    ) -> str:
        return channel_meta["session_id"]

    async def stream_one(
        self,
        payload: dict[str, Any],
    ) -> AsyncGenerator[str, None]:
        yield 'data: {"object":"response","status":"completed","output":[]}\n\n'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "events,status,reason",
    [
        ([], "failed", "未收到完成结果"),
        ([{"object": "message", "status": "completed"}], "failed", "未收到完成结果"),
        ([{"type": "rate_limited", "error": "quota"}], "failed", "模型服务限流"),
        ([{"object": "response", "status": "failed", "error": {"message": "model offline"}},
          {"type": "turn_usage"}], "failed", "model offline"),
        ([{"object": "response", "status": "completed"}, {"type": "turn_usage"}], "completed", ""),
    ],
)
async def test_subtask_requires_authoritative_result(events, status, reason):
    async def source(_):
        for event in events:
            yield f"data: {json.dumps(event)}\n\n"

    frames = [console._parse_sse_payload(line) async for line in console._with_subtask_result(source)({})]
    assert frames[:len(events)] == events
    terminal, = [frame for frame in frames if console.is_terminal_response(frame)]
    assert terminal["status"] == status
    if reason:
        assert reason in terminal["error"]["message"]


class _ChannelManager:
    async def get_channel(self, name: str) -> _ConsoleChannel | None:
        return _ConsoleChannel() if name == "console" else None


class _Workspace:
    def __init__(self, workspace_dir: Path) -> None:
        self.agent_id = "test-agent"
        self.workspace_dir = workspace_dir
        self.chat_manager = _ChatManager()
        self.channel_manager = _ChannelManager()


@pytest.fixture(autouse=True)
def _clear_background_tasks():
    console._bg_tasks.clear()
    yield
    console._bg_tasks.clear()


@pytest.mark.asyncio
async def test_terminal_result_retention_preserves_running_tasks():
    now = time.time()
    console._bg_tasks["active"] = console._BackgroundTask(status="running")
    console._bg_tasks["old"] = console._BackgroundTask(finished_at=now - 3601)
    for index in range(260):
        console._bg_tasks[str(index)] = console._BackgroundTask(finished_at=now - 260 + index)
    console._prune_legacy_tasks()
    assert set(console._bg_tasks) == {"active", *(str(index) for index in range(4, 260))}


async def _submit_forked_task(
    monkeypatch: pytest.MonkeyPatch,
    *,
    worktree: str | Path,
    branch: str,
    scope: str | None = None,
    timeout: float | None = None,
) -> tuple[str, asyncio.Task]:
    async def _get_workspace(_request):
        return _Workspace(Path(worktree))

    monkeypatch.setattr(console, "get_agent_for_request", _get_workspace)
    monkeypatch.setattr(console, "is_multi_user_enabled", lambda: False)

    async def _no_op(*_args, **_kwargs):
        return None

    monkeypatch.setattr(console, "_resolve_personal_library_references", _no_op)
    monkeypatch.setattr("qwenpaw.models.runtime.prepare_console_model", _no_op)
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        lambda _agent_id: SimpleNamespace(project_dir=None),
    )
    request_context = {
        "fork_project_dir": str(worktree),
        "fork_worktree_branch": branch,
    }
    if scope is not None:
        request_context["fork_scope_id"] = scope
    payload: dict[str, Any] = {
        "channel": "console",
        "user_id": "test-user",
        "session_id": "test-session",
        "input": [
            {
                "role": "user",
                "type": "message",
                "content": [{"type": "text", "text": "run"}],
            },
        ],
        "request_context": request_context,
    }
    if timeout is not None:
        payload["timeout"] = timeout

    request = Request({"type": "http", "headers": []})
    submitted = await console.post_console_chat_task(payload, request)
    task_id = submitted["task_id"]
    background_task = console._bg_tasks[task_id].asyncio_task
    assert background_task is not None
    return task_id, background_task


async def _wait_for_file(path: Path) -> None:
    for _ in range(100):
        if path.exists():
            return
        await asyncio.sleep(0.05)
    pytest.fail(f"file was not created: {path.name}")


async def _wait_for_task_to_finish(task_id: str) -> dict[str, Any]:
    for _ in range(200):
        task = await console.get_console_chat_task(task_id)
        if task["status"] == "finished":
            return task
        await asyncio.sleep(0.05)
    raise TimeoutError(f"background task did not finish: {task_id}")


async def _wait_for_task_cancellation(task: asyncio.Task[Any]) -> None:
    for _ in range(200):
        if task.cancelling() > 0:
            return
        await asyncio.sleep(0.05)
    raise TimeoutError("background task was not cancelled")


@pytest.mark.asyncio
async def test_forked_task_reports_failed_when_worktree_cannot_be_finalized(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fork without a deliverable commit must be reported as failed."""
    fork = _create_fork(tmp_path, "finalize-failure")
    _install_hook(fork, tmp_path, "exit 1\n")
    task_id, background_task = await _submit_forked_task(
        monkeypatch,
        worktree=fork.worktree,
        branch=fork.branch,
        scope=fork.scope,
    )

    await asyncio.wait_for(background_task, timeout=10)
    task = await console.get_console_chat_task(task_id)
    registry = json.loads(
        (fork.project / REGISTRY_REL).read_text(encoding="utf-8"),
    )
    fork_head = _git(fork.worktree, "rev-parse", "HEAD").stdout.strip()

    assert (
        task["status"],
        task["result"]["status"],
        registry["forks"][fork.branch]["status"],
        fork_head,
        (fork.worktree / "result.txt").read_text(encoding="utf-8"),
    ) == (
        "finished",
        "failed",
        "failed",
        fork.base_head,
        "subagent output\n",
    )


@pytest.mark.asyncio
async def test_forked_task_reports_failed_when_worktree_finalization_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A finalizer exception must fail both the task and fork registry."""
    fork = _create_fork(tmp_path, "finalize-exception")

    def _raise_git_error(*args: Any, **kwargs: Any) -> bool:
        raise OSError("simulated git failure")

    monkeypatch.setattr(
        fork_project,
        "commit_dirty_worktree",
        _raise_git_error,
    )
    task_id, background_task = await _submit_forked_task(
        monkeypatch,
        worktree=fork.worktree,
        branch=fork.branch,
        scope=fork.scope,
    )

    await asyncio.wait_for(background_task, timeout=10)
    task = await console.get_console_chat_task(task_id)
    registry = json.loads(
        (fork.project / REGISTRY_REL).read_text(encoding="utf-8"),
    )

    assert (
        task["result"]["status"],
        registry["forks"][fork.branch]["status"],
        (fork.worktree / "result.txt").read_text(encoding="utf-8"),
    ) == ("failed", "failed", "subagent output\n")


@pytest.mark.asyncio
async def test_forked_task_timeout_during_finalization_waits_for_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once a Git commit starts, timeout waits for its authoritative result."""
    fork = _create_fork(tmp_path, "finalize-timeout")
    _install_hook(
        fork,
        tmp_path,
        "touch .hook-started\n"
        "while [ ! -f .hook-release ]; do sleep 0.05; done\n",
    )
    task_id, background_task = await _submit_forked_task(
        monkeypatch,
        worktree=fork.worktree,
        branch=fork.branch,
        scope=fork.scope,
        timeout=3.0,
    )
    try:
        await _wait_for_file(fork.worktree / ".hook-started")
        await _wait_for_task_cancellation(background_task)
        before_release = await console.get_console_chat_task(task_id)

        (fork.worktree / ".hook-release").touch()
        await asyncio.wait_for(background_task, timeout=10)
        completed = await console.get_console_chat_task(task_id)
        registry = json.loads(
            (fork.project / REGISTRY_REL).read_text(encoding="utf-8"),
        )
        fork_head = _git(fork.worktree, "rev-parse", "HEAD").stdout.strip()

        assert (
            before_release["status"],
            completed["status"],
            completed["result"]["status"],
            registry["forks"][fork.branch]["status"],
            fork_head != fork.base_head,
        ) == ("running", "finished", "completed", "finalized", True)
    finally:
        (fork.worktree / ".hook-release").touch(exist_ok=True)
        await asyncio.gather(background_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_forked_task_stays_running_until_worktree_is_finalized(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Success is exposed only after the fork commit becomes deliverable."""
    fork = _create_fork(tmp_path, "finalize-success")
    _install_hook(
        fork,
        tmp_path,
        "touch .hook-started\n"
        "while [ ! -f .hook-release ]; do sleep 0.05; done\n",
    )
    task_id, background_task = await _submit_forked_task(
        monkeypatch,
        worktree=fork.worktree,
        branch=fork.branch,
        scope=fork.scope,
    )
    try:
        await _wait_for_file(fork.worktree / ".hook-started")
        in_progress = await console.get_console_chat_task(task_id)
        assert in_progress["status"] == "running"

        (fork.worktree / ".hook-release").touch()
        await asyncio.wait_for(background_task, timeout=10)
        completed = await console.get_console_chat_task(task_id)
        fork_head = _git(fork.worktree, "rev-parse", "HEAD").stdout.strip()

        assert (
            completed["status"],
            completed["result"]["status"],
            fork_head != fork.base_head,
        ) == ("finished", "completed", True)
    finally:
        (fork.worktree / ".hook-release").touch(exist_ok=True)
        await asyncio.gather(background_task, return_exceptions=True)
