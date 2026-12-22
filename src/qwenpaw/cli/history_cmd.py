# -*- coding: utf-8 -*-
"""Explicit maintenance for durable Scroll history."""

from pathlib import Path
import sqlite3

import click

from ..agents.context.scroll.history import HistoryStore


@click.group("history")
def history_group() -> None:
    """Inspect history databases outside normal startup."""


@history_group.command("check")
@click.argument("database", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--repair-fts",
    is_flag=True,
    help="Rebuild a damaged FTS index.",
)
def check_history(database: Path, repair_fts: bool) -> None:
    """Check DATABASE; stop its agent before repairing the index."""
    history = None
    try:
        history = HistoryStore(database, initialize=False)
        history.check_integrity(repair=repair_fts)
    except (sqlite3.Error, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        if history is not None:
            history.close()
    click.echo(f"History integrity verified: {database}")


@history_group.command("prune-tool-results")
@click.argument(
    "workspace",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
)
@click.option("--apply", is_flag=True, help="Delete the eligible archives.")
@click.option(
    "--confirm-stopped",
    is_flag=True,
    help="Confirm all writers to this workspace have been stopped.",
)
def prune_results(workspace: Path, apply: bool, confirm_stopped: bool) -> None:
    """Preview expired, unreferenced tool archives in WORKSPACE.

    Stop all writers before applying. Use only with a dedicated cache.
    """
    from filelock import FileLock

    from .tool_result_cleanup import prune_tool_results

    if apply and not confirm_stopped:
        raise click.UsageError("Stop all writers and pass --confirm-stopped")
    try:
        if apply:
            with FileLock(workspace / ".legacy-maintenance.lock", timeout=0):
                summary = prune_tool_results(workspace, apply=True)
        else:
            summary = prune_tool_results(workspace, apply=False)
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(("Applied" if apply else "Preview") + " " + summary)
