# -*- coding: utf-8 -*-
"""Show how much disk chat data uses and compact sparse databases."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

import click

if TYPE_CHECKING:
    from ..app.chats.storage_maintenance import CompactionResult, StoreUsage

_MIB = 1024 * 1024


def _human(size: int | None) -> str:
    if size is None:
        return "-"
    value = float(size)
    for unit in ("B", "KiB", "MiB"):
        if value < 1024:
            return (
                f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
            )
        value /= 1024
    return f"{value:.1f} GiB"


def _workspaces(
    workspace: Path | None,
    agent_id: str | None,
) -> list[tuple[str | None, Path]]:
    """Resolve the selected workspaces; the default is every local agent."""
    if workspace is not None:
        if agent_id is not None:
            raise click.UsageError(
                "--workspace and --agent-id cannot be combined",
            )
        return [(None, workspace)]

    from ..config import load_config

    profiles = load_config().agents.profiles
    if agent_id is not None:
        if agent_id not in profiles:
            raise click.ClickException(f"Unknown agent: {agent_id}")
        profiles = {agent_id: profiles[agent_id]}
    found = [
        (name, Path(profile.workspace_dir).expanduser())
        for name, profile in profiles.items()
    ]
    existing = [item for item in found if item[1].is_dir()]
    if not existing:
        raise click.ClickException("No agent workspace found")
    return existing


def _heading(agent: str | None, workspace: Path) -> str:
    return f"{agent}: {workspace}" if agent else str(workspace)


def _target_options(command):
    command = click.option(
        "--json",
        "as_json",
        is_flag=True,
        help="Print machine-readable JSON.",
    )(command)
    command = click.option(
        "--agent-id",
        help="Only this agent; the default is every local agent.",
    )(command)
    return click.option(
        "--workspace",
        type=click.Path(exists=True, file_okay=False, path_type=Path),
        help="Use a workspace directory instead of a configured agent.",
    )(command)


@click.group("storage")
def storage_group() -> None:
    """Inspect chat storage and reclaim unused disk space."""


def _print_store(store: "StoreUsage") -> None:
    click.echo(
        f"  {store.name:<14} {store.files:>7} {_human(store.bytes):>11} "
        f"{_human(store.live_bytes):>11} "
        f"{_human(store.reclaimable_bytes):>11}",
    )
    for origin, usage in sorted(store.origins.items()):
        click.echo(
            f"    {origin:<12} {usage['files']:>7} "
            f"{_human(usage['bytes']):>11}",
        )
    for error in store.errors:
        click.echo(f"    ! {error}")


@storage_group.command("report")
@_target_options
def report_cmd(
    workspace: Path | None,
    agent_id: str | None,
    as_json: bool,
) -> None:
    """Show disk use by store; safe while QwenPaw is running."""
    from ..app.chats.storage_maintenance import storage_report

    reports = []
    for agent, path in _workspaces(workspace, agent_id):
        try:
            reports.append((agent, path, storage_report(path)))
        except (OSError, ValueError) as exc:
            raise click.ClickException(f"{path}: {exc}") from exc
    if as_json:
        click.echo(
            json.dumps(
                [
                    {
                        "agent_id": agent,
                        "workspace": str(path),
                        "stores": [store.to_dict() for store in stores],
                    }
                    for agent, path, stores in reports
                ],
                ensure_ascii=False,
                indent=2,
            ),
        )
        return
    for agent, path, stores in reports:
        click.echo(_heading(agent, path))
        click.echo(
            f"  {'STORE':<14} {'FILES':>7} {'SIZE':>11} "
            f"{'LIVE':>11} {'RECLAIMABLE':>11}",
        )
        for store in stores:
            _print_store(store)


def _print_result(result: "CompactionResult") -> None:
    if result.status == "compacted":
        detail = (
            f"{_human(result.bytes_before)} -> {_human(result.bytes_after)}"
        )
    elif result.status == "eligible":
        detail = (
            f"{_human(result.bytes_before)}, "
            f"about {_human(result.reclaimable_bytes)} reclaimable"
        )
    else:
        detail = result.error or ""
    click.echo(f"  {result.status:<10} {result.path.name}  {detail}")


@storage_group.command("compact")
@_target_options
@click.option(
    "--dry-run/--apply",
    default=True,
    help="Preview (default) or rewrite the databases; stop QwenPaw first.",
)
@click.option(
    "--min-reclaimable-mb",
    type=click.FloatRange(min=0),
    default=8,
    show_default=True,
    help="Skip databases with less reclaimable space than this (MiB).",
)
@click.option(
    "--min-reclaimable-ratio",
    type=click.FloatRange(min=0, max=1),
    default=0.25,
    show_default=True,
    help="Skip databases whose reclaimable share is lower than this.",
)
def compact_cmd(
    workspace: Path | None,
    agent_id: str | None,
    as_json: bool,
    dry_run: bool,
    min_reclaimable_mb: float,
    min_reclaimable_ratio: float,
) -> None:
    """Return free database pages to the disk without deleting any data."""
    from ..app.chats.storage_maintenance import (
        DatabaseBusyError,
        compact_workspace,
    )

    outcomes = []
    for agent, path in _workspaces(workspace, agent_id):
        try:
            results = compact_workspace(
                path,
                apply=not dry_run,
                min_bytes=int(min_reclaimable_mb * _MIB),
                min_ratio=min_reclaimable_ratio,
            )
        except (
            OSError,
            ValueError,
            sqlite3.Error,
            DatabaseBusyError,
        ) as exc:
            raise click.ClickException(f"{path}: {exc}") from exc
        outcomes.append((agent, path, results))

    every = [result for _, _, results in outcomes for result in results]
    if as_json:
        click.echo(
            json.dumps(
                [
                    {
                        "agent_id": agent,
                        "workspace": str(path),
                        "databases": [r.to_dict() for r in results],
                    }
                    for agent, path, results in outcomes
                ],
                ensure_ascii=False,
                indent=2,
            ),
        )
    else:
        for agent, path, results in outcomes:
            click.echo(_heading(agent, path))
            shown = [r for r in results if r.status != "below-threshold"]
            for result in shown:
                _print_result(result)
            skipped = len(results) - len(shown)
            if skipped:
                click.echo(f"  {skipped} database(s) below the threshold")
            elif not results:
                click.echo("  no databases")
        if dry_run:
            total = sum(
                r.reclaimable_bytes for r in every if r.status == "eligible"
            )
            click.echo(
                f"Dry run: about {_human(total)} can be reclaimed. "
                "Stop QwenPaw and rerun with --apply.",
            )
        else:
            total = sum(
                r.bytes_before - r.bytes_after
                for r in every
                if r.status == "compacted"
            )
            click.echo(f"Reclaimed {_human(total)}.")
    if any(result.status in ("busy", "error") for result in every):
        raise SystemExit(1)
