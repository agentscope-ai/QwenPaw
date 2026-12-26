# -*- coding: utf-8 -*-
"""Shared shell AST parser for governance policy and rule generalization."""

from __future__ import annotations

import ntpath
import re
import shlex
import sys
from dataclasses import dataclass
from typing import Any

from ..utils.shell_normalization import normalize_posix_line_continuations

try:
    import tree_sitter_bash
    from tree_sitter import Language, Node, Parser

    _BASH_LANGUAGE: Language | None = Language(tree_sitter_bash.language())
except Exception:  # pragma: no cover - defensive fallback
    _BASH_LANGUAGE = None
    Node = Any  # type: ignore[misc,assignment]
    Parser = Any  # type: ignore[misc,assignment]


_WINDOWS = sys.platform == f"win32"

_COMPOUND_NODE_TYPES = frozenset(
    {
        f"list",
        f"pipeline",
        f"subshell",
        f"compound_statement",
        f"if_statement",
        f"for_statement",
        f"c_style_for_statement",
        f"while_statement",
        f"case_statement",
        f"function_definition",
        f"command_substitution",
        f"process_substitution",
        f"heredoc_redirect",
        f"herestring_redirect",
    },
)

_REDIRECT_NODE_TYPES = frozenset(
    {
        f"file_redirect",
        f"redirected_statement",
        f"heredoc_redirect",
        f"herestring_redirect",
    },
)

_OUTPUT_REDIRECT_OPERATORS = frozenset({f">", f">>", f">|", f"&>", f"&>>"})

_WRAPPER_VALUE_FLAGS: dict[str, set[str]] = {
    f"command": set(),
    f"doas": {f"-u"},
    f"env": {f"-u", f"--unset", f"-C", f"--chdir"},
    f"exec": {f"-a"},
    f"nice": {f"-n", f"--adjustment"},
    f"nohup": set(),
    f"su": {f"-c", f"-s", f"-g", f"-G"},
    f"sudo": {f"-u", f"--user", f"-g", f"--group", f"-D", f"--chdir"},
    f"time": set(),
    f"timeout": {f"-k", f"--kill-after", f"-s", f"--signal"},
    f"xargs": {f"-a", f"-d", f"-E", f"-I", f"-L", f"-n", f"-P", f"-s"},
}


@dataclass(frozen=True)
class ParsedCommand:
    """One extracted shell command node with raw and unwrapped argv."""

    executable: str
    raw_executable: str
    raw_argv: tuple[str, ...]
    unwrapped_argv: tuple[str, ...]
    raw_text: str


@dataclass(frozen=True)
class ParsedShellCommand:
    """Structured parse result for a shell command string."""

    normalized: str
    commands: tuple[ParsedCommand, ...]
    is_compound: bool
    has_redirection: bool
    has_error: bool
    redirect_targets: tuple[str, ...] = ()
    has_fork_bomb: bool = False


def _extract_output_redirect_target(node: Any, windows: bool) -> str | None:
    """Return destination path for a real output ``file_redirect`` node."""
    operators = [child.type for child in node.children if not child.is_named]
    if not any(op in _OUTPUT_REDIRECT_OPERATORS for op in operators):
        return None
    destination = node.child_by_field_name(f"destination")
    if destination is None:
        return None
    return _extract_word(destination, windows)


def _is_fork_bomb_definition(node: Any, windows: bool) -> bool:
    """Return whether a ``function_definition`` defines a fork-bomb body."""
    name_node = node.child_by_field_name(f"name")
    body_node = node.child_by_field_name(f"body")
    if name_node is None or body_node is None:
        return False
    fn_name = _extract_word(name_node, windows)
    if not fn_name:
        return False
    has_background = False
    has_self_pipeline = False
    stack = [body_node]
    while stack:
        current = stack.pop()
        if not current.is_named and current.type == f"&":
            has_background = True
        if current.type == f"pipeline":
            self_calls = 0
            for child in current.named_children:
                if child.type != f"command":
                    continue
                cmd_name = child.child_by_field_name(f"name")
                if (
                    cmd_name is not None
                    and _extract_word(cmd_name, windows) == fn_name
                ):
                    self_calls += 1
            if self_calls >= 2:
                has_self_pipeline = True
        stack.extend(current.children)
    return has_background and has_self_pipeline


def _basename(word: str, windows: bool) -> str:
    """Return the executable basename normalized for the target platform."""
    base = (
        ntpath.basename(word).lower() if windows else word.rsplit(f"/", 1)[-1]
    )
    return base.lower().removesuffix(f".exe")


def _extract_word(node: Any, windows: bool) -> str:
    """Decode one AST word node, stripping balanced quotes safely."""
    raw = (node.text or b"").decode(f"utf-8", errors=f"replace")
    if windows:
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in f"\"'":
            return raw[1:-1]
        return raw
    try:
        parts = shlex.split(raw)
    except ValueError:
        return raw
    return parts[0] if len(parts) == 1 else raw


def _trailing_redirect_args(command: Any) -> list[Any]:
    """Collect words grouped after a redirect in ``redirected_statement``."""
    parent = command.parent
    if parent is not None and parent.type == f"pipeline":
        if not parent.named_children or command != parent.named_children[-1]:
            return []
        parent = parent.parent
    if parent is None or parent.type != f"redirected_statement":
        return []
    return [
        word
        for redirect in parent.children_by_field_name(f"redirect")
        for word in redirect.children_by_field_name(f"destination")[1:]
    ]


def _unwrap_command_index(args: list[str], windows: bool) -> int:
    """Advance past common command wrappers to find the real executable."""
    index = 0
    while index < len(args):
        wrapper = _basename(args[index], windows)
        if wrapper not in _WRAPPER_VALUE_FLAGS:
            break
        index += 1
        while index < len(args) and args[index].startswith(f"-"):
            flag = args[index]
            if wrapper == f"command" and (f"v" in flag or f"V" in flag):
                return len(args)
            index += 1
            if flag == f"--":
                break
            if flag in _WRAPPER_VALUE_FLAGS[wrapper]:
                index += 1
        if wrapper == f"env":
            while index < len(args) and f"=" in args[index]:
                index += 1
        if wrapper == f"timeout":
            index += 1
    return index


def parse_shell_commands(
    command: str,
    *,
    windows: bool | None = None,
) -> ParsedShellCommand:
    """Parse *command* into individual shell commands via tree-sitter-bash.

    Normalizes POSIX line continuations before parsing without collapsing
    ordinary newlines. Falls back with ``has_error=True`` if tree-sitter is
    unavailable or encounters syntax errors.
    """
    normalized = normalize_posix_line_continuations(command)
    if _BASH_LANGUAGE is None:
        return ParsedShellCommand(
            normalized=normalized,
            commands=(),
            is_compound=True,
            has_redirection=False,
            has_error=True,
        )

    is_win = _WINDOWS if windows is None else windows
    source = normalized.encode(f"utf-8", errors=f"replace")
    syntax = (
        re.sub(rb"^([ \t]*)&(?=[ \t\"'])", rb"\1 ", source)
        if is_win
        else source
    )
    root = Parser(_BASH_LANGUAGE).parse(syntax).root_node

    commands: list[ParsedCommand] = []
    redirect_targets: list[str] = []
    is_compound = False
    has_redirection = False
    has_fork_bomb = False

    non_comment_top = [
        child for child in root.named_children if child.type != f"comment"
    ]
    if len(non_comment_top) > 1:
        is_compound = True

    pending = [root]
    while pending:
        node = pending.pop()
        if node.type in _COMPOUND_NODE_TYPES:
            is_compound = True
        if node.type in _REDIRECT_NODE_TYPES:
            has_redirection = True
        if node.type == f"file_redirect":
            dest = _extract_output_redirect_target(node, is_win)
            if dest:
                redirect_targets.append(dest)
        elif node.type == f"function_definition":
            if _is_fork_bomb_definition(node, is_win):
                has_fork_bomb = True
        if node.type == f"command":
            name_node = node.child_by_field_name(f"name")
            if name_node is not None:
                word_nodes = [
                    name_node,
                    *node.children_by_field_name(f"argument"),
                    *_trailing_redirect_args(node),
                ]
                raw_argv = [
                    _extract_word(word_node, is_win)
                    for word_node in word_nodes
                ]
                if raw_argv:
                    raw_exec = _basename(raw_argv[0], is_win)
                    unwrap_idx = _unwrap_command_index(raw_argv, is_win)
                    if unwrap_idx < len(raw_argv):
                        unwrapped = tuple(raw_argv[unwrap_idx:])
                        executable = _basename(raw_argv[unwrap_idx], is_win)
                    else:
                        unwrapped = tuple(raw_argv)
                        executable = raw_exec
                    raw_text = (
                        source[node.start_byte : node.end_byte]
                        .decode(f"utf-8", errors=f"replace")
                        .strip()
                    )
                    commands.append(
                        ParsedCommand(
                            executable=executable,
                            raw_executable=raw_exec,
                            raw_argv=tuple(raw_argv),
                            unwrapped_argv=unwrapped,
                            raw_text=raw_text,
                        ),
                    )
        pending.extend(reversed(node.named_children))

    if len(commands) != 1:
        is_compound = True

    return ParsedShellCommand(
        normalized=normalized,
        commands=tuple(commands),
        is_compound=is_compound,
        has_redirection=has_redirection,
        has_error=bool(root.has_error),
        redirect_targets=tuple(redirect_targets),
        has_fork_bomb=has_fork_bomb,
    )
