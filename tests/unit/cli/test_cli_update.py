# -*- coding: utf-8 -*-
from __future__ import annotations

import sys
import json
import subprocess
from pathlib import Path
from functools import partial

import httpx
import pytest
from click.testing import CliRunner

from qwenpaw.__version__ import __version__
from qwenpaw.cli.main import cli
from qwenpaw.cli.update_cmd import (
    InstallInfo,
    RunningServiceInfo,
    _build_upgrade_command,
    _detect_running_service,
    _detect_installation,
    _is_newer_version,
    _probe_service,
    _detect_source_type,
    _run_update_worker_detached,
    _run_update_worker_foreground,
    _select_latest_version,
    run_update_worker,
)


def _install_info(
    *,
    source_type: str = "pypi",
    installer: str = "pip",
) -> InstallInfo:
    return InstallInfo(
        package_dir="/tmp/site-packages/qwenpaw",
        python_executable="/tmp/venv/bin/python",
        environment_root="/tmp/venv",
        environment_kind="virtualenv",
        installer=installer,
        source_type=source_type,
        source_url=None,
    )


@pytest.mark.parametrize(
    ("latest", "current", "expected"),
    [
        ("1.2.4", "1.2.3", True),
        ("1.2.3", "1.2.3", False),
        ("1.2.2", "1.2.3", False),
        ("1.2.3", "1.2.3rc1", True),
        ("1.2.3rc1", "1.2.3", False),
        ("main", "main", False),
        ("main", "feature", None),
        ("main", "1.2.3", None),
    ],
)
def test_is_newer_version(
    latest: str,
    current: str,
    expected: bool | None,
) -> None:
    assert _is_newer_version(latest, current) is expected


def test_select_latest_version_prefers_stable_by_default() -> None:
    data = {
        "info": {"version": "2.0.0b1"},
        "releases": {
            "1.9.0": [{"url": "https://example.com/qwenpaw-1.9.0.tar.gz"}],
            "2.0.0b1": [{"url": "https://example.com/qwenpaw-2.0.0b1.tar.gz"}],
        },
    }

    assert _select_latest_version(data, include_prerelease=False) == "1.9.0"
    assert _select_latest_version(data, include_prerelease=True) == "2.0.0b1"


def test_build_upgrade_command_adds_prerelease_flag_for_uv_only_when_requested(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "qwenpaw.cli.update_cmd.shutil.which",
        lambda name: "/usr/local/bin/uv" if name == "uv" else None,
    )
    info = _install_info(installer="uv")

    stable_command, label = _build_upgrade_command(
        info,
        "1.9.0",
        include_prerelease=False,
    )
    prerelease_command, _ = _build_upgrade_command(
        info,
        "2.0.0b1",
        include_prerelease=True,
    )

    assert label == "uv pip"
    assert "--prerelease=allow" not in stable_command
    assert prerelease_command[-1] == "--prerelease=allow"


@pytest.mark.parametrize(
    ("direct_url", "expected"),
    [
        (None, ("pypi", None)),
        (
            {
                "url": "file:///Users/test/QwenPaw",
                "dir_info": {"editable": True},
            },
            ("editable", "file:///Users/test/QwenPaw"),
        ),
        (
            {
                "url": "https://github.com/agentscope-ai/QwenPaw.git",
                "vcs_info": {"vcs": "git", "commit_id": "abc123"},
            },
            ("vcs", "https://github.com/agentscope-ai/QwenPaw.git"),
        ),
        (
            {"url": "file:///tmp/qwenpaw.whl"},
            ("local", "file:///tmp/qwenpaw.whl"),
        ),
        (
            {"url": "https://example.com/qwenpaw.whl"},
            ("direct-url", "https://example.com/qwenpaw.whl"),
        ),
    ],
)
def test_detect_source_type(
    direct_url: dict[str, object] | None,
    expected: tuple[str, str | None],
) -> None:
    assert _detect_source_type(direct_url) == expected


@pytest.mark.parametrize(
    (
        "installer_text",
        "direct_url_text",
        "expected_installer",
        "expected_source_type",
        "expected_source_url",
    ),
    [
        (None, None, "pip", "pypi", None),
        (
            "uv\n",
            json.dumps(
                {
                    "url": "file:///Users/test/QwenPaw",
                    "dir_info": {"editable": True},
                },
            ),
            "uv",
            "editable",
            "file:///Users/test/QwenPaw",
        ),
    ],
)
def test_detect_installation(
    monkeypatch,
    installer_text: str | None,
    direct_url_text: str | None,
    expected_installer: str,
    expected_source_type: str,
    expected_source_url: str | None,
) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    class _FakeDistribution:
        def read_text(self, name: str) -> str | None:
            mapping = {
                "INSTALLER": installer_text,
                "direct_url.json": direct_url_text,
            }
            return mapping.get(name)

    expected_python_executable = "/tmp/test-venv/bin/python"
    expected_environment_root = str(Path("/tmp/test-venv").resolve())
    expected_package_dir = str(
        Path(update_cmd_module.__file__).resolve().parent.parent,
    )

    monkeypatch.setattr(
        update_cmd_module.metadata,
        "distribution",
        lambda name: _FakeDistribution(),
    )
    monkeypatch.setattr(
        update_cmd_module.sys,
        "executable",
        "/tmp/test-venv/bin/python",
    )
    monkeypatch.setattr(update_cmd_module.sys, "prefix", "/tmp/test-venv")
    monkeypatch.setattr(update_cmd_module.sys, "base_prefix", "/usr/local")

    result = _detect_installation()

    assert result.installer == expected_installer
    assert result.source_type == expected_source_type
    assert result.source_url == expected_source_url
    assert result.python_executable == expected_python_executable
    assert result.environment_root == expected_environment_root
    assert result.environment_kind == "virtualenv"
    assert result.package_dir == expected_package_dir


def test_update_reports_up_to_date(monkeypatch) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    install_info = _install_info()

    def _detect_installation() -> InstallInfo:
        return install_info

    def _fetch_latest_version(**_: object) -> str:
        return __version__

    monkeypatch.setattr(
        update_cmd_module,
        "_detect_installation",
        _detect_installation,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_fetch_latest_version",
        _fetch_latest_version,
    )

    result = CliRunner().invoke(cli, ["update", "--yes"])

    assert result.exit_code == 0
    assert "QwenPaw is already up to date." in result.output


@pytest.mark.parametrize(
    "service_url",
    ["http://127.0.0.1:8088", "http://example.com:8088"],
)
def test_probe_service_ignores_proxy_env(monkeypatch, service_url) -> None:
    captured = {}
    real_client = httpx.Client

    def create_client(**kwargs):
        captured.update(kwargs)
        return real_client(
            **kwargs,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json={"version": "1.2.3"}),
            ),
        )

    monkeypatch.setattr(httpx, "Client", create_client)
    result = _probe_service(service_url)

    assert result.is_running is True
    assert result.base_url == service_url
    assert result.version == "1.2.3"
    assert captured["trust_env"] is False


def test_probe_service_returns_not_running_on_http_error(monkeypatch) -> None:
    def respond(_request):
        raise httpx.HTTPError("bad gateway")

    monkeypatch.setattr(
        httpx,
        "Client",
        partial(httpx.Client, transport=httpx.MockTransport(respond)),
    )
    result = _probe_service("http://127.0.0.1:8088")
    assert result.is_running is False


def test_detect_running_service_handles_wildcard_host(monkeypatch) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    monkeypatch.setattr(
        update_cmd_module,
        "read_last_api_record",
        lambda: None,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_probe_service",
        lambda base_url: RunningServiceInfo(
            is_running=base_url == "http://127.0.0.1:9090",
            base_url=base_url if base_url == "http://127.0.0.1:9090" else None,
        ),
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_running_service_from_processes",
        lambda _hosts, _record: RunningServiceInfo(is_running=False),
    )

    result = _detect_running_service("0.0.0.0", 9090)

    assert result.is_running is True
    assert result.base_url == "http://127.0.0.1:9090"


def test_detect_running_service_includes_runtime_base_path(
    monkeypatch,
) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    monkeypatch.setenv("QWENPAW_BASE_PATH", "/app")
    monkeypatch.setattr(
        update_cmd_module,
        "read_last_api_record",
        lambda: None,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_probe_service",
        lambda base_url: RunningServiceInfo(
            is_running=True,
            base_url=base_url,
        ),
    )

    result = _detect_running_service("127.0.0.1", 9090)

    assert result.base_url == "http://127.0.0.1:9090/app"


def test_detect_running_service_uses_matching_recorded_mount(monkeypatch):
    from qwenpaw.cli import update_cmd as module
    from qwenpaw.config.utils import LastApiEndpoint

    monkeypatch.setenv("QWENPAW_BASE_PATH", "/client")
    monkeypatch.setattr(
        module,
        "read_last_api_record",
        lambda: LastApiEndpoint("127.0.0.1", 9090, "/running"),
    )
    monkeypatch.setattr(
        module,
        "_probe_service",
        lambda url: RunningServiceInfo(
            is_running=url == "http://127.0.0.1:9090/running",
            base_url=url,
        ),
    )

    assert _detect_running_service(None, None).is_running


def test_detect_running_service_falls_back_to_process_ports(
    monkeypatch,
) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    monkeypatch.setattr(
        update_cmd_module,
        "read_last_api_record",
        lambda: None,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_probe_service",
        lambda _base_url: RunningServiceInfo(is_running=False),
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_running_service_from_processes",
        lambda hosts, _record: RunningServiceInfo(
            is_running=True,
            base_url=f"http://{hosts[0]}:8088",
        ),
    )

    result = _detect_running_service(None, None)

    assert result.is_running is True
    assert result.base_url == "http://127.0.0.1:8088"


def test_update_blocks_running_service(monkeypatch) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    install_info = _install_info()

    def _detect_installation() -> InstallInfo:
        return install_info

    def _fetch_latest_version(**_: object) -> str:
        return "9.9.9"

    monkeypatch.setattr(
        update_cmd_module,
        "_detect_installation",
        _detect_installation,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_fetch_latest_version",
        _fetch_latest_version,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_running_service",
        lambda host, port: RunningServiceInfo(
            is_running=True,
            base_url="http://127.0.0.1:8088",
            version=__version__,
        ),
    )

    result = CliRunner().invoke(cli, ["update", "--yes"])

    assert result.exit_code != 0
    assert "Please stop it before running `qwenpaw update`" in result.output
    assert (
        "without `--yes` to confirm a forced `qwenpaw shutdown`"
        in result.output
    )


def test_update_can_cancel_forced_shutdown(monkeypatch) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    install_info = _install_info()

    monkeypatch.setattr(
        update_cmd_module,
        "_detect_installation",
        lambda: install_info,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_fetch_latest_version",
        lambda **_: "9.9.9",
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_running_service",
        lambda host, port: RunningServiceInfo(
            is_running=True,
            base_url="http://127.0.0.1:8088",
            version=__version__,
        ),
    )

    result = CliRunner().invoke(cli, ["update"], input="n\n")

    assert result.exit_code == 0
    assert (
        "forcibly terminate the current QwenPaw backend/frontend "
        "processes" in result.output
    )
    assert (
        "Run `qwenpaw shutdown` now and continue with the update?"
        in result.output
    )
    assert "Cancelled." in result.output


def test_update_can_force_shutdown_running_service(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    install_info = _install_info()
    spawned: dict[str, object] = {}
    service_checks = iter(
        [
            RunningServiceInfo(
                is_running=True,
                base_url="http://127.0.0.1:8088",
                version=__version__,
            ),
            RunningServiceInfo(is_running=False),
        ],
    )

    monkeypatch.setattr(update_cmd_module, "WORKING_DIR", tmp_path)
    monkeypatch.setattr(update_cmd_module.sys, "platform", "darwin")
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_installation",
        lambda: install_info,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_fetch_latest_version",
        lambda **_: "9.9.9",
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_running_service",
        lambda host, port: next(service_checks),
    )

    def _fake_shutdown(
        command,
        stdout,
        stderr,
        text,
        encoding,
        errors,
        check,
    ):
        del stdout, stderr, text, encoding, errors, check
        assert command == [
            "/tmp/venv/bin/python",
            "-m",
            "qwenpaw",
            "--port",
            "8088",
            "shutdown",
        ]

        class _Result:
            returncode = 0
            stdout = "Stopped QwenPaw processes: 1234\n"

        return _Result()

    def _fake_run_worker(plan_path: Path) -> int:
        spawned["path"] = plan_path
        spawned["plan"] = json.loads(plan_path.read_text(encoding="utf-8"))
        return 0

    monkeypatch.setattr(update_cmd_module.subprocess, "run", _fake_shutdown)
    monkeypatch.setattr(
        update_cmd_module,
        "_run_update_worker_foreground",
        _fake_run_worker,
    )

    result = CliRunner().invoke(cli, ["update"], input="y\ny\n")

    assert result.exit_code == 0
    assert "Running `qwenpaw shutdown` before updating..." in result.output
    assert "Stopped QwenPaw processes: 1234" in result.output
    assert "Starting QwenPaw update..." in result.output
    assert isinstance(spawned["path"], Path)


def test_update_can_cancel_non_pypi_override(monkeypatch) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    install_info = _install_info(source_type="editable")

    def _detect_installation() -> InstallInfo:
        return install_info

    def _fetch_latest_version(**_: object) -> str:
        return "9.9.9"

    monkeypatch.setattr(
        update_cmd_module,
        "_detect_installation",
        _detect_installation,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_fetch_latest_version",
        _fetch_latest_version,
    )

    result = CliRunner().invoke(cli, ["update"], input="n\n")

    assert result.exit_code == 0
    assert "Detected a non-PyPI installation source: editable" in result.output
    assert "Continue and replace the current installation" in result.output
    assert "Cancelled." in result.output


def test_update_can_override_non_pypi_install_with_yes(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    spawned: dict[str, object] = {}
    install_info = _install_info(source_type="editable")

    def _detect_installation() -> InstallInfo:
        return install_info

    def _fetch_latest_version(**_: object) -> str:
        return "9.9.9"

    def _detect_running_service(
        host: str | None,
        port: int | None,
    ) -> RunningServiceInfo:
        del host, port
        return RunningServiceInfo(is_running=False)

    monkeypatch.setattr(update_cmd_module, "WORKING_DIR", tmp_path)
    monkeypatch.setattr(update_cmd_module.sys, "platform", "darwin")
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_installation",
        _detect_installation,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_fetch_latest_version",
        _fetch_latest_version,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_running_service",
        _detect_running_service,
    )

    def _fake_run_worker(plan_path: Path) -> int:
        spawned["path"] = plan_path
        spawned["plan"] = json.loads(plan_path.read_text(encoding="utf-8"))
        return 0

    monkeypatch.setattr(
        update_cmd_module,
        "_run_update_worker_foreground",
        _fake_run_worker,
    )

    result = CliRunner().invoke(cli, ["update", "--yes"])

    assert result.exit_code == 0
    assert "Proceeding because `--yes` was provided." in result.output
    assert "Starting QwenPaw update..." in result.output
    assert isinstance(spawned["path"], Path)


def test_update_spawns_worker(monkeypatch, tmp_path: Path) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    spawned: dict[str, object] = {}
    install_info = _install_info()

    def _detect_installation() -> InstallInfo:
        return install_info

    def _fetch_latest_version(**_: object) -> str:
        return "9.9.9"

    def _detect_running_service(
        host: str | None,
        port: int | None,
    ) -> RunningServiceInfo:
        del host, port
        return RunningServiceInfo(is_running=False)

    monkeypatch.setattr(update_cmd_module, "WORKING_DIR", tmp_path)
    monkeypatch.setattr(update_cmd_module.sys, "platform", "darwin")
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_installation",
        _detect_installation,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_fetch_latest_version",
        _fetch_latest_version,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_running_service",
        _detect_running_service,
    )

    def _fake_run_worker(plan_path: Path) -> int:
        spawned["path"] = plan_path
        spawned["plan"] = json.loads(plan_path.read_text(encoding="utf-8"))
        return 0

    monkeypatch.setattr(
        update_cmd_module,
        "_run_update_worker_foreground",
        _fake_run_worker,
    )

    result = CliRunner().invoke(cli, ["update", "--yes"])

    assert result.exit_code == 0
    assert "Starting QwenPaw update..." in result.output
    assert isinstance(spawned["path"], Path)
    plan = spawned["plan"]
    assert plan["latest_version"] == "9.9.9"  # type: ignore [index]
    assert plan["installer_label"] == "pip"  # type: ignore [index]
    assert plan["command"][:5] == [  # type: ignore [index]
        "/tmp/venv/bin/python",
        "-m",
        "pip",
        "install",
        "--upgrade",
    ]


def test_update_prompts_when_version_is_not_comparable(
    monkeypatch,
) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    install_info = _install_info()

    def _detect_installation() -> InstallInfo:
        return install_info

    def _fetch_latest_version(**_: object) -> str:
        return "main"

    monkeypatch.setattr(
        update_cmd_module,
        "_detect_installation",
        _detect_installation,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_fetch_latest_version",
        _fetch_latest_version,
    )

    result = CliRunner().invoke(cli, ["update"], input="n\n")

    assert result.exit_code == 0
    assert "Unable to compare the current version" in result.output
    assert "Cancelled." in result.output


def test_update_can_continue_when_version_is_not_comparable(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    spawned: dict[str, object] = {}
    install_info = _install_info()

    def _detect_installation() -> InstallInfo:
        return install_info

    def _fetch_latest_version(**_: object) -> str:
        return "main"

    def _detect_running_service(
        host: str | None,
        port: int | None,
    ) -> RunningServiceInfo:
        del host, port
        return RunningServiceInfo(is_running=False)

    monkeypatch.setattr(update_cmd_module, "WORKING_DIR", tmp_path)
    monkeypatch.setattr(update_cmd_module.sys, "platform", "darwin")
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_installation",
        _detect_installation,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_fetch_latest_version",
        _fetch_latest_version,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_running_service",
        _detect_running_service,
    )

    def _fake_run_worker(plan_path: Path) -> int:
        spawned["path"] = plan_path
        spawned["plan"] = json.loads(plan_path.read_text(encoding="utf-8"))
        return 0

    monkeypatch.setattr(
        update_cmd_module,
        "_run_update_worker_foreground",
        _fake_run_worker,
    )

    result = CliRunner().invoke(cli, ["update"], input="y\ny\n")

    assert result.exit_code == 0
    assert isinstance(spawned["path"], Path)
    assert "Starting QwenPaw update..." in result.output


def test_update_returns_worker_exit_code(monkeypatch, tmp_path: Path) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    install_info = _install_info()

    monkeypatch.setattr(update_cmd_module, "WORKING_DIR", tmp_path)
    monkeypatch.setattr(update_cmd_module.sys, "platform", "darwin")
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_installation",
        lambda: install_info,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_fetch_latest_version",
        lambda **_: "9.9.9",
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_running_service",
        lambda host, port: RunningServiceInfo(is_running=False),
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_run_update_worker_foreground",
        lambda plan_path: 2,
    )

    result = CliRunner().invoke(cli, ["update", "--yes"])

    assert result.exit_code == 2
    assert "Starting QwenPaw update..." in result.output


def test_update_detaches_worker_on_windows(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from qwenpaw.cli import update_cmd as update_cmd_module

    install_info = _install_info()
    spawned: dict[str, object] = {}

    monkeypatch.setattr(update_cmd_module, "WORKING_DIR", tmp_path)
    monkeypatch.setattr(update_cmd_module.sys, "platform", "win32")
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_installation",
        lambda: install_info,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_fetch_latest_version",
        lambda **_: "9.9.9",
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_detect_running_service",
        lambda host, port: RunningServiceInfo(is_running=False),
    )

    def _fake_run_detached(plan_path: Path) -> None:
        spawned["path"] = plan_path
        spawned["plan"] = json.loads(plan_path.read_text(encoding="utf-8"))

    monkeypatch.setattr(
        update_cmd_module,
        "_run_update_worker_detached",
        _fake_run_detached,
    )
    monkeypatch.setattr(
        update_cmd_module,
        "_run_update_worker_foreground",
        lambda plan_path: pytest.fail("foreground worker should not run"),
    )

    result = CliRunner().invoke(cli, ["update", "--yes"])

    assert result.exit_code == 0
    assert "Starting QwenPaw update..." in result.output
    assert "continue after this command exits" in result.output
    assert isinstance(spawned["path"], Path)
    assert spawned["plan"]["launcher_pid"] is not None  # type: ignore[index]


def test_update_worker_waits_for_launcher_exit(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    plan_path = tmp_path / "update-plan-wait.json"
    _write_plan(
        plan_path,
        command=[
            sys.executable,
            "-u",
            "-c",
            "print('installer: done', flush=True)",
        ],
    )
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["launcher_pid"] = 4321
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    waited: list[tuple[int | None, float]] = []
    monkeypatch.setattr(
        "qwenpaw.cli.update_cmd._wait_for_process_exit",
        lambda pid, timeout=15.0: waited.append((pid, timeout)),
    )

    return_code = run_update_worker(plan_path)
    captured = capsys.readouterr()

    assert return_code == 0
    assert waited == [(4321, 15.0)]
    assert "installer: done" in captured.out


def test_run_update_worker_detached_spawns_without_capture(
    monkeypatch,
    tmp_path: Path,
) -> None:
    captured: dict[str, object] = {}

    def _fake_spawn(plan_path: Path, *, capture_output: bool = True):
        captured["path"] = plan_path
        captured["capture_output"] = capture_output
        return object()

    monkeypatch.setattr(
        "qwenpaw.cli.update_cmd._spawn_update_worker",
        _fake_spawn,
    )

    plan_path = tmp_path / "update-plan.json"
    plan_path.write_text("{}", encoding="utf-8")

    _run_update_worker_detached(plan_path)

    assert captured == {
        "path": plan_path,
        "capture_output": False,
    }


def _write_plan(
    plan_path: Path,
    *,
    command: list[str],
    current_version: str = "1.0.0",
    latest_version: str = "9.9.9",
    prepare_channels_command: list[str] | None = None,
) -> None:
    plan = {
        "current_version": current_version,
        "latest_version": latest_version,
        "installer_label": "integration-test",
        "command": command,
        "install": {},
    }
    if prepare_channels_command is not None:
        plan["prepare_channels_command"] = prepare_channels_command
    plan_path.write_text(json.dumps(plan), encoding="utf-8")


def test_update_worker_foreground_streams_output_and_cleans_plan(
    tmp_path: Path,
    capsys,
) -> None:
    """Test that the foreground worker streams child output and cleans up."""
    plan_path = tmp_path / "update-plan.json"
    _write_plan(
        plan_path,
        command=[
            sys.executable,
            "-u",
            "-c",
            (
                "print('installer: preparing', flush=True);"
                "print('installer: done', flush=True)"
            ),
        ],
    )

    return_code = _run_update_worker_foreground(plan_path)
    captured = capsys.readouterr()

    assert return_code == 0
    assert "[qwenpaw] Updating QwenPaw 1.0.0 -> 9.9.9..." in captured.out
    assert "[qwenpaw] Using installer: integration-test" in captured.out
    assert "installer: preparing" in captured.out
    assert "installer: done" in captured.out
    assert "[qwenpaw] Update completed successfully." in captured.out
    assert not plan_path.exists()


def test_update_worker_foreground_propagates_failure_exit_code(
    tmp_path: Path,
    capsys,
) -> None:
    """Test that the foreground worker returns the installer exit code."""
    plan_path = tmp_path / "update-plan-fail.json"
    _write_plan(
        plan_path,
        command=[
            sys.executable,
            "-u",
            "-c",
            (
                "import sys;"
                "print('installer: failing', flush=True);"
                "sys.exit(7)"
            ),
        ],
    )

    return_code = _run_update_worker_foreground(plan_path)
    captured = capsys.readouterr()

    assert return_code == 7
    assert "installer: failing" in captured.out
    assert "[qwenpaw] Update failed with exit code 7." in captured.out
    assert not plan_path.exists()


@pytest.mark.parametrize(
    "command,guard",
    [
        (["python", "-m", "pip", "install", "qwenpaw"], "require_pip"),
        (["uv", "pip", "install", "qwenpaw"], "require_uv"),
    ],
)
def test_update_worker_rejects_unsafe_installer(
    monkeypatch,
    tmp_path,
    capsys,
    command,
    guard,
):
    """No package download may start through an unsafe installer."""
    plan_path = tmp_path / "plan.json"
    _write_plan(plan_path, command=command)

    def reject(_):
        raise RuntimeError("Unsafe installer")

    def unexpected(*_args, **_kwargs):
        pytest.fail("Installer must not start")

    monkeypatch.setattr(f"qwenpaw.cli.update_cmd.{guard}", reject)
    monkeypatch.setattr("qwenpaw.cli.update_cmd.subprocess.Popen", unexpected)
    assert run_update_worker(plan_path) == 1
    assert not plan_path.exists()
    assert "Unsafe installer" in capsys.readouterr().out


def test_update_worker_rejects_missing_pip_before_starting(
    monkeypatch,
    tmp_path,
    capsys,
):
    plan_path = tmp_path / "plan.json"
    _write_plan(
        plan_path,
        command=["python", "-m", "pip", "install", "qwenpaw"],
    )
    monkeypatch.setattr("qwenpaw.cli.update_cmd.require_pip", lambda _: False)

    def unexpected(*_args, **_kwargs):
        pytest.fail("Missing pip must not start an update")

    monkeypatch.setattr("qwenpaw.cli.update_cmd.subprocess.Popen", unexpected)
    assert run_update_worker(plan_path) == 1
    assert not plan_path.exists()
    assert "pip is missing" in capsys.readouterr().out


@pytest.mark.parametrize(
    "prepare",
    [
        ["prepare-python", "-m", "pip", "install", "channel-sdk"],
        ["uv", "pip", "install", "channel-sdk"],
    ],
)
def test_update_worker_preflights_the_entire_command_chain(
    monkeypatch,
    tmp_path,
    capsys,
    prepare,
):
    """A bad later installer must not leave an already-upgraded host."""
    plan_path = tmp_path / "plan.json"
    _write_plan(
        plan_path,
        command=["host-python", "-m", "pip", "install", "qwenpaw"],
        prepare_channels_command=prepare,
    )
    checked = []

    def check_pip(python):
        checked.append(python)
        if python == "prepare-python":
            raise RuntimeError("Unsafe later installer")
        return True

    def check_uv(uv):
        checked.append(uv)
        raise RuntimeError("Unsafe later installer")

    def unexpected(*_args, **_kwargs):
        pytest.fail("All commands must pass preflight before the first starts")

    monkeypatch.setattr("qwenpaw.cli.update_cmd.require_pip", check_pip)
    monkeypatch.setattr("qwenpaw.cli.update_cmd.require_uv", check_uv)
    monkeypatch.setattr("qwenpaw.cli.update_cmd.subprocess.Popen", unexpected)
    assert run_update_worker(plan_path) == 1
    assert checked == ["host-python", prepare[0]]
    assert not plan_path.exists()
    assert "Unsafe later installer" in capsys.readouterr().out


def test_update_worker_runs_upgrade_before_channel_preparation(
    tmp_path,
    capsys,
):
    marker = tmp_path / "order.txt"
    plan_path = tmp_path / "plan.json"
    upgrade = [
        sys.executable,
        "-c",
        "from pathlib import Path; import sys; "
        "Path(sys.argv[1]).write_text('upgrade\\n'); print('upgraded')",
        str(marker),
    ]
    prepare = [
        sys.executable,
        "-c",
        "from pathlib import Path; import sys; p=Path(sys.argv[1]); "
        "assert p.read_text() == 'upgrade\\n'; "
        "p.write_text(p.read_text() + 'prepare\\n'); print('prepared')",
        str(marker),
    ]
    _write_plan(plan_path, command=upgrade, prepare_channels_command=prepare)

    assert run_update_worker(plan_path) == 0
    assert marker.read_text() == "upgrade\nprepare\n"
    assert not plan_path.exists()
    output = capsys.readouterr().out
    assert output.index("upgraded") < output.index("prepared")
    assert "Update completed successfully" in output


def _write_uv_venv_plan(
    plan_path: Path,
    *,
    command: list[str] | None = None,
    prepare_channels_command: list[str] | None = None,
) -> None:
    command = command or [
        sys.executable,
        "-m",
        "pip",
        "install",
        "qwenpaw",
    ]
    _write_plan(
        plan_path,
        command=command,
        prepare_channels_command=prepare_channels_command,
    )
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["install"] = {
        "installer": "uv",
        "environment_kind": "virtualenv",
        "python_executable": command[0],
    }
    plan_path.write_text(json.dumps(plan), encoding="utf-8")


@pytest.mark.parametrize(
    "rechecked",
    [
        True,
        False,
        pytest.param(RuntimeError("Unsafe pip"), id="outdated-pip"),
    ],
)
def test_uv_venv_bootstraps_missing_pip_then_rechecks(
    tmp_path,
    monkeypatch,
    rechecked,
):
    from unittest.mock import MagicMock, Mock

    from qwenpaw.cli import update_cmd

    plan_path = tmp_path / "plan.json"
    _write_uv_venv_plan(plan_path)
    check = Mock(side_effect=[False, rechecked])
    bundled = Mock()
    bootstrap = Mock()
    launch = MagicMock()
    proc = launch.return_value.__enter__.return_value
    proc.stdout = []
    proc.wait.return_value = 0
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(update_cmd, "require_pip", check)
    monkeypatch.setattr(update_cmd, "require_ensurepip", bundled)
    monkeypatch.setattr(update_cmd.subprocess, "run", bootstrap)
    monkeypatch.setattr(update_cmd.subprocess, "Popen", launch)
    assert run_update_worker(plan_path) == (0 if rechecked is True else 1)
    bundled.assert_called_once_with(sys.executable)
    bootstrap.assert_called_once_with(
        [sys.executable, "-I", "-m", "ensurepip"],
        check=True,
    )
    assert check.call_count == 2
    assert launch.call_count == int(rechecked is True)


def test_uv_venv_rejects_old_bundled_pip_before_bootstrapping(
    tmp_path,
    monkeypatch,
    capsys,
):
    from unittest.mock import Mock

    from qwenpaw.cli import update_cmd

    plan_path = tmp_path / "plan.json"
    _write_uv_venv_plan(plan_path)
    check = Mock(return_value=False)
    bundled = Mock(side_effect=RuntimeError("Unsafe bundled pip"))

    def unexpected(*_args, **_kwargs):
        pytest.fail(
            "Unsupported bundled pip must not change or update packages",
        )

    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(update_cmd, "require_pip", check)
    monkeypatch.setattr(update_cmd, "require_ensurepip", bundled)
    monkeypatch.setattr(update_cmd.subprocess, "run", unexpected)
    monkeypatch.setattr(update_cmd.subprocess, "Popen", unexpected)
    assert run_update_worker(plan_path) == 1
    check.assert_called_once_with(sys.executable)
    bundled.assert_called_once_with(sys.executable)
    assert not plan_path.exists()
    assert "Unsafe bundled pip" in capsys.readouterr().out


def test_uv_venv_does_not_update_when_ensurepip_fails(
    tmp_path,
    monkeypatch,
):
    from unittest.mock import Mock

    from qwenpaw.cli import update_cmd

    plan_path = tmp_path / "plan.json"
    _write_uv_venv_plan(plan_path)
    check = Mock(return_value=False)
    bootstrap = Mock(
        side_effect=subprocess.CalledProcessError(1, "ensurepip"),
    )

    def unexpected(*_args, **_kwargs):
        pytest.fail("Failed ensurepip must not start an update")

    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(update_cmd, "require_pip", check)
    monkeypatch.setattr(update_cmd, "require_ensurepip", Mock())
    monkeypatch.setattr(update_cmd.subprocess, "run", bootstrap)
    monkeypatch.setattr(update_cmd.subprocess, "Popen", unexpected)
    assert run_update_worker(plan_path) == 1
    check.assert_called_once_with(sys.executable)
    bootstrap.assert_called_once_with(
        [sys.executable, "-I", "-m", "ensurepip"],
        check=True,
    )
    assert not plan_path.exists()


@pytest.mark.parametrize(
    (
        "installer",
        "environment_kind",
        "plan_python",
        "command_python",
        "system_interpreter",
    ),
    [
        ("pip", "virtualenv", None, None, False),
        ("uv", "system", None, None, False),
        ("uv", "virtualenv", "/other/python", None, False),
        ("uv", "virtualenv", "/other/python", "/other/python", False),
        ("uv", "virtualenv", None, None, True),
    ],
    ids=[
        "non-uv",
        "system-environment",
        "plan-python-mismatch",
        "worker-python-mismatch",
        "system-interpreter",
    ],
)
def test_update_worker_only_bootstraps_the_selected_uv_venv(
    tmp_path,
    monkeypatch,
    installer,
    environment_kind,
    plan_python,
    command_python,
    system_interpreter,
):
    from qwenpaw.cli import update_cmd

    command_python = command_python or sys.executable
    plan_path = tmp_path / "plan.json"
    command = [command_python, "-m", "pip", "install", "qwenpaw"]
    _write_uv_venv_plan(plan_path, command=command)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["install"].update(
        installer=installer,
        environment_kind=environment_kind,
        python_executable=plan_python or sys.executable,
    )
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    def unavailable(*_args, **_kwargs):
        pytest.fail("Ineligible environments must not bootstrap pip")

    def unexpected(*_args, **_kwargs):
        pytest.fail("Missing pip must not start an update")

    monkeypatch.setattr(update_cmd, "require_pip", lambda _: False)
    monkeypatch.setattr(update_cmd, "require_ensurepip", unavailable)
    monkeypatch.setattr(update_cmd.subprocess, "run", unavailable)
    monkeypatch.setattr(update_cmd.subprocess, "Popen", unexpected)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(
        sys,
        "base_prefix",
        str(tmp_path) if system_interpreter else "/usr",
    )
    assert run_update_worker(plan_path) == 1
    assert not plan_path.exists()


def test_update_worker_does_not_bootstrap_secondary_preparation(
    tmp_path,
    monkeypatch,
):
    from unittest.mock import Mock

    from qwenpaw.cli import update_cmd

    plan_path = tmp_path / "plan.json"
    command = [sys.executable, "-m", "pip", "install", "qwenpaw"]
    _write_uv_venv_plan(
        plan_path,
        command=command,
        prepare_channels_command=command,
    )
    check = Mock(side_effect=[True, False])

    def unavailable(*_args, **_kwargs):
        pytest.fail("Preparation must not bootstrap pip")

    def unexpected(*_args, **_kwargs):
        pytest.fail("Unsafe preparation must not start an update")

    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(update_cmd, "require_pip", check)
    monkeypatch.setattr(update_cmd, "require_ensurepip", unavailable)
    monkeypatch.setattr(update_cmd.subprocess, "run", unavailable)
    monkeypatch.setattr(update_cmd.subprocess, "Popen", unexpected)
    assert run_update_worker(plan_path) == 1
    assert check.call_count == 2
    assert not plan_path.exists()


@pytest.mark.parametrize(
    ("version", "accepted"),
    [("26.2.1", False), ("26.2.2", True)],
)
def test_ensurepip_version_uses_pip_minimum(monkeypatch, version, accepted):
    from qwenpaw.utils import runtime_environment

    calls = []

    def version_probe(command, **_kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(
            command,
            0,
            f"pip {version}\n",
            "",
        )

    monkeypatch.setattr(runtime_environment.subprocess, "run", version_probe)
    if accepted:
        assert runtime_environment.require_ensurepip("chosen-python")
    else:
        with pytest.raises(RuntimeError, match="requires >= 26.2.2"):
            runtime_environment.require_ensurepip("chosen-python")
    assert calls == [
        ["chosen-python", "-I", "-m", "ensurepip", "--version"],
    ]
