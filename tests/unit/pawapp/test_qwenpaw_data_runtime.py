# -*- coding: utf-8 -*-
from __future__ import annotations

import importlib.util
import json
import stat
import sys
from pathlib import Path

import pytest


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
RUNTIME_FILE = (
    REPOSITORY_ROOT
    / "plugins"
    / "apps"
    / "qwenpaw-data"
    / "backend"
    / "runtime.py"
)
APP_DIR = REPOSITORY_ROOT / "plugins" / "apps" / "qwenpaw-data"


def _load_runtime_module():
    spec = importlib.util.spec_from_file_location(
        "qwenpaw_data_app_runtime_under_test",
        RUNTIME_FILE,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_context_python_preserves_virtualenv_launcher_symlink(
    tmp_path: Path,
) -> None:
    runtime = _load_runtime_module()
    base_python = tmp_path / "base-python"
    base_python.write_text("", encoding="utf-8")
    launcher = tmp_path / ".venv-qwenpaw-data" / "bin" / "python"
    launcher.parent.mkdir(parents=True)
    launcher.symlink_to(base_python)
    runtime.PLUGIN_DIR = tmp_path

    selected = runtime.context_python()

    assert selected == launcher.absolute()
    assert selected != launcher.resolve()


def test_context_python_finds_runtime_in_qwenpaw_working_directory(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import qwenpaw.constant

    runtime = _load_runtime_module()
    runtime.PLUGIN_DIR = tmp_path / "installed-plugin"
    monkeypatch.setattr(qwenpaw.constant, "WORKING_DIR", tmp_path)
    monkeypatch.delenv("QWENPAW_DATA_CONTEXT_PYTHON", raising=False)
    launcher = (
        tmp_path
        / "apps"
        / "qwenpaw-data"
        / ".venv-qwenpaw-data"
        / "bin"
        / "python"
    )
    launcher.parent.mkdir(parents=True)
    launcher.touch()

    assert runtime.context_python() == launcher.absolute()


def test_runtime_packages_available_probes_service_entrypoints(
    monkeypatch,
) -> None:
    runtime = _load_runtime_module()
    checked: list[str] = []

    def find_spec(name: str) -> object:
        checked.append(name)
        return object()

    monkeypatch.setattr(runtime, "find_spec", find_spec)

    assert runtime.runtime_packages_available()
    assert checked == [
        "context_manager.api.server",
        "qwenpaw_data.host.core.api.app",
    ]


def test_runtime_packages_unavailable_when_engine_entrypoint_is_missing(
    monkeypatch,
) -> None:
    runtime = _load_runtime_module()

    def find_spec(name: str) -> object | None:
        if name == "qwenpaw_data.host.core.api.app":
            return None
        return object()

    monkeypatch.setattr(runtime, "find_spec", find_spec)

    assert not runtime.runtime_packages_available()


def test_skill_layers_return_only_category_directories(tmp_path: Path) -> None:
    runtime = _load_runtime_module()
    analytics = tmp_path / "analytics"
    (analytics / "metric-review").mkdir(parents=True)
    (analytics / "metric-review" / "SKILL.md").write_text(
        "# Metric review",
        encoding="utf-8",
    )
    (tmp_path / "empty").mkdir()

    assert runtime.skill_layers(tmp_path) == [analytics]


def test_skills_are_discovered_in_selected_data_interpreter(
    monkeypatch,
    tmp_path: Path,
) -> None:
    runtime = _load_runtime_module()
    skills = tmp_path / "skills"
    skills.mkdir()
    python = tmp_path / "data-python"
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return type("Result", (), {"stdout": str(skills)})()

    monkeypatch.delenv("QWENPAW_DATA_SKILLS_DIR", raising=False)
    monkeypatch.setattr(runtime, "DEV_DIR", tmp_path / "no-dev")
    monkeypatch.setattr(runtime, "context_python", lambda: python)
    monkeypatch.setattr(runtime.subprocess, "run", run)

    assert runtime.skills_root() == skills
    assert calls[0][0] == str(python)


def test_backend_entry_loads_with_plugin_loader_package_shape() -> None:
    module_name = "plugin_qwenpaw_data_contract_test"
    spec = importlib.util.spec_from_file_location(
        module_name,
        APP_DIR / "backend" / "main.py",
        submodule_search_locations=[str(APP_DIR)],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    module.__package__ = module_name
    module.__path__ = [str(APP_DIR)]
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
        assert module.app.app_id == "qwenpaw-data"
        assert module.plugin is module.app
    finally:
        for loaded_name in list(sys.modules):
            if loaded_name == module_name or loaded_name.startswith(
                f"{module_name}.",
            ):
                sys.modules.pop(loaded_name, None)


def test_provision_engine_mcp_creates_databridge_entry(tmp_path: Path) -> None:
    runtime = _load_runtime_module()
    path = runtime.provision_engine_mcp(
        tmp_path,
        "http://127.0.0.1:8765/",
        "cm-token",
    )
    assert path == tmp_path / "host" / "workspace" / ".mcp"
    entries = json.loads(path.read_text(encoding="utf-8"))
    assert len(entries) == 1
    entry = entries[0]
    assert entry["name"] == "databridge"
    assert entry["mcp_config"]["url"] == "http://127.0.0.1:8765/mcp/v1/cm"
    assert entry["mcp_config"]["headers"] == {
        "Authorization": "Bearer cm-token",
    }


def test_provision_engine_mcp_without_token_sends_no_auth_header(
    tmp_path: Path,
) -> None:
    runtime = _load_runtime_module()
    path = runtime.provision_engine_mcp(tmp_path, "http://cm.local", "")
    entries = json.loads(path.read_text(encoding="utf-8"))
    assert entries[0]["mcp_config"]["headers"] == {}


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX mode bits are not enforced on Windows",
)
def test_provision_engine_mcp_creates_file_with_private_mode(
    tmp_path: Path,
) -> None:
    runtime = _load_runtime_module()

    path = runtime.provision_engine_mcp(
        tmp_path,
        "http://cm.local",
        "test-token",
    )

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX mode bits are not enforced on Windows",
)
def test_provision_engine_mcp_corrects_existing_file_mode(
    tmp_path: Path,
) -> None:
    runtime = _load_runtime_module()
    path = tmp_path / "host" / "workspace" / ".mcp"
    path.parent.mkdir(parents=True)
    path.write_text("[]", encoding="utf-8")
    path.chmod(0o644)

    runtime.provision_engine_mcp(tmp_path, "http://cm.local", "test-token")

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_provision_engine_mcp_tolerates_windows_like_missing_fchmod(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _load_runtime_module()
    monkeypatch.delattr(runtime.os, "fchmod", raising=False)

    path = runtime.provision_engine_mcp(
        tmp_path,
        "http://cm.local",
        "test-token",
    )

    entries = json.loads(path.read_text(encoding="utf-8"))
    assert entries[0]["name"] == runtime.DATABRIDGE_MCP_NAME


def test_provision_engine_mcp_rejects_symlink_target(
    tmp_path: Path,
) -> None:
    runtime = _load_runtime_module()
    if not getattr(runtime.os, "O_NOFOLLOW", 0):
        pytest.skip("O_NOFOLLOW is unavailable")
    workspace = tmp_path / "host" / "workspace"
    workspace.mkdir(parents=True)
    target = tmp_path / "target.json"
    target.write_text("unchanged", encoding="utf-8")
    (workspace / ".mcp").symlink_to(target)

    with pytest.raises(OSError):
        runtime.provision_engine_mcp(
            tmp_path,
            "http://cm.local",
            "test-token",
        )

    assert target.read_text(encoding="utf-8") == "unchanged"


def test_provision_engine_mcp_upserts_and_preserves_user_entries(
    tmp_path: Path,
) -> None:
    runtime = _load_runtime_module()
    workspace = tmp_path / "host" / "workspace"
    workspace.mkdir(parents=True)
    (workspace / ".mcp").write_text(
        json.dumps(
            [
                {"name": "custom-tool", "mcp_config": {"url": "http://x"}},
                {
                    "name": "databridge",
                    "mcp_config": {"url": "http://stale:1/mcp/v1/cm"},
                },
            ],
        ),
        encoding="utf-8",
    )
    path = runtime.provision_engine_mcp(tmp_path, "http://cm:9", "t")
    entries = json.loads(path.read_text(encoding="utf-8"))
    names = [e["name"] for e in entries]
    assert names == ["databridge", "custom-tool"]
    assert entries[0]["mcp_config"]["url"] == "http://cm:9/mcp/v1/cm"


def test_provision_engine_mcp_recovers_from_corrupt_file(
    tmp_path: Path,
) -> None:
    runtime = _load_runtime_module()
    workspace = tmp_path / "host" / "workspace"
    workspace.mkdir(parents=True)
    (workspace / ".mcp").write_text("not-json{", encoding="utf-8")
    path = runtime.provision_engine_mcp(tmp_path, "http://cm:9", "")
    entries = json.loads(path.read_text(encoding="utf-8"))
    assert [e["name"] for e in entries] == ["databridge"]


def test_provision_engine_mcp_skips_without_cm_url(tmp_path: Path) -> None:
    runtime = _load_runtime_module()
    assert runtime.provision_engine_mcp(tmp_path, "", "t") is None
    assert not (tmp_path / "host").exists()
