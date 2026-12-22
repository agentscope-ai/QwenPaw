# -*- coding: utf-8 -*-
"""Project only this invocation's QwenPaw MCP servers and permission rules."""

import asyncio
import hashlib
import os
import re
import stat
import sys
from pathlib import Path

from claude_agent_sdk import (
    HookMatcher,
    PermissionResultAllow,
    PermissionResultDeny,
)
from qwenpaw.plugins.harnesses import HarnessApprovalSummary


_PRIVATE_HISTORY = "Only this chat's individual history files are readable."


def _write_action(path):
    try:
        path.stat()
    except FileNotFoundError:
        return "Create file"
    except OSError:
        return "Write file"
    return "Overwrite file"


def _preview(text):
    return text if len(text) <= 2000 else text[:2000] + "\n…"


class ClaudeToolPolicy:
    def __init__(self, context, *, history_files=None):
        self.context = context
        self._history = dict(history_files or {})
        self._history_dirs = {Path(path).parent for path in self._history}
        self.servers = {}
        self.config = {}
        self.environment = {}
        self.disallowed = []
        capabilities = context.runtime_capabilities
        for server in capabilities.mcp_servers if capabilities else ():
            if server.tools == () or (
                server.default_policy == "deny" and not server.tool_policies
            ):
                continue
            key = server.name
            if not re.fullmatch(r"[A-Za-z0-9_-]+", key) or "__" in key:
                key = "paw_" + hashlib.sha256(key.encode()).hexdigest()[:24]
            if key in self.servers:
                raise ValueError("Claude MCP server name collision")
            self.servers[key] = server
            if server.transport == "stdio":
                command, args = server.command, list(server.args)
                if server.cwd is not None:
                    args = [
                        "-c",
                        "import os,sys; os.chdir(sys.argv[1]); os.execvp(sys.argv[2],sys.argv[2:])",
                        str(server.cwd),
                        command,
                        *args,
                    ]
                    command = sys.executable
                config = {
                    "type": "stdio",
                    "command": command,
                    "args": args,
                    "env": self._credentials(server.revealed_env()),
                }
            else:
                config = {
                    "type": "sse" if server.transport == "sse" else "http",
                    "url": server.url,
                    "headers": self._credentials(server.revealed_headers()),
                }
            self.config[key] = config
            for name in set(server.tool_policies) | set(server.tools or ()):
                if self._policy(server, name) == "deny" and re.fullmatch(
                    r"[A-Za-z0-9_.-]+",
                    name,
                ):
                    self.disallowed.append(f"mcp__{key}__{name}")

    def _credentials(self, mapping):
        result = {}
        for key, value in mapping.items():
            name = f"QWENPAW_CLAUDE_MCP_VALUE_{len(self.environment)}"
            self.environment[name] = value
            result[key] = "${" + name + "}"
        return result

    @staticmethod
    def _policy(server, name):
        if server.tools is not None and name not in server.tools:
            return "deny"
        return server.tool_policies.get(name, server.default_policy)

    async def _approval_decision(self, name, arguments):
        # Only expose the operation being authorized. Arbitrary MCP arguments
        # may contain credentials or fields that look like host metadata.
        target = ""
        description = ""
        if name in {"Read", "Write", "Edit"} and arguments.get("file_path"):
            path = self.context.cwd / arguments["file_path"]
            target = str(path)
            if name == "Write":
                action = await asyncio.to_thread(_write_action, path)
                content = arguments.get("content", "")
                description = f"{action} · {len(content.encode())} B\n\n{_preview(content)}"
            elif name == "Edit":
                old = _preview(arguments.get("old_string", ""))
                new = _preview(arguments.get("new_string", ""))
                action = (
                    "Replace all"
                    if arguments.get("replace_all")
                    else "Replace"
                )
                description = f"{action}\n− {old}\n+ {new}"
        elif name == "Bash":
            target = str(self.context.cwd)
            description = arguments.get("command", "")
        summary = HarnessApprovalSummary(
            tool_name=name,
            title=name,
            description=description,
            parameters={"target": target} if target else {},
        )
        return await self.context.request_approval(summary, timeout=300)

    async def before(self, data, tool_use_id, hook_context):
        raw = data.get("tool_name", "")
        arguments = data.get("tool_input") or {}
        if not raw.startswith("mcp__"):
            if not self.targets_history(raw, arguments) or self.reads_history(
                raw,
                arguments,
            ):
                return {}
            # Even an in-workspace search must not span other chats.
            return self._decision(False, _PRIVATE_HISTORY)
        server_id, separator, tool = raw[5:].partition("__")
        server = self.servers.get(server_id)
        policy = (
            self._policy(server, tool)
            if server and separator and tool
            else "deny"
        )
        allowed = policy == "allow"
        if policy == "ask":
            decision = await self._approval_decision(
                f"{server.name}.{tool}",
                arguments,
            )
            if decision == "timeout":
                return self._decision(False, "QwenPaw approval timed out")
            allowed = decision == "approved"
        return self._decision(allowed, "QwenPaw tool policy")

    @staticmethod
    def _decision(allowed, reason):
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow" if allowed else "deny",
                "permissionDecisionReason": reason,
            },
        }

    @property
    def hooks(self):
        return {
            "PreToolUse": [
                HookMatcher(
                    hooks=[self.before],
                    timeout=310,
                    on_failure="block",
                ),
            ],
        }

    def bind_history(self, path):
        """Add this turn's private snapshot, never its directory."""
        path = Path(path)
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            self._history[str(path)] = (
                info.st_dev,
                info.st_ino,
                info.st_ctime_ns,
            )
            self._history_dirs.add(path.parent)

    def targets_history(self, name, arguments):
        """Keep private paths out of approval cards and public tool events."""
        if name not in {"Read", "Edit", "Write", "Grep", "Glob"}:
            return False
        path = arguments.get(
            "path" if name in {"Grep", "Glob"} else "file_path",
        )
        if not isinstance(path, str) or not self._history_dirs:
            return False
        target = Path(os.path.normpath(path))
        return any(target.is_relative_to(root) for root in self._history_dirs)

    def reads_history(self, name, arguments):
        if name not in {"Read", "Grep"}:
            return False
        path = arguments.get("file_path" if name == "Read" else "path")
        if not isinstance(path, str) or path not in self._history:
            return False
        try:
            current = Path(path).lstat()
        except OSError:
            return False
        return (
            stat.S_ISREG(current.st_mode)
            and current.st_nlink == 1
            and (current.st_dev, current.st_ino, current.st_ctime_ns)
            == self._history[path]
        )

    async def can_use_tool(self, name, arguments, permission):
        if self.reads_history(name, arguments):
            return PermissionResultAllow()
        if self.targets_history(name, arguments):
            return PermissionResultDeny(message=_PRIVATE_HISTORY)
        # A projected tool must pass its scoped PreToolUse decision.
        if not name.startswith("mcp__"):
            decision = await self._approval_decision(name, arguments)
            if decision == "approved":
                return PermissionResultAllow()
            if decision == "timeout":
                return PermissionResultDeny(
                    message="QwenPaw approval timed out",
                )
        return PermissionResultDeny(
            message="QwenPaw did not authorize this tool",
        )
