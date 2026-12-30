# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
from pathlib import Path
import sys
import time

import click

from .plugin_cli import ExtensibleGroup

from ..utils.stdio import ensure_standard_streams
from ..utils.runtime_api import read_runtime_api

# On Windows, force UTF-8 for stdout/stderr so cron and other commands
# can handle Chinese and other non-ASCII (Linux is UTF-8 by default).
if sys.platform == "win32":
    ensure_standard_streams()
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

# pylint: disable=wrong-import-position

logger = logging.getLogger(__name__)
# Store init timings so app_cmd can re-log after setting log level to debug.
_init_timings: list[tuple[str, float]] = []
_t0_main = time.perf_counter()
_init_timings.append(("main.py loaded", 0.0))


def _record(label: str, elapsed: float) -> None:
    _init_timings.append((label, elapsed))
    logger.debug("%.3fs %s", elapsed, label)


# Timed imports below: order and placement are intentional (E402/C0413).
_t = time.perf_counter()
from ..config.utils import read_last_api_record  # noqa: E402

_record("..config.utils", time.perf_counter() - _t)

_t = time.perf_counter()
from ..__version__ import __version__  # noqa: E402

_record("..__version__", time.perf_counter() - _t)

_total = time.perf_counter() - _t0_main
_init_timings.append(("(total imports)", _total))
logger.debug("%.3fs (total imports)", _total)


def log_init_timings() -> None:
    """Emit init timing debug lines after setup_logger(debug) in app_cmd."""
    for label, elapsed in _init_timings:
        logger.debug("%.3fs %s", elapsed, label)


class LazyGroup(ExtensibleGroup):
    """Click group that supports lazy loading of subcommands."""

    def __init__(self, *args, lazy_subcommands=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.lazy_subcommands = lazy_subcommands or {}

    def parse_args(self, ctx, args):
        """Treat the first positional path as a bare TUI project directory."""
        args = list(args)
        # Click 8.x exposes this parser; pyproject.toml pins Click below 9
        # until a public replacement is available.
        parser = self.make_parser(ctx)
        _, remaining_args, _ = parser.parse_args(args=list(args))
        # Group parsing stops at the first positional argument because
        # allow_interspersed_args is False, so remaining_args is a suffix of
        # the original argument list.
        project_index = len(args) - len(remaining_args)
        project = remaining_args[0] if remaining_args else None

        # Registered commands win; otherwise the first positional path starts
        # the TUI, even when global options appear before it.
        if (
            project is not None
            and project not in self._list_builtin_commands(ctx)
            and _looks_like_project_path(project)
            and project not in self.list_commands(ctx)
        ):
            ctx.meta["tui_project"] = args.pop(project_index)
        return super().parse_args(ctx, args)

    def _list_builtin_commands(self, ctx):
        """Return all command names (both eager and lazy)."""
        base = super()._list_builtin_commands(ctx)
        return sorted(set(base) | set(self.lazy_subcommands.keys()))

    def _get_builtin_command(self, ctx, cmd_name):
        """Get command, loading lazily if needed."""
        # Try eager commands first
        cmd = super()._get_builtin_command(ctx, cmd_name)
        if cmd is not None:
            return cmd

        # Try lazy commands
        if cmd_name in self.lazy_subcommands:
            module_path, attr_name, label = self.lazy_subcommands[cmd_name]
            _t = time.perf_counter()
            try:
                module = __import__(module_path, fromlist=[attr_name])
                cmd = getattr(module, attr_name)
                _record(label, time.perf_counter() - _t)
                # Cache for next time
                self.add_command(cmd, cmd_name)
                return cmd
            except Exception as e:
                logger.error(f"Failed to load command '{cmd_name}': {e}")
                return None

        return None


def _looks_like_project_path(value: str) -> bool:
    """Return True for path-like CLI tokens intended for ``qwenpaw`` TUI."""
    if not value or value.startswith("-"):
        return False
    if value in {".", ".."}:
        return True
    if "/" in value or "\\" in value:
        return True
    return Path(value).expanduser().is_dir()


@click.group(
    cls=LazyGroup,
    invoke_without_command=True,
    context_settings={"help_option_names": ["-h", "--help"]},
    lazy_subcommands={
        "acp": ("qwenpaw.cli.acp_cmd", "acp_cmd", ".acp_cmd"),
        "app": ("qwenpaw.cli.app_cmd", "app_cmd", ".app_cmd"),
        "hub": ("qwenpaw.cli.hub_cmd", "hub_cmd", ".hub_cmd"),
        "channels": (
            "qwenpaw.cli.channels_cmd",
            "channels_group",
            ".channels_cmd",
        ),
        "channel": (
            "qwenpaw.cli.channels_cmd",
            "channels_group",
            ".channels_cmd",
        ),
        "daemon": ("qwenpaw.cli.daemon_cmd", "daemon_group", ".daemon_cmd"),
        "chats": ("qwenpaw.cli.chats_cmd", "chats_group", ".chats_cmd"),
        "chat": ("qwenpaw.cli.chats_cmd", "chats_group", ".chats_cmd"),
        "clean": ("qwenpaw.cli.clean_cmd", "clean_cmd", ".clean_cmd"),
        "cron": ("qwenpaw.cli.cron_cmd", "cron_group", ".cron_cmd"),
        "env": ("qwenpaw.cli.env_cmd", "env_group", ".env_cmd"),
        "history": (
            "qwenpaw.cli.history_cmd",
            "history_group",
            ".history_cmd",
        ),
        "init": ("qwenpaw.cli.init_cmd", "init_cmd", ".init_cmd"),
        "models": (
            "qwenpaw.cli.providers_cmd",
            "models_group",
            ".providers_cmd",
        ),
        "skills": ("qwenpaw.cli.skills_cmd", "skills_group", ".skills_cmd"),
        "storage": (
            "qwenpaw.cli.storage_cmd",
            "storage_group",
            ".storage_cmd",
        ),
        "tui": ("qwenpaw.cli.tui.launch", "tui_cmd", ".tui.launch"),
        "uninstall": (
            "qwenpaw.cli.uninstall_cmd",
            "uninstall_cmd",
            ".uninstall_cmd",
        ),
        "desktop": ("qwenpaw.cli.desktop_cmd", "desktop_cmd", ".desktop_cmd"),
        "update": ("qwenpaw.cli.update_cmd", "update_cmd", ".update_cmd"),
        "shutdown": (
            "qwenpaw.cli.shutdown_cmd",
            "shutdown_cmd",
            ".shutdown_cmd",
        ),
        "auth": ("qwenpaw.cli.auth_cmd", "auth_group", ".auth_cmd"),
        "agents": ("qwenpaw.cli.agents_cmd", "agents_group", ".agents_cmd"),
        "agent": ("qwenpaw.cli.agents_cmd", "agents_group", ".agents_cmd"),
        "plugins": (
            "qwenpaw.cli.plugin_commands",
            "plugin",
            ".plugin_commands",
        ),
        "plugin": (
            "qwenpaw.cli.plugin_commands",
            "plugin",
            ".plugin_commands",
        ),
        "task": ("qwenpaw.cli.task_cmd", "task_cmd", ".task_cmd"),
        "doctor": ("qwenpaw.cli.doctor_cmd", "doctor_cmd", ".doctor_cmd"),
        "auto": ("qwenpaw.cli.auto", "auto_group", ".auto"),
    },
)
@click.version_option(version=__version__, prog_name="QwenPaw")
@click.option("--host", default=None, help="API Host")
@click.option(
    "--port",
    default=None,
    type=int,
    help="API Port",
)
@click.pass_context
def cli(ctx: click.Context, host: str | None, port: int | None) -> None:
    """QwenPaw CLI."""
    runtime = read_runtime_api()
    record = None if runtime else read_last_api_record()
    last = runtime or record
    if last and (host is None or port is None):
        host = host or last[0]
        port = port or last[1]

    # final fallback
    host = host or "127.0.0.1"
    port = port or 8088

    ctx.ensure_object(dict)
    ctx.obj["host"] = host
    ctx.obj["port"] = port
    ctx.obj["last_api"] = record

    # Bare ``qwenpaw`` (no subcommand) opens the interactive terminal chat UI.
    # ``--help`` is handled by Click before this callback runs, and every other
    # entry point is an explicit subcommand, so this only fires for a bare
    # invocation.
    if ctx.invoked_subcommand is None:
        from .tui.launch import run_tui

        run_tui(project=ctx.meta.get("tui_project"))
