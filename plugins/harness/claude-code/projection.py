"""Project only this invocation's QwenPaw MCP servers and permission rules."""

import hashlib
import re
import sys

from claude_agent_sdk import (
    HookMatcher,
    PermissionResultAllow,
    PermissionResultDeny,
)
from qwenpaw.plugins.harnesses import HarnessApprovalSummary


class ClaudeToolPolicy:
    def __init__(self, context):
        self.context = context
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
                    r"[A-Za-z0-9_.-]+", name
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

    async def _approve(self, name, arguments):
        summary = HarnessApprovalSummary(
            tool_name=name,
            title=name,
            parameters=arguments,
        )
        return (
            await self.context.request_approval(summary, timeout=300)
            == "approved"
        )

    async def before(self, data, tool_use_id, hook_context):
        raw = data.get("tool_name", "")
        if not raw.startswith("mcp__"):
            return {}
        server_id, separator, tool = raw[5:].partition("__")
        server = self.servers.get(server_id)
        policy = (
            self._policy(server, tool)
            if server and separator and tool
            else "deny"
        )
        allowed = policy == "allow"
        if policy == "ask":
            allowed = await self._approve(
                f"{server.name}.{tool}", data.get("tool_input") or {}
            )
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow" if allowed else "deny",
                "permissionDecisionReason": "QwenPaw tool policy",
            }
        }

    @property
    def hooks(self):
        return {
            "PreToolUse": [
                HookMatcher(
                    hooks=[self.before], timeout=310, on_failure="block"
                )
            ]
        }

    async def can_use_tool(self, name, arguments, permission):
        # A projected tool must pass its scoped PreToolUse decision.
        if not name.startswith("mcp__") and await self._approve(
            name, arguments
        ):
            return PermissionResultAllow()
        return PermissionResultDeny(
            message="QwenPaw did not authorize this tool"
        )
