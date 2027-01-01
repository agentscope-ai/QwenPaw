# -*- coding: utf-8 -*-
"""Persist provider-neutral third-party turns in QwenPaw sessions."""

from __future__ import annotations

import asyncio
import json
import mimetypes
from pathlib import Path
from typing import Any

from agentscope.message import Msg
from agentscope.state import AgentState

from ..._session_signals import (
    TRANSCRIPT_RECORDING_READY_KEY,
    TRANSCRIPT_TURN_ID_CONTEXT_KEY,
    TURN_COMMIT_KEY,
)
from ...exceptions import LegacyMigrationError
from .._state_utils import StateProxy
from ..console_turn_state import (
    CLIENT_ID,
    prepare_console_regeneration,
    rewind_legacy_harness_turn,
)
from ...schemas import AgentResponse, Message, MessageType, RunStatus
from ...plugins.harnesses import HarnessHistoryItem, HarnessHistoryKind
from ...utils.io_utils import run_sync_io

_HISTORY_BATCH_SIZE = 16
# Set in the meta of a chat that another agent or the host started.
STARTED_BY_AGENT = "started_by_agent"


def own_console_chat(chat) -> bool:
    """Whether a user opened this chat in the Console.

    Only such a chat chooses its Harness, model and permission, and
    has its thread verified and replaced. A scheduled job's, a
    subagent's, an app's or another channel's, and one that another
    agent or the host started, runs as the Agent says, as it always
    did.
    """
    from ...app.chats.resolver import is_app_owned_chat

    return (
        chat is not None
        and getattr(chat, "channel", None) == "console"
        and getattr(chat, "source", None) == "chat"
        and not is_app_owned_chat(chat)
        and not (chat.meta or {}).get(STARTED_BY_AGENT)
        # An older chat has no such mark. Its ID, unless the calling agent
        # chose another, names that agent, which is also its user.
        and not chat.session_id.startswith(f"{chat.user_id}:to:")
    )


async def resolve_chat_harness(
    agent_backend,
    chat,
    transcript_store,
    migrated=None,
):
    """Prefer this chat's choice, then its legacy binding, then the agent."""
    if own_console_chat(chat):
        runtime = (chat.meta or {}).get("runtime_context") or {}
        if runtime.get("backend"):
            return runtime["backend"]
        if not runtime.get("backend_initialized") and transcript_store:
            # The binding is read from the chat's imported history.
            if migrated is not None:
                await migrated(
                    session_id=chat.session_id,
                    user_id=chat.user_id,
                    channel=chat.channel,
                )
            legacy = await run_sync_io(
                transcript_store.legacy_harness,
                session_id=chat.session_id,
                user_id=chat.user_id,
                channel=chat.channel,
            )
            if legacy:
                return legacy
    return agent_backend


async def session_harness(workspace, chat_id):
    """The Harness a chat runs on, by the same rule as its page shows it.

    A workspace without a transcript store or migration has no legacy
    binding to read: the chat's choice decides, else the Agent. None when
    the chat's history cannot be read. Its run then reports that as it
    starts, and takes no input meanwhile.
    """
    manager = getattr(workspace, "chat_manager", None)
    chat = await manager.get_chat(chat_id) if chat_id and manager else None
    try:
        return await resolve_chat_harness(
            getattr(workspace.config, "backend", "qwenpaw"),
            chat,
            getattr(workspace, "transcript_store", None),
            getattr(
                getattr(workspace, "session", None),
                "ensure_legacy_migrated",
                None,
            ),
        )
    except LegacyMigrationError:
        return None


class HarnessSessionBridge:
    """Materialize third-party turns in the existing session format."""

    def __init__(self, session: Any) -> None:
        self._session = session
        self._locks = {}

    def _lock(self, session_id, user_id, channel):
        key = (session_id, user_id, channel)
        if key not in self._locks:
            self._locks[key] = asyncio.Lock()
        return self._locks[key]

    async def has_history(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> bool:
        """Return whether QwenPaw already has a materialized transcript."""
        persisted = await self._session.get_session_state_dict(
            session_id,
            user_id,
            channel,
        )
        state = (persisted.get("agent") or {}).get("state") or {}
        return bool(state.get("context"))

    async def hydrate(self, *, session_id, user_id, channel, backend, history):
        async with self._lock(session_id, user_id, channel):
            await self._hydrate(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                backend=backend,
                history=history,
            )

    async def append_turn(self, *, request, response, backend, legacy=None):
        session_id = str(getattr(request, "session_id", "") or "default")
        user_id = str(getattr(request, "user_id", "") or session_id)
        channel = str(getattr(request, "channel", "") or "")
        async with self._lock(session_id, user_id, channel):
            await self._append_turn(
                request=request,
                response=response,
                backend=backend,
                legacy=legacy,
            )

    async def clear(self, *, session_id, user_id, channel):
        async with self._lock(session_id, user_id, channel):
            await self._clear(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )

    async def prepare_rewind(self, request, appended, *, turn_id, **identity):
        """Find the turn being regenerated at the end of the saved context.

        Returns what ids will not find when its replacement is saved: nothing
        when they find the turn or it saved no context, and the turn itself
        when it was saved before questions kept their ids. None when the
        context holds the turn out of reach. ``appended`` reads what the turn
        added to the context when it ended.
        """
        async with self._lock(**identity):
            saved = await self._saved_agent(**identity)
        if self._rewind(saved, request):
            return []
        turn = await run_sync_io(appended, turn_id=turn_id, **identity)
        if turn is None:
            return []
        return turn if self._rewind(saved, request, turn) else None

    async def _saved_agent(self, session_id, user_id, channel):
        """Read the built-in agent's saved data. Its state is never missing."""
        persisted = await self._session.get_session_state_dict(
            session_id,
            user_id,
            channel,
        )
        agent = persisted.get("agent")
        agent_data = dict(agent) if isinstance(agent, dict) else {}
        if not isinstance(agent_data.get("state"), dict):
            agent_data["state"] = AgentState().model_dump(mode="json")
        return agent_data

    @staticmethod
    def _rewind(agent_data, request, legacy=None) -> bool:
        """Take the turn being regenerated off the end of the saved context.

        ``legacy`` is that turn as saved before questions kept their ids.
        False, with the context unchanged, when it does not end with that turn.
        """
        try:
            prepare_console_regeneration(agent_data, request, whole_turn=True)
        except ValueError:
            return rewind_legacy_harness_turn(agent_data, legacy)
        return True

    async def _hydrate(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        backend: str,
        history: list[HarnessHistoryItem],
    ) -> None:
        """Save recovered provider history when no QwenPaw context exists."""
        if not history or await self.has_history(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
        ):
            return
        state = AgentState().model_dump(mode="json")
        state["context"] = await self._materialize_history(history, backend)
        await self._session.import_session_history(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            state={"agent": {"state": state}},
        )

    async def _append_turn(
        self,
        *,
        request: Any,
        response: AgentResponse,
        backend: str,
        legacy: list[dict[str, Any]] | None = None,
    ) -> None:
        """Append one request and its normalized output atomically."""
        session_id = str(getattr(request, "session_id", "") or "default")
        user_id = str(getattr(request, "user_id", "") or session_id)
        channel = str(getattr(request, "channel", "") or "")
        agent_data = await self._saved_agent(session_id, user_id, channel)
        state = agent_data["state"]
        request_context = getattr(request, "request_context", None) or {}
        if legacy is not None:
            # The turn to replace was found before sending. As with the
            # built-in agent, a failed replacement keeps the saved turn and a
            # successful one takes its place in the context.
            if response.status != RunStatus.Completed:
                return
            # A context that does not end with the replaced turn never held
            # it. One that holds it out of reach was refused before sending.
            # A turn that was found then without its ids must still end it.
            if not self._rewind(agent_data, request, legacy) and legacy:
                raise ValueError(
                    "The regeneration target is no longer the last turn",
                )
        context = state.get("context")
        if not isinstance(context, list):
            context = []
        context.extend(self._request_messages(request, backend))
        context.extend(self._response_messages(response, backend))
        state["context"] = context

        proxy = StateProxy()
        proxy.data = agent_data
        turn_id = request_context.get(TRANSCRIPT_TURN_ID_CONTEXT_KEY)
        save = self._session.save_session_state
        options: dict[str, Any] = {}
        if turn_id and request_context.get(TRANSCRIPT_RECORDING_READY_KEY):
            save = self._session.save_turn_session_state
            options["turn_id"] = turn_id
            if TURN_COMMIT_KEY in request_context:
                options["pending_commit"] = request_context[TURN_COMMIT_KEY]
        await save(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            agent=proxy,
            **options,
        )

    async def _clear(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        turn_id: str | None = None,
    ) -> None:
        """Replace a materialized third-party transcript with empty state."""
        proxy = StateProxy()
        proxy.data = {"state": AgentState().model_dump(mode="json")}
        save = self._session.reset_session_state
        options: dict[str, Any] = {}
        if turn_id:
            save = self._session.save_turn_session_state
            options = {"turn_id": turn_id, "reset_context": True}
        await save(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            agent=proxy,
            **options,
        )

    @classmethod
    def _request_messages(
        cls,
        request: Any,
        backend: str,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        for item in getattr(request, "input", None) or []:
            role = cls._enum_value(getattr(item, "role", None)) or "user"
            blocks = cls._content_blocks(getattr(item, "content", None))
            if not blocks:
                continue
            # Native regeneration validates the last question by identity
            # before filtering out copies of external turns.
            receipt = (getattr(item, "metadata", None) or {}).get(CLIENT_ID)
            message = cls._msg_dump(
                name=role,
                role=role,
                content=blocks,
                backend=backend,
                extra={CLIENT_ID: receipt} if receipt else None,
            )
            if getattr(item, "id", None):
                message["id"] = item.id
            messages.append(message)
        return messages

    async def _materialize_history(
        self,
        history: list[HarnessHistoryItem],
        backend: str,
    ) -> list[dict[str, Any]]:
        """Convert a stable history order in bounded worker batches."""
        snapshot = list(history)
        messages: list[dict[str, Any]] = []
        for start in range(0, len(snapshot), _HISTORY_BATCH_SIZE):
            messages.extend(
                await run_sync_io(
                    self._history_messages,
                    snapshot[start : start + _HISTORY_BATCH_SIZE],
                    backend,
                ),
            )
        return messages

    @classmethod
    def _history_messages(
        cls,
        history: list[HarnessHistoryItem],
        backend: str,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        for item in history:
            role = (
                "user" if item.kind == HarnessHistoryKind.USER else "assistant"
            )
            if item.kind == HarnessHistoryKind.REASONING:
                block = {"type": "thinking", "thinking": item.text}
            elif item.kind == HarnessHistoryKind.TOOL_CALL:
                arguments = item.data.get("arguments") or {}
                block = {
                    "type": "tool_call",
                    "id": item.item_id,
                    "name": item.tool_name or "tool",
                    "input": json.dumps(
                        arguments,
                        ensure_ascii=False,
                        default=str,
                    ),
                }
            elif item.kind == HarnessHistoryKind.TOOL_OUTPUT:
                role = "assistant"
                block = {
                    "type": "tool_result",
                    "id": item.item_id,
                    "name": item.tool_name or "tool",
                    "output": item.text,
                }
            else:
                block = {"type": "text", "text": item.text}
            messages.append(
                cls._msg_dump(
                    name=role,
                    role=role,
                    content=[block],
                    backend=backend,
                    extra={"provider_item_id": item.item_id},
                ),
            )
        return messages

    @classmethod
    def _response_messages(
        cls,
        response: AgentResponse,
        backend: str,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        for item in response.output:
            block = cls._output_block(item)
            if block is None:
                continue
            role = cls._enum_value(item.role) or "assistant"
            if role == "tool":
                role = "assistant"
            messages.append(
                cls._msg_dump(
                    name=role,
                    role=role,
                    content=[block],
                    backend=backend,
                    extra={
                        "response_id": response.id,
                        "message_id": item.id,
                        "status": cls._enum_value(item.status),
                    },
                ),
            )
        error = getattr(response, "error", None)
        if error and not messages:
            text = (
                str(error.get("message") or error)
                if isinstance(error, dict)
                else str(error)
            )
            messages.append(
                cls._msg_dump(
                    name="assistant",
                    role="assistant",
                    content=[{"type": "text", "text": text}],
                    backend=backend,
                    extra={"status": "failed"},
                ),
            )
        return messages

    @classmethod
    # pylint: disable=too-many-return-statements
    def _output_block(cls, message: Message) -> dict[str, Any] | None:
        content = message.content[0] if message.content else None
        if content is None:
            return None
        message_type = cls._enum_value(message.type)
        if message_type == MessageType.MESSAGE.value:
            return {
                "type": "text",
                "text": str(getattr(content, "text", "") or ""),
            }
        if message_type == MessageType.REASONING.value:
            return {
                "type": "thinking",
                "thinking": str(getattr(content, "text", "") or ""),
            }
        data = getattr(content, "data", None)
        if not isinstance(data, dict):
            return None
        if message_type == MessageType.PLUGIN_CALL.value:
            return {
                "type": "tool_call",
                "id": str(data.get("call_id") or message.id),
                "name": str(data.get("name") or "tool"),
                "input": str(data.get("arguments") or "{}"),
            }
        if message_type == MessageType.PLUGIN_CALL_OUTPUT.value:
            output = data.get("output")
            if isinstance(output, (dict, list)):
                output = json.dumps(output, ensure_ascii=False)
            return {
                "type": "tool_result",
                "id": str(data.get("call_id") or message.id),
                "name": str(data.get("name") or "tool"),
                "output": str(output or ""),
            }
        return None

    @staticmethod
    def _content_blocks(content: Any) -> list[dict[str, Any]]:
        if isinstance(content, str):
            return [{"type": "text", "text": content}]
        blocks: list[dict[str, Any]] = []
        for item in content or []:
            text = getattr(item, "text", None)
            if text:
                blocks.append({"type": "text", "text": str(text)})
                continue
            content_type = HarnessSessionBridge._enum_value(
                getattr(item, "type", None),
            )
            field_by_type = {
                "image": "image_url",
                "audio": "data",
                "video": "video_url",
                "file": "file_url",
            }
            field = field_by_type.get(content_type)
            source = getattr(item, field, None) if field else None
            if not source:
                continue
            source_text = str(source)
            if "://" not in source_text and not source_text.startswith(
                "data:",
            ):
                source_text = (
                    Path(source_text).expanduser().absolute().as_uri()
                )
            default_media_types = {
                "image": "image/png",
                "audio": "audio/mpeg",
                "video": "video/mp4",
                "file": "application/octet-stream",
            }
            media_type = (
                mimetypes.guess_type(str(source))[0]
                or default_media_types[content_type]
            )
            block: dict[str, Any] = {
                "type": "data",
                "source": {
                    "type": "url",
                    "url": source_text,
                    "media_type": media_type,
                },
            }
            if content_type == "file":
                block["name"] = getattr(item, "filename", None)
            blocks.append(block)
        return blocks

    @staticmethod
    def _msg_dump(
        *,
        name: str,
        role: str,
        content: list[dict[str, Any]],
        backend: str,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        metadata = {"third_party_backend": backend}
        metadata.update(extra or {})
        message = Msg(
            name=name,
            role=role,
            content=content,
            metadata=metadata,
        )
        return message.model_dump(mode="json")

    @staticmethod
    def _enum_value(value: Any) -> str:
        return str(getattr(value, "value", value) or "")


__all__ = ["HarnessSessionBridge"]
