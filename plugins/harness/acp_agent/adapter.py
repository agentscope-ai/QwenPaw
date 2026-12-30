# -*- coding: utf-8 -*-
"""Run a fresh ACP v1 session for each turn with host-owned public history."""

import asyncio
import hashlib
import json
import os
from contextlib import aclosing, asynccontextmanager, suppress

from acp import RequestError, text_block
from qwenpaw.agents.acp.node_runtime import build_acp_process_env
from qwenpaw.agents.acp.service import ACPService, find_acp_command
from qwenpaw.app.mcp.feature_gate import require_mcp_ready
from qwenpaw.config.config import ACPAgentConfig, ACPConfig
from qwenpaw.plugins.errors import SDKError
from qwenpaw.plugins.harnesses import (
    HarnessApprovalPreset,
    HarnessApprovalSummary,
    HarnessEvent,
    HarnessEventKind as Kind,
    HarnessPreparedTurn,
    HarnessStatus,
)


class ACPBackend:
    def __init__(self, agent_id, settings):
        self.agent_id = agent_id
        self.command = (settings.get("command") or "").strip()
        args = settings.get("args", [])
        self._program = (self.command, args)
        config = ACPAgentConfig(
            command=self.command,
            args=args,
            enabled=True,
            trusted=False,
        )
        self.service = ACPService(
            config=ACPConfig(agents={"acp": config}),
            agent_id=agent_id,
        )

    async def status(self, context):
        runtime_env = build_acp_process_env(dict(os.environ))
        path = find_acp_command(self.command, runtime_env)
        if not path:
            return HarnessStatus(error="executable_missing")
        # Only test connections or discover modes on an explicit request.
        # Never send a prompt, grant permissions, or attach a chat here.
        if context.settings.get("check_connection") is True:
            from qwenpaw.app.mcp.feature_gate import MCPUnavailableError

            try:
                async with asyncio.timeout(15):
                    async with self.service.fresh_session(
                        chat_id="connection-test",
                        agent="acp",
                        cwd=str(context.cwd),
                    ) as session:
                        modes = self._modes(session.initial_state)
                        return HarnessStatus(
                            installed=True,
                            available=True,
                            runtime_path=path,
                            session_modes=tuple(modes.values()),
                        )
            except MCPUnavailableError:
                return HarnessStatus(installed=True, error="mcp_unavailable")
            except RequestError as exc:
                if exc.code == RequestError.auth_required().code:
                    return HarnessStatus(
                        installed=True,
                        requires_authentication=True,
                        error="authentication_required",
                    )
                return HarnessStatus(installed=True, error="connection_failed")
            except TimeoutError:
                return HarnessStatus(
                    installed=True,
                    error="connection_timeout",
                )
            except Exception:
                return HarnessStatus(installed=True, error="connection_failed")
        return HarnessStatus(installed=True, available=True, runtime_path=path)

    def _modes(self, state):
        """Prefer ACP configOptions. Mode names never imply permissions."""
        selectors = [
            c
            for c in getattr(state, "config_options", None) or ()
            if c.type == "select"
            and (
                c.category == "mode"
                or c.id
                in (
                    "mode",
                    "permissionMode",
                    "permission_mode",
                )
            )
        ]
        if len(selectors) > 1:
            raise SDKError("Ambiguous ACP session mode selectors")
        if selectors:
            option = selectors[0]
            key = option.id
            current = option.current_value
            choices = [
                (item.value, item)
                for group in option.options
                for item in getattr(group, "options", [group])
            ]
        elif getattr(state, "modes", None):
            key = None
            current = state.modes.current_mode_id
            choices = [(m.id, m) for m in state.modes.available_modes]
        else:
            # An empty name denotes a self-managed program, never read-only.
            key, current, choices = None, None, [(None, None)]

        modes = {}
        for value, item in choices:
            name = item.name.strip() if item else ""
            if item and (not name or len(name) > 128 or not value):
                raise SDKError("Invalid ACP session mode")
            description = (item.description or "") if item else ""
            meta = (item.field_meta or {}) if item else {}
            # Optional QwenPaw extension. Unknown values stay agent-local.
            shared = meta.get("qwenpaw.io/approvalMode")
            if shared not in (
                "read-only",
                "ask",
                "workspace-ask",
                "workspace",
                "auto",
                "full-access",
            ):
                shared = None
            # Bind consent to a program and the actual option presented.
            # The client never chooses a command or an ACP config key.
            identity = json.dumps(
                [self._program, key, value, name, description, shared],
            )
            token = hashlib.sha256(identity.encode()).hexdigest()
            if value in modes:
                raise SDKError("Duplicate ACP session mode")
            modes[value] = HarnessApprovalPreset(
                id=token,
                name=name,
                description=description[:512],
                mode=shared,
                is_default=value == current,
                settings={"config_id": key},
            )
        if current not in modes:
            raise SDKError("Invalid current ACP session mode")
        return modes

    async def _apply_mode(self, session, selection):
        if selection is None:
            # Non-Console callers have no chat-level permission selection.
            return
        modes = self._modes(session.initial_state)
        for value, option in modes.items():
            if (
                selection.get("id") != option.id
                or selection.get("name") != option.name
                or selection.get("mode") != option.mode
            ):
                continue
            if option.is_default:
                return
            key = option.settings["config_id"]
            if key is None:
                # Legacy ACP set_mode acknowledges success without a value.
                await session.conn.set_session_mode(
                    mode_id=value,
                    session_id=session.acp_session_id,
                )
                return
            result = await session.conn.set_config_option(
                config_id=key,
                session_id=session.acp_session_id,
                value=value,
            )
            confirmed = self._modes(result).get(value)
            if (
                confirmed
                and confirmed.is_default
                and confirmed.id == option.id
            ):
                return
            break
        raise SDKError(
            "ACP mode changed or could not be applied. "
            "Select the Harness permission again before sending.",
        )

    @asynccontextmanager
    async def prepare_turn(self, context, binding):
        if binding is not None:
            raise SDKError("This ACP plugin opens fresh sessions")
        if not self.command:
            raise SDKError(
                "Configure a local ACP executable in Harness settings.",
            )
        async with self.service.fresh_session(
            chat_id=context.session_id,
            agent="acp",
            cwd=str(context.cwd),
        ) as session:
            async with asyncio.timeout(15):
                await self._apply_mode(
                    session,
                    context.settings.get("session_mode"),
                )
            yield HarnessPreparedTurn(None, session.acp_session_id, session)

    async def run_turn(self, context, request):
        if request.attachments:
            raise SDKError("This ACP agent supports text messages only.")
        if request.prepared is None:
            async with self.prepare_turn(context, None) as target:
                async with aclosing(
                    self._submit(context, target, request),
                ) as events:
                    async for event in events:
                        yield event
        else:
            async with aclosing(
                self._submit(context, request.prepared, request),
            ) as events:
                async for event in events:
                    yield event

    async def _submit(self, context, target, request):
        require_mcp_ready(self.agent_id)
        session = target.handle
        updates = asyncio.Queue()

        async def on_message(value, _last):
            kind = value.get("type")
            if kind == "text":
                updates.put_nowait(
                    HarnessEvent(Kind.TEXT_DELTA, text=value["text"]),
                )
            elif kind in {"tool_start", "tool_update", "tool_end"}:
                event_kind = {
                    "tool_start": Kind.TOOL_STARTED,
                    "tool_update": Kind.TOOL_PROGRESS,
                    "tool_end": Kind.TOOL_COMPLETED,
                }[kind]
                updates.put_nowait(
                    HarnessEvent(
                        event_kind,
                        item_id=value["call_id"],
                        tool_name=value["name"],
                        text=value.get("summary", ""),
                        data={
                            "status": value.get("status"),
                            "arguments": {"detail": value.get("detail")},
                        },
                    ),
                )

        async def approve(permission):
            if (context.settings.get("session_mode") or {}).get(
                "mode",
            ) == "read-only":
                return False
            decision = await context.request_approval(
                HarnessApprovalSummary(
                    permission.tool_name,
                    permission.summary or permission.tool_name,
                    parameters={
                        "command": permission.command,
                        "paths": permission.paths,
                    },
                ),
                timeout=300,
            )
            return decision == "approved"

        async def send():
            try:
                response = await session.conn.prompt(
                    session_id=target.thread_id,
                    prompt=[text_block(request.prompt)],
                )
                await session.client.finish_prompt()
                return response.stop_reason
            finally:
                updates.put_nowait(None)

        session.client.start_prompt(on_message)
        session.client.prompt_session_id = target.thread_id
        session.client.permission_handler = approve
        task = asyncio.create_task(send())
        try:
            while (event := await updates.get()) is not None:
                yield event
            reason = await task
            if reason == "end_turn":
                yield HarnessEvent(Kind.COMPLETED)
            elif reason == "cancelled":
                yield HarnessEvent(Kind.CANCELLED)
            else:
                yield HarnessEvent(
                    Kind.ERROR,
                    text=f"ACP turn ended with {reason}",
                )
        finally:
            session.client.permission_handler = None
            session.client.prompt_session_id = None
            if not task.done():
                with suppress(Exception):
                    await asyncio.wait_for(
                        session.conn.cancel(session_id=target.thread_id),
                        timeout=1,
                    )
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    async def reset_session(self, context):
        """Each turn already owns a fresh session."""

    async def close(self):
        await self.service.close_all_sessions()
