# -*- coding: utf-8 -*-
"""Unit tests for NoneSandbox shell dispatch and cross-platform typing."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from qwenpaw.sandbox.config import SandboxConfig, SandboxMode
from qwenpaw.sandbox.local_sandbox import NoneSandbox


def _fake_process(stdout: bytes = b"ok\n", stderr: bytes = b"") -> MagicMock:
    proc = MagicMock()
    proc.returncode = 0
    proc.communicate = AsyncMock(return_value=(stdout, stderr))
    return proc


@pytest.mark.asyncio
async def test_none_sandbox_windows_cmd_uses_subprocess_shell(
    tmp_path: Path,
) -> None:
    """Windows cmd.exe dispatch calls create_subprocess_shell directly."""
    config = SandboxConfig(
        mode=SandboxMode.NONE,
        workspace_dir=str(tmp_path),
        shell_executable=r"C:\Windows\System32\cmd.exe",
    )
    sandbox = NoneSandbox(config)
    proc = _fake_process()

    with (
        patch("qwenpaw.sandbox.local_sandbox.sys.platform", "win32"),
        patch(
            "qwenpaw.sandbox.local_sandbox._resolve_shell",
            return_value=r"C:\Windows\System32\cmd.exe",
        ),
        patch(
            "qwenpaw.sandbox.local_sandbox.asyncio.create_subprocess_shell",
            new=AsyncMock(return_value=proc),
        ) as mock_shell,
        patch(
            "qwenpaw.sandbox.local_sandbox.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=proc),
        ) as mock_exec,
        patch(
            "qwenpaw.sandbox.local_sandbox.communicate_shell_process",
            new=AsyncMock(return_value=(b"hello\n", b"")),
        ),
    ):
        result = await sandbox.execute('echo "hello"')

    assert result.exit_code == 0
    assert result.stdout == "hello\n"
    mock_shell.assert_awaited_once()
    assert mock_shell.await_args.args == ('echo "hello"',)
    assert (
        mock_shell.await_args.kwargs["executable"]
        == r"C:\Windows\System32\cmd.exe"
    )
    mock_exec.assert_not_awaited()


@pytest.mark.asyncio
async def test_none_sandbox_powershell_uses_subprocess_exec(
    tmp_path: Path,
) -> None:
    """Non-cmd shells use create_subprocess_exec with explicit argv."""
    config = SandboxConfig(
        mode=SandboxMode.NONE,
        workspace_dir=str(tmp_path),
        shell_executable="pwsh.exe",
    )
    sandbox = NoneSandbox(config)
    proc = _fake_process()

    with (
        patch("qwenpaw.sandbox.local_sandbox.sys.platform", "win32"),
        patch(
            "qwenpaw.sandbox.local_sandbox._resolve_shell",
            return_value=r"C:\Program Files\PowerShell\7\pwsh.exe",
        ),
        patch(
            "qwenpaw.sandbox.local_sandbox.asyncio.create_subprocess_shell",
            new=AsyncMock(return_value=proc),
        ) as mock_shell,
        patch(
            "qwenpaw.sandbox.local_sandbox.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=proc),
        ) as mock_exec,
        patch(
            "qwenpaw.sandbox.local_sandbox.communicate_shell_process",
            new=AsyncMock(return_value=(b"ps\n", b"")),
        ),
    ):
        result = await sandbox.execute("Write-Output ps")

    assert result.exit_code == 0
    assert result.stdout == "ps\n"
    mock_exec.assert_awaited_once()
    assert mock_exec.await_args.args == (
        r"C:\Program Files\PowerShell\7\pwsh.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        "Write-Output ps",
    )
    mock_shell.assert_not_awaited()


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_local_sandbox_typechecks_across_platforms(platform: str) -> None:
    """Ensure local_sandbox.py passes mypy under Windows and POSIX stubs."""
    mypy_api = pytest.importorskip("mypy.api")
    repo_root = Path(__file__).resolve().parents[3]
    target = repo_root / "src" / "qwenpaw" / "sandbox" / "local_sandbox.py"
    stdout, stderr, exit_code = mypy_api.run(
        [
            "--platform",
            platform,
            "--ignore-missing-imports",
            "--disable-error-code=var-annotated",
            "--disable-error-code=union-attr",
            "--disable-error-code=assignment",
            "--disable-error-code=attr-defined",
            "--disable-error-code=import-untyped",
            "--disable-error-code=truthy-function",
            "--follow-imports=skip",
            "--explicit-package-bases",
            str(target),
        ],
    )
    assert exit_code == 0, f"mypy ({platform}) failed:\n{stdout}\n{stderr}"
