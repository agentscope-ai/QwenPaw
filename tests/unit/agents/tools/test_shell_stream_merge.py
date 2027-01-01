# -*- coding: utf-8 -*-
"""Tests for merged stream capture (rec 2b).

Default behaviour on POSIX: stdout and stderr share one temp-file open file
description, so writes interleave in arrival order and the tool's final text
carries the faithful ordering without ``[stdout]``/``[stderr]`` labels.
Attribution stays available per call (``separate_stderr=True``) or via the
``QWENPAW_SHELL_MERGE_STREAMS=attributed`` escape hatch. Windows capture and
the sandbox path are unchanged (attributed).
"""

# pylint: disable=protected-access

import re

import pytest

from qwenpaw.agents.tools.shell import (
    _check_output_disk_size,
    _PosixTempOutputs,
    _shell_wants_merge,
    execute_shell_command,
)


def chunk_text(chunk) -> str:
    return chunk.content[0].text


INTERLEAVE_CMD = "for i in 1 2 3; do echo out$i; echo err$i >&2; done"


def test_merge_default_and_escape_hatch():
    assert _shell_wants_merge(None) is True
    assert _shell_wants_merge(False) is True
    assert _shell_wants_merge(True) is False


def test_merged_outputs_share_one_file_description():
    outputs = _PosixTempOutputs.create(separate_stderr=False)
    try:
        assert outputs.merged is True
        assert outputs.stderr_file is outputs.stdout_file
        assert outputs.stderr_path == outputs.stdout_path
    finally:
        outputs.cleanup()


def test_attributed_outputs_keep_two_files():
    outputs = _PosixTempOutputs.create(separate_stderr=True)
    try:
        assert outputs.merged is False
        assert outputs.stderr_file is not outputs.stdout_file
        assert outputs.stderr_path != outputs.stdout_path
    finally:
        outputs.cleanup()


def test_disk_guard_counts_shared_file_once():
    outputs = _PosixTempOutputs.create(separate_stderr=False)
    try:
        outputs.stdout_file.write(b"x" * 100)
        outputs.stdout_file.flush()
        size = _check_output_disk_size(
            outputs.stdout_path,
            outputs.stderr_path,
            None,
            None,
        )
        assert 0 < size <= 200  # not 2x from double-counting the same file
    finally:
        outputs.cleanup()


def test_snapshots_read_shared_file_once(tmp_path):
    outputs = _PosixTempOutputs.create(separate_stderr=False)
    try:
        outputs.stdout_file.write(b"z" * 50)
        outputs.stdout_file.flush()
        stdout, stderr = outputs.read_snapshot(4096)
        assert stdout.startswith("z" * 20)
        assert stderr == ""
    finally:
        outputs.cleanup()


@pytest.mark.asyncio
async def test_merged_capture_preserves_interleaved_ordering():
    chunk = await execute_shell_command(
        INTERLEAVE_CMD,
        title="probe merge ordering",
    )
    text = chunk_text(chunk)
    assert re.search(r"out1\nerr1", text) is not None
    assert "[stdout]" not in text and "[stderr]" not in text


@pytest.mark.asyncio
async def test_attributed_env_escape_hatch(monkeypatch):
    monkeypatch.setenv("QWENPAW_SHELL_MERGE_STREAMS", "attributed")
    chunk = await execute_shell_command(
        INTERLEAVE_CMD,
        title="probe attributed",
    )
    text = chunk_text(chunk)
    assert "[stderr]" in text
    assert re.search(r"out1\nerr1", text) is None


@pytest.mark.asyncio
async def test_separate_stderr_param_restores_attribution(monkeypatch):
    # force merge on so the param (not the env default) is what changes it
    monkeypatch.setenv("QWENPAW_SHELL_MERGE_STREAMS", "merged")
    chunk = await execute_shell_command(
        INTERLEAVE_CMD,
        title="probe param",
        separate_stderr=True,
    )
    text = chunk_text(chunk)
    assert "[stderr]" in text
    assert re.search(r"out1\nerr1", text) is None


@pytest.mark.asyncio
async def test_merged_failure_keeps_content_and_token():
    chunk = await execute_shell_command(
        "echo before-crash; printf 'kaboom' >&2; exit 7",
        title="probe merged failure",
    )
    text = chunk_text(chunk)
    assert "before-crash" in text
    assert "kaboom" in text
    assert re.search(r"exit_code: 7\b", text) is not None


@pytest.mark.asyncio
async def test_merged_timeout_notice_lands_in_merged_text():
    chunk = await execute_shell_command(
        "echo before; sleep 30",
        title="probe merged timeout",
        timeout=0.5,
    )
    text = chunk_text(chunk)
    assert "before" in text
    assert "TimeoutError" in text
    assert re.search(r"exit_code: -1\b", text) is not None


@pytest.mark.asyncio
async def test_merged_big_output_truncates_once():
    chunk = await execute_shell_command(
        "python3 -c \"import sys;sys.stdout.write('a'*2600000);"
        "sys.stdout.flush();sys.stderr.write('b'*400000)\"; exit 1",
        title="probe merged big",
    )
    text = chunk_text(chunk)
    assert len(text) <= 14_000
    assert "<output_head>" in text and "<output_tail>" in text
    assert "[stdout]" not in text
    assert re.search(r"exit_code: 1\b", text) is not None
