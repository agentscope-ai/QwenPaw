# -*- coding: utf-8 -*-
import asyncio
import logging
import os
import subprocess
import sys
import textwrap
import time
import types
from pathlib import Path

import pytest

from qwenpaw.agents.offloader import cleanup_expired_tool_results
from qwenpaw.app import tool_result_cleanup as cleanup_module


def _age_file(path: Path, days: float) -> None:
    stamp = time.time() - days * 86400
    os.utime(path, (stamp, stamp))


def _agent_config(retention_days: int, cache_name: str = "tool_results"):
    pruning = types.SimpleNamespace(
        offload_retention_days=retention_days,
        tool_results_cache=cache_name,
    )
    light_context = types.SimpleNamespace(
        tool_result_pruning_config=pruning,
    )
    return types.SimpleNamespace(
        running=types.SimpleNamespace(
            light_context_config=light_context,
        ),
    )


def _workspace_with_cache(
    tmp_path: Path,
    name: str,
    cache_name: str = "tool_results",
) -> tuple[Path, Path]:
    workspace = tmp_path / name
    cache = workspace / cache_name
    cache.mkdir(parents=True)
    (workspace / "agent.json").write_text("{}", encoding="utf-8")
    return workspace, cache


def _patch_config(monkeypatch, tmp_path: Path, profiles, configs) -> None:
    config = types.SimpleNamespace(
        agents=types.SimpleNamespace(profiles=profiles),
    )
    monkeypatch.setattr(
        cleanup_module,
        "get_config_path",
        lambda: tmp_path / "config.json",
    )
    monkeypatch.setattr(
        cleanup_module,
        "load_config",
        lambda path=None: config,
    )

    def load_agent_config(agent_id):
        value = configs[agent_id]
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(
        cleanup_module,
        "load_agent_config",
        load_agent_config,
    )


def _profile(workspace_dir: Path, *, enabled: bool = True):
    return types.SimpleNamespace(
        enabled=enabled,
        workspace_dir=str(workspace_dir),
    )


@pytest.mark.asyncio
async def test_cleanup_prunes_all_configured_agent_caches(
    tmp_path,
    monkeypatch,
    caplog,
):
    enabled_ws, enabled_cache = _workspace_with_cache(tmp_path, "enabled")
    disabled_ws, disabled_cache = _workspace_with_cache(
        tmp_path,
        "disabled",
    )
    missing_ws, missing_cache = _workspace_with_cache(tmp_path, "missing")

    old = enabled_cache / "old.txt"
    old.write_text("old", encoding="utf-8")
    _age_file(old, days=10)
    fresh = enabled_cache / "fresh.txt"
    fresh.write_text("fresh", encoding="utf-8")

    disabled_old = disabled_cache / "old.txt"
    disabled_old.write_text("disabled", encoding="utf-8")
    _age_file(disabled_old, days=10)

    missing_old = missing_cache / "old.txt"
    missing_old.write_text("missing", encoding="utf-8")
    _age_file(missing_old, days=10)
    (missing_ws / "agent.json").unlink()

    profiles = {
        "enabled": _profile(enabled_ws),
        "disabled": _profile(disabled_ws, enabled=False),
        "missing": _profile(missing_ws),
    }
    _patch_config(
        monkeypatch,
        tmp_path,
        profiles,
        {
            "enabled": _agent_config(retention_days=5),
            "disabled": _agent_config(retention_days=5),
        },
    )

    with caplog.at_level(logging.INFO, logger=cleanup_module.logger.name):
        assert await cleanup_module.cleanup_tool_result_caches() == 2
    assert not old.exists()
    assert fresh.exists()
    assert not disabled_old.exists()
    assert missing_old.exists()
    assert "deleted=2, agents=2, skipped=1, failed=0" in caplog.text


@pytest.mark.asyncio
async def test_cleanup_continues_after_agent_config_error(
    tmp_path,
    monkeypatch,
    caplog,
):
    broken_ws, _ = _workspace_with_cache(tmp_path, "broken")
    healthy_ws, healthy_cache = _workspace_with_cache(tmp_path, "healthy")
    expired = healthy_cache / "expired.txt"
    expired.write_text("expired", encoding="utf-8")
    _age_file(expired, days=5)

    _patch_config(
        monkeypatch,
        tmp_path,
        {
            "broken": _profile(broken_ws),
            "healthy": _profile(healthy_ws),
        },
        {
            "broken": RuntimeError("bad config"),
            "healthy": _agent_config(retention_days=1),
        },
    )

    with caplog.at_level(logging.INFO, logger=cleanup_module.logger.name):
        assert await cleanup_module.cleanup_tool_result_caches() == 1
    assert not expired.exists()
    assert "agents=1, skipped=0, failed=1" in caplog.text


@pytest.mark.asyncio
async def test_cleanup_continues_after_agent_cleanup_error(
    tmp_path,
    monkeypatch,
    caplog,
):
    broken_ws, broken_cache = _workspace_with_cache(tmp_path, "broken")
    healthy_ws, healthy_cache = _workspace_with_cache(tmp_path, "healthy")
    broken_old = broken_cache / "broken.txt"
    broken_old.write_text("broken", encoding="utf-8")
    _age_file(broken_old, days=5)
    healthy_old = healthy_cache / "healthy.txt"
    healthy_old.write_text("healthy", encoding="utf-8")
    _age_file(healthy_old, days=5)

    _patch_config(
        monkeypatch,
        tmp_path,
        {
            "broken": _profile(broken_ws),
            "healthy": _profile(healthy_ws),
        },
        {
            "broken": _agent_config(retention_days=1),
            "healthy": _agent_config(retention_days=1),
        },
    )
    real_cleanup = cleanup_module.cleanup_expired_tool_results

    def flaky_cleanup(tool_results_dir, *, retention_days=5):
        if "broken" in tool_results_dir:
            raise RuntimeError("cleanup failed")
        return real_cleanup(
            tool_results_dir,
            retention_days=retention_days,
        )

    monkeypatch.setattr(
        cleanup_module,
        "cleanup_expired_tool_results",
        flaky_cleanup,
    )

    with caplog.at_level(logging.INFO, logger=cleanup_module.logger.name):
        assert await cleanup_module.cleanup_tool_result_caches() == 1
    assert broken_old.exists()
    assert not healthy_old.exists()
    assert "deleted=1, agents=1, skipped=0, failed=1" in caplog.text


@pytest.mark.asyncio
async def test_cleanup_returns_zero_when_config_cannot_load(
    monkeypatch,
    caplog,
):
    def load_config(path=None):
        raise RuntimeError("config unavailable")

    monkeypatch.setattr(cleanup_module, "get_config_path", lambda: None)
    monkeypatch.setattr(cleanup_module, "load_config", load_config)

    with caplog.at_level(logging.INFO, logger=cleanup_module.logger.name):
        assert await cleanup_module.cleanup_tool_result_caches() == 0
    assert "deleted=0, agents=0, skipped=0, failed=1" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cache_name",
    [".", "./", "..", "../outside", "ABS"],
)
async def test_cleanup_rejects_cache_paths_outside_workspace(
    tmp_path,
    monkeypatch,
    caplog,
    cache_name,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "agent.json").write_text("{}", encoding="utf-8")
    root_old = workspace / "workspace-root.txt"
    root_old.write_text("root", encoding="utf-8")
    _age_file(root_old, days=10)
    parent_old = tmp_path / "parent-root.txt"
    parent_old.write_text("parent", encoding="utf-8")
    _age_file(parent_old, days=10)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_old = outside / "outside.txt"
    outside_old.write_text("outside", encoding="utf-8")
    _age_file(outside_old, days=10)

    value = str(outside) if cache_name == "ABS" else cache_name
    _patch_config(
        monkeypatch,
        tmp_path,
        {"agent": _profile(workspace)},
        {"agent": _agent_config(retention_days=1, cache_name=value)},
    )

    with caplog.at_level(logging.WARNING, logger=cleanup_module.logger.name):
        assert await cleanup_module.cleanup_tool_result_caches() == 0
    assert root_old.exists()
    assert parent_old.exists()
    assert outside_old.exists()
    assert any(
        text in caplog.text
        for text in (
            "escapes the workspace",
            "must be relative to the workspace",
            "must not traverse parent directories",
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("cache_name", ["", "   "])
async def test_cleanup_skips_blank_cache_directory(
    tmp_path,
    monkeypatch,
    caplog,
    cache_name,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "agent.json").write_text("{}", encoding="utf-8")
    root_old = workspace / "root.txt"
    root_old.write_text("root", encoding="utf-8")
    _age_file(root_old, days=10)

    _patch_config(
        monkeypatch,
        tmp_path,
        {"agent": _profile(workspace)},
        {"agent": _agent_config(retention_days=1, cache_name=cache_name)},
    )

    with caplog.at_level(logging.INFO, logger=cleanup_module.logger.name):
        assert await cleanup_module.cleanup_tool_result_caches() == 0
    assert root_old.exists()
    assert "deleted=0, agents=0, skipped=1, failed=0" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cache_name,link_name",
    [
        ("tool_results", "tool_results"),
        ("linked/cache", "linked"),
    ],
)
async def test_cleanup_rejects_symlinked_cache_inside_workspace(
    tmp_path,
    monkeypatch,
    caplog,
    cache_name,
    link_name,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "agent.json").write_text("{}", encoding="utf-8")
    notes = workspace / "notes"
    notes.mkdir()
    cache_parts = Path(cache_name).parts
    target_dir = (
        notes.joinpath(*cache_parts[1:]) if len(cache_parts) > 1 else notes
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    old = target_dir / "old.txt"
    old.write_text("old", encoding="utf-8")
    _age_file(old, days=10)
    link = workspace / link_name
    try:
        link.symlink_to(notes, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this platform")

    _patch_config(
        monkeypatch,
        tmp_path,
        {"agent": _profile(workspace)},
        {"agent": _agent_config(retention_days=1, cache_name=cache_name)},
    )

    with caplog.at_level(logging.WARNING, logger=cleanup_module.logger.name):
        assert await cleanup_module.cleanup_tool_result_caches() == 0
    assert old.exists()
    assert "must not contain symlinks" in caplog.text


@pytest.mark.asyncio
async def test_cleanup_allows_custom_nested_cache_directory(
    tmp_path,
    monkeypatch,
):
    workspace, cache = _workspace_with_cache(
        tmp_path,
        "agent",
        cache_name="nested/cache/artifacts",
    )
    expired = cache / "expired.txt"
    expired.write_text("expired", encoding="utf-8")
    _age_file(expired, days=5)

    _patch_config(
        monkeypatch,
        tmp_path,
        {"agent": _profile(workspace)},
        {
            "agent": _agent_config(
                retention_days=1,
                cache_name="nested/cache/artifacts",
            ),
        },
    )

    assert await cleanup_module.cleanup_tool_result_caches() == 1
    assert not expired.exists()


@pytest.mark.asyncio
async def test_cleanup_skips_nonpositive_retention(
    tmp_path,
    monkeypatch,
):
    workspace, cache = _workspace_with_cache(tmp_path, "agent")
    old = cache / "old.txt"
    old.write_text("old", encoding="utf-8")
    _age_file(old, days=10)

    _patch_config(
        monkeypatch,
        tmp_path,
        {"agent": _profile(workspace)},
        {"agent": _agent_config(retention_days=0)},
    )

    assert await cleanup_module.cleanup_tool_result_caches() == 0
    assert old.exists()


def test_cleanup_function_nonpositive_retention_keeps_files(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    old = tools / "old.txt"
    old.write_text("old", encoding="utf-8")
    _age_file(old, days=10)

    assert cleanup_expired_tool_results(str(tools), retention_days=0) == 0
    assert cleanup_expired_tool_results(str(tools), retention_days=-1) == 0
    assert old.exists()


def test_cleanup_function_skips_directories_and_symlinks(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    directory = tools / "directory.txt"
    directory.mkdir()
    old = tools / "old.txt"
    old.write_text("old", encoding="utf-8")
    _age_file(old, days=10)

    assert cleanup_expired_tool_results(str(tools), retention_days=1) == 1
    assert not old.exists()
    assert directory.is_dir()

    target = tmp_path / "target.txt"
    target.write_text("target", encoding="utf-8")
    _age_file(target, days=10)
    link = tools / "link.txt"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        return
    assert cleanup_expired_tool_results(str(tools), retention_days=1) == 0
    assert link.is_symlink()
    assert target.exists()


@pytest.mark.asyncio
async def test_cleanup_uses_each_agent_retention_and_reloads_config(
    tmp_path,
    monkeypatch,
):
    old_ws, old_cache = _workspace_with_cache(tmp_path, "long-lived")
    new_ws, new_cache = _workspace_with_cache(tmp_path, "short-lived")
    old_file = old_cache / "old.txt"
    old_file.write_text("old", encoding="utf-8")
    _age_file(old_file, days=3)
    new_file = new_cache / "new.txt"
    new_file.write_text("new", encoding="utf-8")
    _age_file(new_file, days=2)

    configs = {
        "long-lived": _agent_config(retention_days=5),
        "short-lived": _agent_config(retention_days=1),
    }
    _patch_config(
        monkeypatch,
        tmp_path,
        {
            "long-lived": _profile(old_ws),
            "short-lived": _profile(new_ws),
        },
        configs,
    )

    assert await cleanup_module.cleanup_tool_result_caches() == 1
    assert old_file.exists()
    assert not new_file.exists()

    configs["long-lived"] = _agent_config(retention_days=1)
    assert await cleanup_module.cleanup_tool_result_caches() == 1
    assert not old_file.exists()


@pytest.mark.asyncio
async def test_cleanup_skips_agent_being_restored(
    tmp_path,
    monkeypatch,
    caplog,
):
    restoring_ws, restoring_cache = _workspace_with_cache(
        tmp_path,
        "restoring",
    )
    other_ws, other_cache = _workspace_with_cache(tmp_path, "other")
    restoring_old = restoring_cache / "old.txt"
    restoring_old.write_text("restoring", encoding="utf-8")
    _age_file(restoring_old, days=10)
    other_old = other_cache / "old.txt"
    other_old.write_text("other", encoding="utf-8")
    _age_file(other_old, days=10)

    _patch_config(
        monkeypatch,
        tmp_path,
        {
            "restoring": _profile(restoring_ws),
            "other": _profile(other_ws),
        },
        {
            "restoring": RuntimeError("restoring profile must not load"),
            "other": _agent_config(retention_days=1),
        },
    )
    registry = types.SimpleNamespace(
        is_agent_restoring=lambda agent_id: agent_id == "restoring",
    )

    with caplog.at_level(logging.INFO, logger=cleanup_module.logger.name):
        assert (
            await cleanup_module.cleanup_tool_result_caches(
                workspace_registry=registry,
            )
            == 1
        )
    assert restoring_old.exists()
    assert not other_old.exists()
    assert "agents=1, skipped=1, failed=0" in caplog.text


@pytest.mark.asyncio
async def test_cleanup_loop_runs_at_startup_and_passes_registry(
    monkeypatch,
):
    calls = 0
    second_pass = asyncio.Event()
    seen_registries = []
    registry = types.SimpleNamespace()

    async def fake_cleanup(workspace_registry=None):
        nonlocal calls
        calls += 1
        seen_registries.append(workspace_registry)
        if calls == 1:
            raise RuntimeError("transient failure")
        second_pass.set()
        return 0

    monkeypatch.setattr(
        cleanup_module,
        "cleanup_tool_result_caches",
        fake_cleanup,
    )

    task = asyncio.create_task(
        cleanup_module.run_tool_result_cleanup_loop(
            interval_seconds=0.01,
            workspace_registry=registry,
        ),
    )
    try:
        await asyncio.wait_for(second_pass.wait(), timeout=1)
        assert calls >= 2
        assert seen_registries[0] is registry
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


def test_lifespan_creates_and_cancels_tool_result_cleanup_task(tmp_path):
    repo_root = Path(__file__).resolve().parents[3]
    script = textwrap.dedent(
        """
        import asyncio
        import time

        from fastapi.testclient import TestClient

        import qwenpaw.app.tool_result_cleanup as cleanup
        from qwenpaw.app._app import app

        started = []
        cancelled = []

        async def fake_loop(interval_seconds=86400, workspace_registry=None):
            started.append(workspace_registry)
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.append(True)
                raise

        cleanup.run_tool_result_cleanup_loop = fake_loop

        with TestClient(app) as client:
            assert client.get("/api/version").status_code == 200
            deadline = time.time() + 5
            while not started and time.time() < deadline:
                time.sleep(0.01)
            assert started
            assert started[0] is app.state.workspace_registry
        assert cancelled == [True]
        """,
    )
    env = {
        **os.environ,
        "QWENPAW_WORKING_DIR": str(tmp_path / "work"),
        "QWENPAW_SECRET_DIR": str(tmp_path / "secrets"),
        "QWENPAW_AUTH_ENABLED": "false",
        "QWENPAW_TELEMETRY_DISABLED": "1",
        "PYTHONPATH": os.pathsep.join(
            filter(
                None,
                [
                    str(repo_root / "src"),
                    os.environ.get("PYTHONPATH", ""),
                ],
            ),
        ),
    }
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
