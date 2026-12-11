"""Run a fresh ACP v1 session for each turn with host-owned public history."""

import asyncio
import json
import os
from contextlib import aclosing, asynccontextmanager, suppress

from acp import text_block
from qwenpaw.agents.acp.node_runtime import build_acp_process_env
from qwenpaw.agents.acp.service import ACPService, find_acp_command
from qwenpaw.app.mcp.feature_gate import require_mcp_ready
from qwenpaw.config.config import ACPAgentConfig, ACPConfig
from qwenpaw.plugins.errors import SDKError
from qwenpaw.plugins.harnesses import (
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
        try:
            args = json.loads(settings.get("args") or "[]")
        except (TypeError, ValueError) as exc:
            raise SDKError(
                "ACP arguments must be a JSON array of strings"
            ) from exc
        if not isinstance(args, list) or not all(
            isinstance(item, str) for item in args
        ):
            raise SDKError("ACP arguments must be a JSON array of strings")
        config = ACPAgentConfig(
            command=self.command, args=args, enabled=True, trusted=False
        )
        self.service = ACPService(
            config=ACPConfig(agents={"acp": config}), agent_id=agent_id
        )

    async def status(self, context):
        runtime_env = build_acp_process_env(dict(os.environ))
        path = find_acp_command(self.command, runtime_env)
        return HarnessStatus(
            installed=bool(path),
            available=bool(path),
            runtime_path=path,
            error=None
            if path
            else "Configure a local ACP executable in Harness settings.",
        )

    @asynccontextmanager
    async def prepare_turn(self, context, binding):
        if binding is not None:
            raise SDKError("This ACP plugin opens fresh sessions")
        if not self.command:
            raise SDKError(
                "Configure a local ACP executable in Harness settings."
            )
        async with self.service.fresh_session(
            chat_id=context.session_id, agent="acp", cwd=str(context.cwd)
        ) as session:
            yield HarnessPreparedTurn(None, session.acp_session_id, session)

    async def run_turn(self, context, request):
        if request.attachments:
            raise SDKError("This ACP agent supports text messages only.")
        if request.prepared is None:
            async with self.prepare_turn(context, None) as target:
                async with aclosing(
                    self._submit(context, target, request)
                ) as events:
                    async for event in events:
                        yield event
        else:
            async with aclosing(
                self._submit(context, request.prepared, request)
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
                    HarnessEvent(Kind.TEXT_DELTA, text=value["text"])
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
                    )
                )

        async def approve(permission):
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
                    Kind.ERROR, text=f"ACP turn ended with {reason}"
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
