# -*- coding: utf-8 -*-
"""Tests for the shell tool's model-facing output shape.

Covers the two bounds applied to command results:
- an explicit ``exit_code: N`` token on every result (success, failure)
- character-wise head+tail truncation of the final assembled text
  (``_truncate_cmd_output``), including ANSI stripping, multi-byte
  safety, mode/limit knobs, and tail preservation over 1 MiB outputs.
"""

# pylint: disable=protected-access

import re

import pytest

from qwenpaw.agents.tools.shell import (
    _execute_posix_host,
    _truncate_cmd_output,
    execute_shell_command,
)

TRUNCATION_TAGS = ("<output_head>", "<output_tail>", "<output_truncated")


def chunk_text(chunk) -> str:
    return chunk.content[0].text


# ── _truncate_cmd_output unit behaviour ──────────────────────────────────


def test_passthrough_under_limit():
    text = "s" * 100
    assert _truncate_cmd_output(text) == text


def test_head_tail_shape_and_elided_count():
    out = _truncate_cmd_output("y" * 30_000, char_limit=10_000)
    assert all(tag in out for tag in TRUNCATION_TAGS)
    assert 'elided_chars="20000"' in out
    assert len(out) <= 14_000  # limit + tag/warning overhead
    assert "20000" in out
    assert out.split("</output_head>")[0].count("y") == 5_000
    assert out.split("<output_tail>")[1].count("y") == 5_000


def test_head_mode_restores_head_only():
    out = _truncate_cmd_output("h" * 30_000, char_limit=10_000, truncation_mode="head")
    assert "<output_tail>" not in out
    assert "<output_head>" in out
    assert "<output_truncated" in out
    assert len(out) <= 14_000


def test_char_limit_zero_disables():
    text = "k" * 30_000
    assert _truncate_cmd_output(text, char_limit=0) == text


def test_ansi_stripped_before_measuring():
    ansi = "s" * 30_000
    padded = "\x1b[31m" + ansi + "\x1b[0m"
    out = _truncate_cmd_output(padded, char_limit=10_000)
    assert "\x1b" not in out
    short = "\x1b[32m" + "t" * 100 + "\x1b[0m"
    # after stripping, well under the limit → untouched
    assert "t" * 100 in _truncate_cmd_output(short, char_limit=10_000)


def test_multibyte_no_replacement_chars():
    # 349,534 '…' chars = 1,048,602 bytes: past the old 1 MiB byte boundary
    # where a byte-orientation slice would split a sequence mid-character.
    text = "…" * 349_534
    out = _truncate_cmd_output(text, char_limit=10_000)
    assert "\ufffd" not in out
    assert out.split("<output_tail>")[1].count("…") == 5_000


# ── end-to-end through execute_shell_command ─────────────────────────────


@pytest.fixture(autouse=True)
def deterministic_env(monkeypatch):
    monkeypatch.setenv("QWENPAW_SHELL_OUTPUT_CHARS", "10000")
    monkeypatch.setenv("QWENPAW_SHELL_TRUNCATION_MODE", "head_tail")


@pytest.mark.asyncio
async def test_exit_code_token_on_success():
    chunk = await execute_shell_command("true", title="probe success")
    text = chunk_text(chunk)
    assert re.search(r"exit_code: 0\b", text) is not None


@pytest.mark.asyncio
async def test_exit_code_token_and_stderr_on_failure():
    chunk = await execute_shell_command(
        "sh -c 'echo boom >&2; exit 3'",
        title="probe failure",
    )
    text = chunk_text(chunk)
    assert re.search(r"exit_code: 3\b", text) is not None
    assert "boom" in text
    assert "exit code 3" in text


@pytest.mark.asyncio
async def test_large_stdout_truncated_head_and_tail():
    chunk = await execute_shell_command(
        "python3 -c \"import sys;sys.stdout.write('x'*2000000)\"",
        title="probe big output",
    )
    text = chunk_text(chunk)
    assert all(tag in text for tag in TRUNCATION_TAGS)
    assert 'elided_chars="1990000"' in text
    assert len(text) <= 14_000


@pytest.mark.asyncio
async def test_stderr_tail_preserved_over_1mb():
    chunk = await execute_shell_command(
        "python3 -c \"import sys;sys.stderr.write('b'*1600000+chr(10)+"
        "'SENTINEL_STDERR_TAIL');raise SystemExit(3)\"",
        title="probe stderr tail",
    )
    text = chunk_text(chunk)
    assert "SENTINEL_STDERR_TAIL" in text
    assert "exit_code: 3" in text


@pytest.mark.asyncio
async def test_posix_host_returns_full_decoded_snapshot():
    # capture layer: beyond 1 MiB the full snapshot is read (within the
    # disk cap) so format-time truncation can keep the tail.
    rc, stdout, _ = await _execute_posix_host(
        "python3 -c \"import sys;sys.stdout.write('a'*1300000)\"",
        "/tmp",
        30.0,
        None,
        "/bin/sh",
    )
    assert rc == 0
    assert len(stdout) >= 1_300_000 - 16


@pytest.mark.asyncio
async def test_multibyte_boundary_no_mojibake_end_to_end():
    chunk = await execute_shell_command(
        "python3 -c \"import sys;sys.stdout.write('…'*349534)\"",
        title="probe utf8 boundary",
    )
    text = chunk_text(chunk)
    assert "\ufffd" not in text


@pytest.mark.asyncio
async def test_cancelled_sandbox_result_reconciles_state(tmp_path):
    # TRIAGE rec 2a: the cancel/exception formatter's TEXT says the command
    # failed with exit code -1; the ToolChunk must not claim SUCCESS.
    import asyncio
    from unittest.mock import AsyncMock, patch

    from agentscope.message import ToolResultState
    from qwenpaw.sandbox.config import SandboxConfig, SandboxMode

    config = SandboxConfig(
        mode=SandboxMode.NONE,
        workspace_dir=str(tmp_path),
    )
    with patch(
        "qwenpaw.agents.tools.shell._execute_in_sandbox",
        AsyncMock(side_effect=asyncio.CancelledError()),
    ):
        chunk = await execute_shell_command(
            "echo hi",
            title="probe sandbox cancel",
            sandbox_config=config,
        )
    assert chunk.state == ToolResultState.ERROR
    assert "exit_code: -1" in chunk_text(chunk)
