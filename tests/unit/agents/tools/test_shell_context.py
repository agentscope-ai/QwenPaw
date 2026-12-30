# -*- coding: utf-8 -*-
"""Tests for per-turn shell subprocess context env injection."""

# pylint: disable=protected-access

from __future__ import annotations

import asyncio
import json
import os
import shlex
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from qwenpaw.agents.tools.shell import (
    _build_subprocess_env,
    _execute_in_sandbox,
    execute_shell_command,
)
from qwenpaw.agents.tools.shell_context import get_shell_context_env
from qwenpaw.app import agent_context
from qwenpaw.app.agent_context import (
    set_current_agent_id,
    set_current_channel,
    set_current_session_id,
    set_current_user_id,
)
from qwenpaw.sandbox import ExecutionResult, SandboxConfig, SandboxMode

_CONTEXT_ENV_KEYS = (
    "QWENPAW_AGENT_ID",
    "QWENPAW_SESSION_ID",
    "QWENPAW_USER_ID",
    "QWENPAW_CHANNEL",
)


def _set_context(
    *,
    agent_id: str = "agent-1",
    session_id: str = "session-1",
    user_id: str | None = "user-1",
    channel: str | None = "console",
) -> None:
    set_current_agent_id(agent_id)
    set_current_session_id(session_id)
    set_current_user_id(user_id)
    set_current_channel(channel)


@pytest.fixture(autouse=True)
def _isolate_shell_context():
    isolated = (
        (agent_context._current_agent_id, None),
        (agent_context._current_session_id, None),
        (agent_context._current_user_id, None),
        (agent_context._current_channel, None),
    )
    tokens = [(var, var.set(value)) for var, value in isolated]
    yield
    for var, token in tokens:
        var.reset(token)


def test_shell_context_env_maps_current_context():
    _set_context(
        agent_id="agent-xyz",
        session_id="session-xyz",
        user_id="alice",
        channel="web",
    )

    assert get_shell_context_env() == {
        "QWENPAW_AGENT_ID": "agent-xyz",
        "QWENPAW_SESSION_ID": "session-xyz",
        "QWENPAW_USER_ID": "alice",
        "QWENPAW_CHANNEL": "web",
    }


def test_shell_context_env_omits_empty_values(monkeypatch):
    for key in _CONTEXT_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    _set_context(agent_id="", session_id="", user_id=None, channel="")

    assert get_shell_context_env() == {}


@pytest.mark.asyncio
async def test_build_subprocess_env_injects_context_and_overrides_process_env(
    monkeypatch,
):
    for key in _CONTEXT_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("QWENPAW_USER_ID", "process-user")
    _set_context(user_id="turn-user")

    env = await _build_subprocess_env()

    assert env["QWENPAW_AGENT_ID"] == "agent-1"
    assert env["QWENPAW_SESSION_ID"] == "session-1"
    assert env["QWENPAW_USER_ID"] == "turn-user"
    assert env["QWENPAW_CHANNEL"] == "console"
    assert "PATH" in env


@pytest.mark.asyncio
async def test_missing_context_values_are_not_added(monkeypatch):
    for key in _CONTEXT_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    _set_context(agent_id="agent-1", session_id="session-1")
    set_current_user_id(None)
    set_current_channel(None)

    env = await _build_subprocess_env()

    assert env["QWENPAW_AGENT_ID"] == "agent-1"
    assert env["QWENPAW_SESSION_ID"] == "session-1"
    assert "QWENPAW_USER_ID" not in env
    assert "QWENPAW_CHANNEL" not in env


@pytest.mark.asyncio
async def test_direct_shell_command_receives_context_env():
    _set_context(user_id="alice")

    with (
        patch("qwenpaw.agents.tools.shell.sys.platform", "linux"),
        patch(
            "qwenpaw.agents.tools.shell.get_current_shell_command_timeout",
            return_value=None,
        ),
        patch(
            "qwenpaw.agents.tools.shell.get_tool_base_dir",
            return_value=None,
        ),
        patch(
            "qwenpaw.agents.tools.shell.get_current_shell_command_executable",
            return_value=None,
        ),
        patch(
            "qwenpaw.agents.tools.shell._execute_posix_host",
            AsyncMock(return_value=(0, "ok", "")),
        ) as execute_posix,
    ):
        await execute_shell_command("echo ok")

    passed_env = execute_posix.call_args.args[3]
    assert passed_env["QWENPAW_AGENT_ID"] == "agent-1"
    assert passed_env["QWENPAW_SESSION_ID"] == "session-1"
    assert passed_env["QWENPAW_USER_ID"] == "alice"
    assert passed_env["QWENPAW_CHANNEL"] == "console"


@pytest.mark.asyncio
async def test_sandbox_receives_context_env_without_policy_override(
    tmp_path,
):
    _set_context(user_id="alice")
    original_env_vars = {
        "MASKED_SECRET": "",
        "QWENPAW_CHANNEL": "",
    }
    config = SandboxConfig(
        mode=SandboxMode.NONE,
        workspace_dir=str(tmp_path),
        env_vars=dict(original_env_vars),
    )
    sandbox = AsyncMock()
    sandbox.execute.return_value = ExecutionResult(0, "ok", "")
    context_manager = MagicMock()
    context_manager.__aenter__ = AsyncMock(return_value=sandbox)
    context_manager.__aexit__ = AsyncMock(return_value=None)

    with patch(
        "qwenpaw.sandbox.create_sandbox",
        return_value=context_manager,
    ) as create_sandbox:
        await _execute_in_sandbox(
            "echo ok",
            config,
            12.0,
            str(tmp_path),
            {"PATH": "/bin"},
        )

    effective_env = create_sandbox.call_args.args[0].env_vars
    assert effective_env["QWENPAW_AGENT_ID"] == "agent-1"
    assert effective_env["QWENPAW_SESSION_ID"] == "session-1"
    assert effective_env["QWENPAW_USER_ID"] == "alice"
    # Policy-provided env_vars (for example env_blacklist masks) win.
    assert effective_env["QWENPAW_CHANNEL"] == ""
    assert effective_env["MASKED_SECRET"] == ""
    assert config.env_vars == original_env_vars


@pytest.mark.asyncio
async def test_concurrent_turns_keep_isolated_context_env():
    async def capture(user_id: str, channel: str | None) -> dict[str, str]:
        _set_context(
            agent_id=f"agent-{user_id}",
            session_id=f"session-{user_id}",
            user_id=user_id,
            channel=channel,
        )
        await asyncio.sleep(0.01)
        return await _build_subprocess_env()

    alice_env, bob_env = await asyncio.gather(
        capture("alice", "console"),
        capture("bob", None),
    )

    assert alice_env["QWENPAW_AGENT_ID"] == "agent-alice"
    assert alice_env["QWENPAW_SESSION_ID"] == "session-alice"
    assert alice_env["QWENPAW_USER_ID"] == "alice"
    assert alice_env["QWENPAW_CHANNEL"] == "console"
    assert bob_env["QWENPAW_AGENT_ID"] == "agent-bob"
    assert bob_env["QWENPAW_SESSION_ID"] == "session-bob"
    assert bob_env["QWENPAW_USER_ID"] == "bob"
    assert "QWENPAW_CHANNEL" not in bob_env


@pytest.mark.asyncio
@pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX shell syntax (shlex.join) is not cmd.exe",
)
async def test_real_shell_subprocess_reads_context_env(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("SHELL", "/bin/sh")
    for key in _CONTEXT_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    _set_context(user_id="alice", channel="console")

    script = (
        "import json, os; "
        f"print(json.dumps({{k: os.environ.get(k) "
        f"for k in {list(_CONTEXT_ENV_KEYS)!r}}}))"
    )
    command = shlex.join([sys.executable, "-c", script])

    result = await execute_shell_command(command, cwd=tmp_path, timeout=15.0)

    observed = json.loads(result.content[0].text.strip())
    assert observed == {
        "QWENPAW_AGENT_ID": "agent-1",
        "QWENPAW_SESSION_ID": "session-1",
        "QWENPAW_USER_ID": "alice",
        "QWENPAW_CHANNEL": "console",
    }
