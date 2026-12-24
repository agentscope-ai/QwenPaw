# -*- coding: utf-8 -*-
"""Boot-time dependency self-heal for wiped plugin environments
(#9283, #9319): the startup gate stays read-only, but a load that
reports missing dependencies runs the standard repair path once."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from qwenpaw.plugins.architecture import PluginRecord
from qwenpaw.plugins.loader import PluginLoader


def _record(
    status: str,
    diagnostics: list[str],
    *,
    enabled: bool = True,
) -> PluginRecord:
    return PluginRecord(
        manifest=SimpleNamespace(id="creator"),
        source_path=Path("/plugins/creator"),
        enabled=enabled,
        status=status,
        diagnostics=diagnostics,
    )


def _loader():
    return object.__new__(PluginLoader)


def _wire_repair(loader, repaired, calls):
    async def fake_repair(plugin_id):
        calls.append(plugin_id)
        return repaired

    loader.repair_dependencies = fake_repair


@pytest.mark.asyncio
async def test_selfheal_runs_repair_once_for_missing_dependencies():
    loader = _loader()
    failed = _record(
        "failed",
        [
            "Plugin 'creator' is missing dependencies: "
            "tabulate, matplotlib",
        ],
    )
    repaired = _record("active", [])
    calls: list[str] = []
    _wire_repair(loader, repaired, calls)

    result = await loader._selfheal_missing_dependencies(  # pylint: disable=protected-access
        failed,
        SimpleNamespace(id="creator"),
    )

    assert calls == ["creator"]
    assert result is repaired


@pytest.mark.asyncio
async def test_selfheal_skips_unrelated_failures():
    loader = _loader()
    failed = _record("failed", ["unsupported platform: windows"])
    calls: list[str] = []
    _wire_repair(loader, _record("active", []), calls)

    result = await loader._selfheal_missing_dependencies(  # pylint: disable=protected-access
        failed,
        SimpleNamespace(id="creator"),
    )

    assert calls == []
    assert result is failed


@pytest.mark.asyncio
async def test_selfheal_skips_disabled_plugins():
    loader = _loader()
    failed = _record(
        "failed",
        ["Plugin 'creator' is missing dependencies: tabulate"],
        enabled=False,
    )
    calls: list[str] = []
    _wire_repair(loader, _record("active", []), calls)

    result = await loader._selfheal_missing_dependencies(  # pylint: disable=protected-access
        failed,
        SimpleNamespace(id="creator"),
    )

    assert calls == []
    assert result is failed


@pytest.mark.asyncio
async def test_selfheal_swallows_repair_failure():
    loader = _loader()
    failed = _record(
        "failed",
        ["Plugin 'creator' is missing dependencies: tabulate"],
    )
    calls: list[str] = []

    async def failing_repair(plugin_id):
        calls.append(plugin_id)
        raise RuntimeError("pip index unreachable")

    loader.repair_dependencies = failing_repair

    result = await loader._selfheal_missing_dependencies(  # pylint: disable=protected-access
        failed,
        SimpleNamespace(id="creator"),
    )

    assert calls == ["creator"]
    assert result is failed
