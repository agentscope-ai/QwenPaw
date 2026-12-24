# -*- coding: utf-8 -*-
"""Deterministic rule generalization for approved tool-call targets.

Given an approved tool-call target (e.g. ``"git diff src/a.py"`` or
``"/ws/src/foo.py"``), generates a conservative prefix/path pattern without
calling any LLM.

Safety invariants:
- Never widens destructive, privilege-escalating, interpreter, or network
  downloader commands.
- Never widens compound shell commands, commands with redirections, or
  unparseable commands.
- Never drops subcommands of multi-subcommand CLIs (``git status`` stays
  exact ``git status``, never ``git *``; ``git diff a.py`` -> ``git diff *``).
- Always verifies the resulting pattern still matches the original target
  and preserves the command or parent-directory anchor.
"""

from __future__ import annotations

import logging
from fnmatch import fnmatch
from typing import Optional

from wcmatch import glob as wc_glob

from .policy import _parse_match
from .shell_parser import parse_shell_commands
from .tool_registry import DEFAULT_REGISTRY

logger = logging.getLogger(__name__)

# Rule generalization applies only to ``shell`` and ``file`` targets.
_GENERALIZABLE_TOOL_TYPES = (f"shell", f"file")

# Shell commands that must never be widened beyond an exact invocation.
_NO_GENERALIZE_COMMANDS = frozenset(
    {
        # Destructive / privilege-escalating / shell state commands.
        f"rm",
        f"rmdir",
        f"dd",
        f"mkfs",
        f"sudo",
        f"su",
        f"doas",
        f"pkexec",
        f"runas",
        f"chmod",
        f"chown",
        f"chgrp",
        f"kill",
        f"killall",
        f"pkill",
        f"reboot",
        f"shutdown",
        f"halt",
        f"poweroff",
        f"shred",
        f"eval",
        f"exec",
        f"cd",
        # Command wrappers whose real executable must not be collapsed.
        f"command",
        f"nice",
        f"nohup",
        f"time",
        f"timeout",
        # Shells, general interpreters, arbitrary exec, and network tools.
        f"bash",
        f"sh",
        f"zsh",
        f"dash",
        f"ksh",
        f"cmd",
        f"powershell",
        f"pwsh",
        f"python",
        f"python3",
        f"node",
        f"deno",
        f"bun",
        f"perl",
        f"ruby",
        f"php",
        f"awk",
        f"sed",
        f"env",
        f"xargs",
        f"find",
        f"curl",
        f"wget",
        f"ssh",
        f"scp",
        f"rsync",
    },
)

# Multi-subcommand CLIs whose first subcommand token must be preserved.
_SUBCOMMAND_TOOLS = frozenset(
    {
        f"git",
        f"gh",
        f"docker",
        f"kubectl",
        f"cargo",
        f"npm",
        f"pnpm",
        f"yarn",
        f"uv",
        f"pip",
        f"pip3",
        f"ruff",
        f"systemctl",
        f"brew",
        f"apt",
        f"apt-get",
        f"helm",
        f"terraform",
        f"poetry",
        f"conda",
    },
)

# Two-level subcommand prefixes where the third token is also a subcommand.
_NESTED_SUBCOMMANDS: dict[str, frozenset[str]] = {
    f"npm": frozenset({f"run"}),
    f"pnpm": frozenset({f"run"}),
    f"yarn": frozenset({f"run"}),
    f"docker": frozenset({f"compose", f"container", f"image", f"volume"}),
    f"git": frozenset({f"remote", f"stash", f"submodule", f"worktree"}),
    f"gh": frozenset({f"pr", f"issue", f"repo", f"run", f"workflow"}),
    f"uv": frozenset({f"pip", f"tool", f"python"}),
    f"conda": frozenset({f"env"}),
}

_GLOB_META_CHARS = frozenset(f"*?[]")

# Builtin ask sources are never generalized or persisted.
_BUILTIN_SOURCES = frozenset({f"builtin_rules"})


def _exact_match(tool_name: str, target: str) -> str:
    """Return the non-generalized literal ``ToolName(target)`` match."""
    return f"{tool_name}({target})"


def _pattern_matches_target(
    pattern: str,
    target: str,
    tool_type: str,
) -> bool:
    """Return True if ``pattern`` matches ``target`` under policy semantics."""
    if tool_type == f"file":
        norm_target = target.replace(f"\\", f"/")
        norm_pattern = pattern.replace(f"\\", f"/")
        flags = (
            wc_glob.GLOBSTAR
            | wc_glob.BRACE
            | wc_glob.NEGATE
            | wc_glob.SPLIT
            | wc_glob.DOTGLOB
        )
        if wc_glob.globmatch(norm_target, norm_pattern, flags=flags):
            return True
        if norm_pattern.endswith(f"/**"):
            if wc_glob.globmatch(norm_target, norm_pattern[:-3], flags=flags):
                return True
        return False
    return fnmatch(target, pattern)


def _is_safe_generalization(
    target: str,
    pattern: str,
    tool_type: str,
) -> bool:
    """Validate a generalized pattern before using it in a policy rule."""
    p = pattern.strip().strip(f"\"'`\u201c\u201d\u2018\u2019")
    if not p or p.strip(f"*?/ ") == f"":
        return False

    if not _pattern_matches_target(p, target, tool_type):
        return False

    if tool_type == f"shell":
        head = target.strip().split(None, 1)[0] if target.strip() else f""
        if not head or not p.startswith(head):
            return False
        if head.lower().removesuffix(f".exe") in _NO_GENERALIZE_COMMANDS:
            return False
    elif tool_type == f"file":
        sep = f"\\" if f"\\" in target and f"/" not in target else f"/"
        parent = target.rsplit(sep, 1)[0] if sep in target else f""
        if parent and not (p.startswith(f"{parent}{sep}") or p == parent):
            return False
    return True


def _has_glob_meta(token: str) -> bool:
    """Return whether a token contains wildcard metacharacters."""
    return any(ch in _GLOB_META_CHARS for ch in token)


def _shell_prefix_length(raw_executable: str, argv: tuple[str, ...]) -> int:
    """Return the token prefix length to preserve, or 0 to stay exact."""
    if len(argv) < 2:
        return 0
    if raw_executable not in _SUBCOMMAND_TOOLS:
        return 1
    subcommand = argv[1]
    if subcommand.startswith(f"-") or _has_glob_meta(subcommand):
        return 0
    prefix_len = 2
    nested = _NESTED_SUBCOMMANDS.get(raw_executable, frozenset())
    if subcommand in nested:
        if len(argv) < 3:
            return 0
        third = argv[2]
        if third.startswith(f"-") or _has_glob_meta(third):
            return 0
        prefix_len = 3
    return prefix_len if len(argv) > prefix_len else 0


def _derive_shell_pattern(target: str) -> str:
    """Derive a conservative argv-prefix pattern for a shell command."""
    parsed = parse_shell_commands(target)
    if (
        parsed.is_compound
        or parsed.has_redirection
        or parsed.has_error
        or len(parsed.commands) != 1
    ):
        return f""

    cmd = parsed.commands[0]
    if (
        cmd.raw_argv != cmd.unwrapped_argv
        or cmd.raw_executable in _NO_GENERALIZE_COMMANDS
        or cmd.executable in _NO_GENERALIZE_COMMANDS
        or cmd.executable.startswith(f"mkfs.")
    ):
        return f""

    prefix_len = _shell_prefix_length(cmd.raw_executable, cmd.raw_argv)
    if prefix_len == 0:
        return f""

    prefix_tokens = cmd.raw_argv[:prefix_len]
    if any(_has_glob_meta(tok) for tok in prefix_tokens):
        return f""

    prefix = f" ".join(prefix_tokens)
    return f"{prefix} *" if target.startswith(f"{prefix} ") else f""


def _derive_file_pattern(target: str) -> str:
    """Derive a parent-directory ``/**`` pattern for a filesystem path."""
    cleaned = target.strip()
    if not cleaned:
        return f""
    if f"/" in cleaned:
        parent, _leaf = cleaned.rsplit(f"/", 1)
        if not parent:
            return f""
        return f"{parent}/**"
    if f"\\" in cleaned:
        parent, _leaf = cleaned.rsplit(f"\\", 1)
        if not parent or parent.endswith(f":"):
            return f""
        return f"{parent}\\**"
    return f""


async def generalize_rule_match(
    tool_name: str,
    target: str,
    agent_id: Optional[str] = None,
) -> str:
    """Return a deterministic ``ToolName(pattern)`` match for an approval.

    Only ``shell`` and ``file`` tool types are widened; everything else
    (and any non-generalizable target) returns the exact ``ToolName(target)``.
    """
    del agent_id
    exact = _exact_match(tool_name, target)
    if not target or not target.strip():
        return exact

    tool_type = DEFAULT_REGISTRY.get_type(tool_name)
    if tool_type not in _GENERALIZABLE_TOOL_TYPES:
        return exact

    if tool_type == f"shell":
        pattern = _derive_shell_pattern(target)
    else:
        pattern = _derive_file_pattern(target)

    if not pattern or not _is_safe_generalization(
        target,
        pattern,
        tool_type,
    ):
        return exact

    generalized = f"{tool_name}({pattern})"
    logger.debug(
        f"generalized approved rule: %s -> %s",
        exact,
        generalized,
    )
    return generalized


async def generalize_target_for_approval(
    tool_name: str,
    target: str,
    source: str,
    agent_id: Optional[str] = None,
) -> str:
    """Generalize an approved target for the approval card and rule storage."""
    if source in _BUILTIN_SOURCES:
        return target
    try:
        match_str = await generalize_rule_match(
            tool_name,
            target,
            agent_id=agent_id,
        )
        _, pattern = _parse_match(match_str)
        return pattern
    except Exception:
        logger.debug(
            f"pre-approval generalization failed for %s(%s); "
            f"exact target used",
            tool_name,
            target,
            exc_info=True,
        )
        return target
