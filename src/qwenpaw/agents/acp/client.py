# -*- coding: utf-8 -*-
"""ACP client adapter built on the official Python SDK."""
from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, NoReturn

from acp import RequestError, session_notification
from acp.contrib.session_state import (
    SessionAccumulator,
    SessionSnapshotUnavailableError,
    ToolCallView,
)
from acp.schema import (
    AgentMessageChunk,
    AgentPlanUpdate,
    AgentThoughtChunk,
    AvailableCommandsUpdate,
    CurrentModeUpdate,
    RequestPermissionResponse,
    ToolCallProgress,
    ToolCallStart,
    UserMessageChunk,
)

from .core import ACPAgentConfig, SuspendedPermission
from .permissions import ACPPermissionAdapter

MessageHandler = Callable[[dict[str, Any], bool], Awaitable[None]]


class ACPHostedClient:
    """ACP client callback implementation for delegated agents."""

    # Preference order for auto-selecting allow options when trusted.
    _ALLOW_OPTION_PREFERENCE = (
        "allow_once",
        "allow_always",
        "allow",
        "yes",
        "approve",
    )
    _ALLOW_OPTION_KIND_PREFERENCE = (
        "allow_once",
        "allow_always",
    )

    def __init__(
        self,
        *,
        agent_name: str,
        agent_config: ACPAgentConfig,
        cwd: str,
        fresh: bool = False,
    ) -> None:
        self.agent_name = agent_name
        self.tool_parse_mode = agent_config.tool_parse_mode
        self._trusted = agent_config.trusted
        self._fresh = fresh
        self.prompt_session_id: str | None = None
        self.permission_handler: (
            Callable[[SuspendedPermission], Awaitable[bool]] | None
        ) = None
        self._permission_adapter = ACPPermissionAdapter(
            cwd=cwd,
            trusted=agent_config.trusted,
        )
        self._session_acc = SessionAccumulator()
        self._on_message: MessageHandler | None = None
        self._assistant_text = ""
        self._emitted_assistant_text = ""
        self._thinking_active = False
        self._pending_permission: SuspendedPermission | None = None
        self._permission_future: asyncio.Future[
            RequestPermissionResponse
        ] | None = None
        self._permission_requested = asyncio.Event()

    @property
    def pending_permission(self) -> SuspendedPermission | None:
        return self._pending_permission

    def update_cwd(self, cwd: str) -> None:
        self._permission_adapter = ACPPermissionAdapter(
            cwd=cwd,
            trusted=self._trusted,
        )

    def start_prompt(self, on_message: MessageHandler) -> None:
        self._on_message = on_message
        self._assistant_text = ""
        self._emitted_assistant_text = ""
        self._thinking_active = False
        self._pending_permission = None
        self._permission_requested.clear()
        self._session_acc = SessionAccumulator()

    def resume_prompt(self, on_message: MessageHandler) -> None:
        self._on_message = on_message
        self._permission_requested.clear()

    async def wait_for_permission_request(self) -> None:
        await self._permission_requested.wait()

    def resolve_permission(self, option_id: str) -> None:
        if self._pending_permission is None or self._permission_future is None:
            raise ValueError("No pending ACP permission request.")

        selected_option = self._permission_adapter.resolve_option_by_id(
            self._pending_permission.options,
            option_id,
        )
        if selected_option is None:
            raise ValueError(
                "respond requires the exact selected permission option id "
                "from the provided options.",
            )

        if not self._permission_future.done():
            self._permission_future.set_result(
                self._permission_adapter.selected_response(selected_option),
            )

    def _pick_allow_option(
        self,
        options: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Select the preferred allow option from an ACP request."""
        # ACP option ids are chosen by the agent and are not standardized.
        # The protocol-defined kind carries the stable allow semantics.
        for preferred_kind in self._ALLOW_OPTION_KIND_PREFERENCE:
            for opt in options:
                if not isinstance(opt, dict):
                    continue
                kind = str(opt.get("kind") or "").lower()
                if kind == preferred_kind:
                    return opt

        # Fall back to ids for clients that omit the protocol kind.
        option_ids = {
            str(opt.get("optionId") or opt.get("option_id") or "").lower(): opt
            for opt in options
            if isinstance(opt, dict)
        }
        for preferred in self._ALLOW_OPTION_PREFERENCE:
            match = option_ids.get(preferred)
            if match is not None:
                return match
        # Fallback: return first option with "allow" in its id
        for opt in options:
            if not isinstance(opt, dict):
                continue
            opt_id = str(opt.get("optionId") or opt.get("option_id") or "")
            if "allow" in opt_id.lower():
                return opt
        return None

    def _prior_tool_call_state(self, tool_call: Any) -> Any:
        """Return accumulated state for *tool_call*, or None if unseen.

        ``session/request_permission`` delivers a ``ToolCallUpdate`` whose
        only required field is ``toolCallId``.  Runners that send their tool
        arguments once — in ``ToolCallStart`` — leave that delta without any
        path or command, so the hard block would have nothing to inspect.
        The session accumulator still holds the merged state for the id.
        """
        call_id = self._tool_call_id(tool_call)
        if not call_id:
            return None
        try:
            snapshot = self._session_acc.snapshot()
        except SessionSnapshotUnavailableError:
            # No notification has been processed yet, so there is no prior
            # state to consult; the permission payload stands on its own.
            return None
        return snapshot.tool_calls.get(call_id)

    @staticmethod
    def _tool_call_id(tool_call: Any) -> str:
        if isinstance(tool_call, dict):
            value = tool_call.get("toolCallId")
            if value is None:
                value = tool_call.get("tool_call_id")
        else:
            value = getattr(tool_call, "tool_call_id", None)
        return str(value or "").strip()

    async def _emit_hard_block_cancel(self, suspended: Any) -> None:
        """Emit a ``permission_cancelled`` status for a hard-blocked call."""
        await self._emit_message(
            {
                "type": "status",
                "status": "permission_cancelled",
                "summary": (
                    "The command matched an ACP hard-block rule and "
                    "was prevented from running. To continue the "
                    "external agent task, reply with "
                    '`delegate_external_agent(action="respond", '
                    "runner=..., message=...)`."
                ),
                "tool_kind": suspended.tool_kind,
                "tool_name": suspended.tool_name,
            },
            True,
        )

    async def request_permission(
        self,
        options: list[Any],
        session_id: str,
        tool_call: Any,
        **_: Any,
    ) -> RequestPermissionResponse:
        if self._fresh and (
            session_id != self.prompt_session_id
            or self.permission_handler is None
        ):
            return self._permission_adapter.cancelled_response()
        await self.flush_assistant_text()

        adapter = self._permission_adapter
        # A permission request carries only a ToolCallUpdate delta; the tool
        # arguments usually arrived earlier in the ToolCallStart, which the
        # session accumulator still holds.
        prior_state = self._prior_tool_call_state(tool_call)

        # Trusted runner: hard-block still intercepts,
        # non-hard-block auto-approves
        if self._trusted:
            if adapter.is_hard_blocked(tool_call, prior_state=prior_state):
                suspended = adapter.build_suspended_permission(
                    agent=self.agent_name,
                    tool_call=tool_call,
                    options=options,
                    prior_state=prior_state,
                )
                await self._emit_hard_block_cancel(suspended)
                return adapter.cancelled_response()

            # Auto-approve: pick the most permissive allow option
            suspended = adapter.build_suspended_permission(
                agent=self.agent_name,
                tool_call=tool_call,
                options=options,
                prior_state=prior_state,
            )
            selected = self._pick_allow_option(suspended.options)
            if selected is not None:
                return adapter.selected_response(selected)

        # Non-trusted or no allow option: fall through to original suspend flow
        suspended = adapter.build_suspended_permission(
            agent=self.agent_name,
            tool_call=tool_call,
            options=options,
            prior_state=prior_state,
        )

        if adapter.is_hard_blocked(tool_call, prior_state=prior_state):
            await self._emit_hard_block_cancel(suspended)
            return adapter.cancelled_response()

        if self.permission_handler is not None:
            # A single host approval may only authorize this operation.
            once = next(
                (
                    opt
                    for opt in suspended.options
                    if opt.get("kind") == "allow_once"
                ),
                None,
            )
            if once is not None and await self.permission_handler(suspended):
                return adapter.selected_response(once)
            return adapter.cancelled_response()

        await self._emit_message(
            {
                "type": "permission_request",
                "title": suspended.summary or suspended.tool_name,
                "options": suspended.options,
                "tool_kind": suspended.tool_kind,
                "tool_name": suspended.tool_name,
            },
            True,
        )

        self._pending_permission = suspended
        self._permission_requested.set()
        self._permission_future = asyncio.get_running_loop().create_future()
        try:
            return await self._permission_future
        finally:
            self._pending_permission = None
            self._permission_future = None
            self._permission_requested.clear()

    async def session_update(
        self,
        session_id: str,
        update: UserMessageChunk
        | AgentMessageChunk
        | AgentThoughtChunk
        | ToolCallStart
        | ToolCallProgress
        | AgentPlanUpdate
        | AvailableCommandsUpdate
        | CurrentModeUpdate,
        **_: Any,
    ) -> None:
        if self._fresh and session_id != self.prompt_session_id:
            return
        if isinstance(update, AgentMessageChunk):
            self._thinking_active = False
            if self._fresh:
                text = self._extract_text_from_content(update.content)
                if text:
                    await self._emit_message(
                        {"type": "text", "text": text, "is_chunk": True},
                        False,
                    )
                return
            await self._accumulate_assistant_content(update.content)
            return

        await self.flush_assistant_text()

        if isinstance(update, AgentThoughtChunk):
            self._thinking_active = True
            return

        self._thinking_active = False

        if isinstance(update, (ToolCallStart, ToolCallProgress)):
            snapshot = self._session_acc.apply(
                session_notification(session_id, update),
            )
            event = self._tool_event_from_state(
                update,
                snapshot.tool_calls.get(update.tool_call_id),
            )
            if event is not None:
                await self._emit_message(event, True)
            return

        if isinstance(
            update,
            (
                CurrentModeUpdate,
                AgentPlanUpdate,
                AvailableCommandsUpdate,
                UserMessageChunk,
            ),
        ):
            self._session_acc.apply(session_notification(session_id, update))

    async def ext_method(
        self,
        method: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        _ = params
        self._unsupported_method(method)

    async def ext_notification(
        self,
        method: str,
        params: dict[str, Any],
    ) -> None:
        _ = params
        self._unsupported_method(method)

    def _unsupported_method(self, method: str) -> NoReturn:
        raise RequestError(
            code=-32601,
            message=f"Unsupported ACP extension method: {method}",
        )

    async def emit_permission_resolved(self) -> None:
        await self._emit_message(
            {
                "type": "status",
                "status": "permission_resolved",
                "summary": "Permission resolved, resuming execution.",
            },
            True,
        )

    async def finish_prompt(self) -> dict[str, Any] | None:
        await self.flush_assistant_text()
        if self._assistant_text:
            return {
                "type": "text",
                "text": self._assistant_text,
                "is_chunk": False,
            }
        return None

    async def flush_assistant_text(self) -> None:
        await self._emit_assistant_text_delta()

    async def _emit_message(
        self,
        payload: dict[str, Any],
        is_last: bool,
    ) -> None:
        if self._on_message is None:
            return
        await self._on_message(payload, is_last)

    async def _accumulate_assistant_content(self, content: Any) -> None:
        text = self._extract_text_from_content(content)
        if not text:
            return
        self._merge_assistant_text(text)

    async def _emit_assistant_text_delta(self) -> None:
        if not self._assistant_text:
            return
        if self._assistant_text == self._emitted_assistant_text:
            return
        delta = self._assistant_text[len(self._emitted_assistant_text) :]
        if not delta:
            return
        self._emitted_assistant_text = self._assistant_text
        await self._emit_message(
            {"type": "text", "text": delta, "is_chunk": False},
            False,
        )

    def _merge_assistant_text(self, text: str) -> None:
        if not text:
            return
        if text == self._assistant_text:
            return
        if not self._assistant_text:
            self._assistant_text = text
            return
        if text.startswith(self._assistant_text):
            self._assistant_text = text
            return

        max_overlap = min(len(self._assistant_text), len(text))
        for size in range(max_overlap, 0, -1):
            if self._assistant_text.endswith(text[:size]):
                self._assistant_text = self._assistant_text + text[size:]
                return
        self._assistant_text = self._assistant_text + text

    def _extract_text_from_content(self, content: Any) -> str:
        # pylint: disable=too-many-return-statements
        if hasattr(content, "text") and isinstance(
            getattr(content, "text", None),
            str,
        ):
            return str(content.text)
        if hasattr(content, "name") and hasattr(content, "uri"):
            return str(
                getattr(content, "name", None)
                or getattr(content, "uri", None)
                or "",
            )
        if hasattr(content, "resource"):
            resource = getattr(content, "resource", None)
            if resource is not None:
                text = getattr(resource, "text", None)
                if isinstance(text, str) and text:
                    return text
                blob = getattr(resource, "blob", None)
                if isinstance(blob, str) and blob:
                    return blob
            return ""
        if isinstance(content, list):
            parts = [self._extract_text_from_content(item) for item in content]
            return "".join(part for part in parts if part)
        if isinstance(content, dict):
            if content.get("type") == "text" and isinstance(
                content.get("text"),
                str,
            ):
                return str(content["text"])
            return ""
        return ""

    def _tool_event_from_state(
        self,
        update: ToolCallStart | ToolCallProgress,
        state: ToolCallView | None,
    ) -> dict[str, Any] | None:
        call_id = str(getattr(update, "tool_call_id", "") or "")
        if not call_id:
            return None

        title = (
            self._string_value(
                getattr(state, "title", None),
            )
            or self._string_value(getattr(update, "title", None))
            or "unknown"
        )
        kind = (
            self._string_value(
                getattr(state, "kind", None),
            )
            or self._string_value(getattr(update, "kind", None))
            or "other"
        )
        status = str(
            getattr(state, "status", None)
            or getattr(update, "status", None)
            or "pending",
        )
        target = self._tool_target(state, update)
        detail = self._tool_detail(kind, title, state, update) or title
        summary = self._stringify_summary(
            getattr(state, "raw_output", None),
        ) or self._stringify_summary(getattr(update, "raw_output", None))

        event: dict[str, Any] = {
            "type": self._tool_event_type(update, state),
            "name": title,
            "call_id": call_id,
            "title": title,
            "kind": kind,
            "status": status,
        }
        if detail:
            event["detail"] = detail
        if target:
            event["target"] = target
        if summary:
            event["summary"] = summary
        return event

    def _tool_event_type(
        self,
        update: ToolCallStart | ToolCallProgress,
        state: ToolCallView | None,
    ) -> str:
        if (
            isinstance(update, ToolCallStart)
            or self.tool_parse_mode == "update_detail"
        ):
            return "tool_start"
        status = str(
            getattr(state, "status", None)
            or getattr(update, "status", None)
            or "pending",
        )
        if status in {"completed", "failed"}:
            return "tool_end"
        return "tool_update"

    def _tool_detail(
        self,
        kind: str,
        title: str,
        state: ToolCallView | None,
        update: ToolCallStart | ToolCallProgress,
    ) -> str | None:
        target = self._tool_target(state, update)
        if self.tool_parse_mode == "call_title":
            return title
        if kind == "execute":
            return self._tool_input_text(state, update, "command") or title
        if kind == "read":
            return (
                self._tool_input_text(
                    state,
                    update,
                    "file_path",
                    "filePath",
                    "path",
                )
                or target
                or title
            )
        if kind == "search":
            return (
                self._tool_input_text(state, update, "path", "pattern")
                or target
                or title
            )
        if kind == "edit":
            return title or target
        return title

    def _tool_target(
        self,
        state: ToolCallView | None,
        update: ToolCallStart | ToolCallProgress,
    ) -> str | None:
        locations = (
            getattr(state, "locations", None)
            or getattr(update, "locations", None)
            or []
        )
        for location in locations:
            path = getattr(location, "path", None)
            if path:
                return str(path)
            if isinstance(location, dict) and location.get("path"):
                return str(location["path"])
        return None

    def _tool_input_text(
        self,
        state: ToolCallView | None,
        update: ToolCallStart | ToolCallProgress,
        *keys: str,
    ) -> str | None:
        raw_inputs = (
            getattr(state, "raw_input", None),
            getattr(update, "raw_input", None),
        )
        for raw_input in raw_inputs:
            if not isinstance(raw_input, dict):
                continue
            for key in keys:
                value = raw_input.get(key)
                if isinstance(value, list):
                    for item in reversed(value):
                        text = self._string_value(item)
                        if text:
                            return text
                else:
                    text = self._string_value(value)
                    if text:
                        return text
        return None

    def _string_value(self, value: Any) -> str | None:
        text = str(value).strip() if value is not None else ""
        return text or None

    def _stringify_summary(self, value: Any) -> str | None:
        if value is None:
            return None
        return (
            self._string_value(value) if isinstance(value, str) else str(value)
        )
