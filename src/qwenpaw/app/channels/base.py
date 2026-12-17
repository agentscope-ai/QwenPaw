# -*- coding: utf-8 -*-
# pylint: disable=too-many-branches,too-many-statements,unused-argument
# pylint: disable=too-many-public-methods,unnecessary-pass
"""
Base Channel: bound to AgentRequest/AgentResponse, unified by process.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import time
from abc import ABC
from collections import OrderedDict
from contextlib import (
    AsyncExitStack,
    aclosing,
    asynccontextmanager,
    contextmanager,
)
from contextvars import ContextVar
from dataclasses import dataclass, replace as dataclass_replace
from copy import deepcopy
from pathlib import Path
from typing import (
    Optional,
    Dict,
    Any,
    List,
    Union,
    AsyncIterator,
    AsyncGenerator,
    Awaitable,
    Callable,
    TYPE_CHECKING,
)

from anyio import BrokenResourceError, create_memory_object_stream

from qwenpaw.schemas import (
    Event,
    RunStatus,
    TextSegment,
    ContentType,
    TextContent,
    ImageContent,
    VideoContent,
    AudioContent,
    FileContent,
    RefusalContent,
    MessageType,
)

from .renderer import ChannelDisplayConfig, MessageRenderer, RenderStyle
from .schema import ChannelType
from .access_control import get_access_control_store
from .private_reply import PrivateReply, PrivateReplyTarget
from .input_capacity import (
    MAX_INPUT_BYTES,
    MAX_WAITING,
    ingress_time,
    input_size,
)
from ...channel_protocol.outbound_budget import await_send, send_budget
from .command_registry import (
    SESSION_COMMAND_INTENTS,
    queue_control,
    queue_feedback,
    session_command,
    session_command_error,
    session_command_request,
)
from ...config.utils import load_config
from ...exceptions import ReplyDeliveryError
from ..sessions.events import DEFAULT_SUBSCRIBER_QUEUE_MAX
from ..sessions.runtime import AgentRun, current_run
from ...utils.io_utils import run_async_to_completion, run_sync_io
from ...runtime.session_input import InputReceipt, SessionInput, reply_scope

# Optional callback to enqueue payload (set by manager)
EnqueueCallback = Optional[Callable[[Any], None]]

# Called when a user-originated reply was sent (channel, user_id, session_id)
OnReplySent = Optional[Callable[[str, str, str], Awaitable[None]]]

logger = logging.getLogger(__name__)


async def _await_reply_delivery(operation: Awaitable[None]) -> None:
    """Keep platform failures distinct from model and persistence failures."""
    try:
        await operation
    except ReplyDeliveryError:
        raise
    except Exception as exc:
        raise ReplyDeliveryError("Native reply delivery failed") from exc


@dataclass(frozen=True, eq=False)
class ReplyText:
    """The run and optional steering segment that own candidate text."""

    run: AgentRun | None
    segment: TextSegment | None

    @classmethod
    def for_event(cls, event):
        if event is None:
            return None
        run = current_run.get()
        segment = getattr(event, "_segment", None)
        metadata = getattr(event, "metadata", None) or {}
        if segment is None and metadata.get("segment_end") == "steering":
            segment = TextSegment(superseded=True)
        return cls(run, segment) if run is not None or segment else None

    def __eq__(self, other):
        if not isinstance(other, ReplyText):
            return NotImplemented
        return self.run is other.run and self.segment is other.segment

    @property
    def superseded(self):
        return bool(
            (self.run and self.run.stopping)
            or (self.segment and self.segment.superseded),
        )


# Renderers can split or batch a message before its platform call.
# Tool facts and control sends have no candidate-text binding.
native_reply_text: ContextVar[ReplyText | None] = ContextVar(
    "native_reply_text",
    default=None,
)


_TOOL_OUTPUT_MESSAGE_TYPES = {
    MessageType.FUNCTION_CALL_OUTPUT,
    MessageType.PLUGIN_CALL_OUTPUT,
    MessageType.MCP_TOOL_CALL_OUTPUT,
}

_REASON_CODE_RE = re.compile(rf"[A-Z][A-Z0-9_]{{0,63}}", re.ASCII)
_DELIVERY_HOOK_FAILED = object()
_ACTIVE_DELIVERY_HOOK: ContextVar = ContextVar(
    f"qwenpaw_base_active_delivery_hook",
    default=None,
)
_MEDIA_PART_TYPES = {
    ContentType.IMAGE,
    ContentType.VIDEO,
    ContentType.AUDIO,
    ContentType.FILE,
}

if TYPE_CHECKING:
    from qwenpaw.schemas import (
        AgentRequest,
        AgentResponse,
    )

# process: accepts AgentRequest, streams Event
# (including message events with status completed)
ProcessHandler = Callable[[Any], AsyncIterator["Event"]]

# Outgoing part = runtime content types (no Dict[str, Any])
OutgoingContentPart = Union[
    TextContent,
    ImageContent,
    VideoContent,
    AudioContent,
    FileContent,
    RefusalContent,
]


class BaseChannel(ABC):
    """Base for all channels. Queue lives in ChannelManager; channel defines
    how to consume via consume_one().
    """

    channel: ChannelType

    # If True, manager creates a queue and consumer loop for this channel.
    uses_manager_queue: bool = True

    @classmethod
    def doctor_connectivity_notes(
        cls,
        agent_id: str,
        config: Any,
        *,
        timeout: float,
    ) -> list[str]:
        """Optional ``copaw doctor --deep`` reachability checks.

        Override in custom channels. Default: no extra checks
        (built-in channels use shared probes in ``doctor_connectivity``
        unless this returns notes).

        Args:
            agent_id: Profile id from ``agents.profiles``.
            config: Channel subsection (Pydantic model or dict for extras).
            timeout: Seconds for TCP/HTTP probes.

        Returns:
            Informational lines (empty if OK / skipped).
        """
        return []

    # If True, streaming delta events (reasoning + message) are dispatched
    # to ``on_streaming_start`` / ``on_streaming_delta`` / ``on_streaming_end``
    # hooks *in addition to* the existing completed-message path.
    # Subclasses that support real-time text streaming should set this to True
    # (either as class attr or via __init__ / from_config).
    streaming_enabled: bool = False

    def __init__(
        self,
        process: ProcessHandler,
        on_reply_sent: OnReplySent = None,
        display_config: ChannelDisplayConfig | None = None,
        dm_policy: str = "open",
        group_policy: str = "open",
        allow_from: Optional[list] = None,
        deny_message: str = "",
        require_mention: bool = False,
        no_text_debounce: bool = True,
        streaming_enabled: bool = False,
        access_control_dm: bool = False,
        access_control_group: bool = False,
    ):
        self._process = process
        self._on_reply_sent = on_reply_sent
        self._display_config = display_config or ChannelDisplayConfig()
        self._no_text_debounce = no_text_debounce
        self.streaming_enabled = streaming_enabled
        # Legacy fields — stored for backward compat but not used for
        # filtering (new ACL gate handles access control).
        self.dm_policy = dm_policy or "open"
        self.group_policy = group_policy or "open"
        self.allow_from = set(allow_from or [])
        self.deny_message = deny_message or ""
        self.require_mention = require_mention
        self.access_control_dm = access_control_dm
        self.access_control_group = access_control_group
        self._language = "zh"
        self._enqueue: EnqueueCallback = None
        from uuid import uuid4

        self._session_generation = uuid4().hex
        self.private_replies: OrderedDict[
            str,
            PrivateReplyTarget,
        ] = OrderedDict()
        self._workspace = None
        cfg = load_config()
        internal_tools = frozenset(
            name
            for name, tc in cfg.tools.builtin_tools.items()
            if not tc.display_to_user
        )
        self._render_style = RenderStyle(
            display_config=self._display_config,
            internal_tools=internal_tools,
        )
        self._renderer = MessageRenderer(self._render_style)
        self._http: Optional[Any] = None
        # Debounce: content from messages that had no text; merged when text
        # arrives. Key = session_id.
        self._pending_content_by_session: Dict[str, List[Any]] = {}
        self._upload_sizes: dict[str, list[int]] = {}
        # Time debounce: merge native payloads within _debounce_seconds.
        # Set > 0 in subclass (e.g. 0.3). Key = get_debounce_key(payload).
        self._debounce_seconds: float = 0.0
        self._debounce_pending: Dict[str, List[Any]] = {}
        self._debounce_timers: Dict[str, asyncio.Task[None]] = {}
        self._stream_flush_tasks: set[asyncio.Task[None]] = set()

    def apply_host_config(
        self,
        channel_cfg: Any,
        *,
        show_tool_details: Optional[bool] = None,
    ) -> None:
        """Apply verified host-only policy and display settings in place."""
        if hasattr(channel_cfg, "model_dump"):
            data = channel_cfg.model_dump()
        elif isinstance(channel_cfg, dict):
            data = channel_cfg
        else:
            data = vars(channel_cfg)
        if "access_control_dm" in data:
            self.access_control_dm = bool(data["access_control_dm"])
        if "access_control_group" in data:
            self.access_control_group = bool(data["access_control_group"])
        if "dm_policy" in data:
            self.dm_policy = data["dm_policy"] or "open"
        if "group_policy" in data:
            self.group_policy = data["group_policy"] or "open"
        if "allow_from" in data:
            self.allow_from = set(data["allow_from"] or [])
        if "deny_message" in data:
            self.deny_message = data["deny_message"] or ""
        effective_details = (
            self._display_config.show_tool_details
            if show_tool_details is None
            else bool(show_tool_details)
        )
        display_source = {
            "show_thinking": self._display_config.show_thinking,
            "show_tool_calls": data.get(
                "show_tool_calls",
                self._display_config.show_tool_calls,
            ),
            "show_tool_results": data.get(
                "show_tool_results",
                self._display_config.show_tool_results,
            ),
            "tool_call_max_length": data.get(
                "tool_call_max_length",
                self._display_config.tool_call_max_length,
            ),
            "tool_result_max_length": data.get(
                "tool_result_max_length",
                self._display_config.tool_result_max_length,
            ),
        }
        new_display = ChannelDisplayConfig.from_config(
            display_source,
            show_tool_details=effective_details,
        )
        new_style = dataclass_replace(
            self._render_style,
            display_config=new_display,
        )
        self._display_config = new_display
        self._render_style = new_style
        self._renderer = MessageRenderer(new_style)

    def _is_native_payload(self, payload: Any) -> bool:
        """True if payload is a native dict that can be time-debounced."""
        return isinstance(payload, dict) and "content_parts" in payload

    def get_debounce_key(self, payload: Any) -> str:
        """
        Key for time debounce (same key = same conversation).
        Delegates to ``resolve_session_id`` so every channel gets
        session-scoped isolation automatically.
        """
        if isinstance(payload, dict):
            sender_id = payload.get("sender_id") or ""
            meta = payload.get("meta") or {}
            return payload.get("session_id") or self.resolve_session_id(
                sender_id,
                meta,
            )
        return getattr(payload, "session_id", "") or ""

    def _acl_identity(self, payload: Any) -> str:
        """Return the identity that the channel access gate checks."""
        if isinstance(payload, dict):
            return str(
                payload.get("acl_sender_id") or payload.get("sender_id") or "",
            )
        return str(
            getattr(payload, "acl_sender_id", "")
            or getattr(payload, "user_id", "")
            or "",
        )

    def reply_scope(self, payload):
        """Return the native destination shared by messages that can merge."""
        if isinstance(payload, dict):
            metadata = payload.get("meta")
        else:
            metadata = getattr(payload, "channel_meta", None)
        return reply_scope(metadata or {})

    def _message_debounce_key(self, payload) -> str:
        if isinstance(payload, dict):
            sender = payload.get("sender_id")
            address = payload.get("session_id"), payload.get("user_id")
        else:
            meta = getattr(payload, "channel_meta", None) or {}
            sender = meta.get("_sdk_sender_id") or getattr(
                payload,
                "user_id",
                None,
            )
            address = getattr(payload, "session_id", None), getattr(
                payload,
                "user_id",
                None,
            )
        return str(
            (
                self.get_debounce_key(payload),
                address,
                sender,
                self._acl_identity(payload),
                self.reply_scope(payload),
            ),
        )

    def merge_native_items(self, items: List[Any]) -> Any:
        """
        Merge multiple native payloads into one. Override for
        channel-specific merge (e.g. meta keys). Default: concat
        content_parts, merge meta (reply_future, reply_loop, etc.).
        """
        if not items:
            return None
        first = items[0] if isinstance(items[0], dict) else {}
        merged_parts: List[Any] = []
        merged_meta: Dict[str, Any] = dict(first.get("meta") or {})
        for it in items:
            p = it if isinstance(it, dict) else {}
            merged_parts.extend(p.get("content_parts") or [])
            m = p.get("meta") or {}
            for k in (
                "reply_future",
                "reply_loop",
                "incoming_message",
                "conversation_id",
                "message_id",
            ):
                if k in m:
                    merged_meta[k] = m[k]
        return {
            "channel_id": first.get("channel_id") or self.channel,
            "sender_id": first.get("sender_id") or "",
            "acl_sender_id": first.get("acl_sender_id") or "",
            "content_parts": merged_parts,
            "meta": merged_meta,
        }

    async def _prepare_native_batch(self, items):
        """Select native events before queue or debounce merging."""
        return items

    def merge_requests(self, requests: List[Any]) -> Any:
        """
        Merge multiple AgentRequest payloads (same session) into one.
        Used when manager drains same-session queue: concatenate
        input[0].content from all, keep first request's meta/session.
        Returns one request; None if requests empty.
        """
        if not requests:
            return None
        first = requests[0]
        if len(requests) == 1:
            return first
        all_contents: List[Any] = []
        for req in requests:
            inp = getattr(req, "input", None) or []
            if inp and hasattr(inp[0], "content"):
                all_contents.extend(getattr(inp[0], "content") or [])
        if not all_contents:
            return first
        msg = first.input[0]
        if hasattr(msg, "model_copy"):
            new_msg = msg.model_copy(update={"content": all_contents})
        else:
            new_msg = msg
            setattr(new_msg, "content", all_contents)
        if hasattr(first, "model_copy"):
            return first.model_copy(
                update={"input": [new_msg]},
            )
        first.input[0] = new_msg
        return first

    def _on_debounce_buffer_append(
        self,
        key: str,
        payload: Any,
        existing_items: List[Any],
    ) -> None:
        """
        Hook when appending to time-debounce buffer (existing_items
        non-empty). Override e.g. to unblock previous reply_future.
        """
        del key
        del payload
        del existing_items

    def _content_has_text(self, contents: List[Any]) -> bool:
        """True if contents has at least one TEXT or REFUSAL with non-empty."""
        for part in contents:
            kind = (
                part.get("type")
                if isinstance(part, dict)
                else getattr(part, "type", None)
            )
            if isinstance(kind, str) and kind in (
                ContentType.TEXT,
                ContentType.REFUSAL,
            ):
                text = (
                    part.get(kind)
                    if isinstance(part, dict)
                    else getattr(part, kind, None)
                )
                if text and text.strip():
                    return True
        return False

    def _content_has_audio(self, contents: List[Any]) -> bool:
        """True if contents has at least one AUDIO block."""
        return any(
            (
                c.get("type")
                if isinstance(c, dict)
                else getattr(c, "type", None)
            )
            == ContentType.AUDIO
            for c in (contents or [])
        )

    def _apply_no_text_debounce(
        self,
        session_id: str,
        content_parts: List[Any],
    ) -> tuple[bool, List[Any]]:
        """
        Debounce: if content has no text, buffer and return (False, []).
        If has text, return (True, merged) with any buffered content prepended.
        Audio-only messages bypass debounce and are processed immediately
        (voice messages are standalone user input, not partial uploads).
        """
        if not self._no_text_debounce:
            pending = self._pending_content_by_session.pop(session_id, [])
            return (True, pending + list(content_parts))
        if not self._content_has_text(content_parts):
            if self._content_has_audio(content_parts):
                # Audio-only messages (e.g. voice messages) should be
                # processed immediately — they are complete user input.
                pending = self._pending_content_by_session.pop(
                    session_id,
                    [],
                )
                merged = pending + list(content_parts)
                return (True, merged)
            self._pending_content_by_session.setdefault(
                session_id,
                [],
            ).extend(content_parts)
            logger.debug(
                f"{self.channel} buffered {len(content_parts)} non-text parts",
            )
            return (False, [])
        pending = self._pending_content_by_session.pop(session_id, [])
        merged = pending + list(content_parts)
        return (True, merged)

    # ── Access-control i18n messages ───────────────────────────────────

    _ACL_I18N = {
        "blocked": {
            "zh": "您已被禁止访问此智能体。",
            "en": "You have been blocked from this agent.",
            "ja": "このエージェントへのアクセスがブロックされています。",
            "ru": "Вам заблокирован доступ к этому агенту.",
            "pt-BR": "Você foi bloqueado deste agente.",
            "id": "Anda telah diblokir dari agen ini.",
        },
        "pending": {
            "zh": "您目前没有访问此智能体的权限，需要审批。\n" "ID: {sender_id}",
            "en": "You do not have access to this agent. "
            "Approval required.\nID: {sender_id}",
            "ja": "このエージェントへのアクセス権がありません。" "承認が必要です。\nID: {sender_id}",
            "ru": "У вас нет доступа к этому агенту. "
            "Требуется одобрение.\nID: {sender_id}",
            "pt-BR": "Você não tem acesso a este agente. "
            "Aprovação necessária.\nID: {sender_id}",
            "id": "Anda tidak memiliki akses ke agen ini. "
            "Persetujuan diperlukan.\nID: {sender_id}",
        },
    }

    _ACL_LANG_FALLBACK = {"zh", "en", "ja", "ru", "pt-BR", "id"}

    def _acl_msg(self, key: str, **kwargs: str) -> str:
        """Return an access-control message in the agent's language."""
        lang = self._language
        if lang not in self._ACL_LANG_FALLBACK:
            lang = "zh" if lang.startswith("zh") else "en"
        template = self._ACL_I18N[key][lang]
        return template.format(**kwargs) if kwargs else template

    @property
    def access_control_enabled(self) -> bool:
        """True if access control is active for any chat type."""
        return self.access_control_dm or self.access_control_group

    async def deny_unauthorized_input(self, payload: Any) -> bool:
        """Return True after handling a denial, including any native reply cleanup."""
        sender_id = self._acl_identity(payload)
        if isinstance(payload, dict):
            raw_meta = payload.get("meta") or {}
        else:
            raw_meta = getattr(payload, "channel_meta", None) or {}

        if sender_id and not self.access_control_enabled:
            return False
        meta = dict(raw_meta)
        is_group = bool(meta.get("is_group", False))
        if not sender_id:
            # Unknown principals cannot be enrolled into pending/allowlists.
            # Historical allow_from alone does not restrict an open policy.
            policy = self.group_policy if is_group else self.dm_policy
            controlled = (
                self.access_control_group
                if is_group
                else self.access_control_dm
            )
            return policy != "open" or controlled

        if not self.access_control_enabled:
            return False

        # Skip if access control not enabled for this chat type
        if is_group and not self.access_control_group:
            return False
        if not is_group and not self.access_control_dm:
            return False

        workspace = self._workspace
        identity = self._identity() if hasattr(self, "_identity") else None

        def current():
            return self._workspace is workspace and (
                identity is None
                or (self._identity() == identity and self._ingress_open)
            )

        cached = getattr(self, "_acl_cached_store", None)
        store = cached[1] if cached and cached[0] is workspace else None
        if store is None:
            workspace_dir = (
                Path(workspace.workspace_dir)
                if workspace is not None
                else None
            )
            store = await run_sync_io(get_access_control_store, workspace_dir)
            if not current():
                return True
            self._acl_cached_store = (workspace, store)
        decision = await run_sync_io(
            store.check_or_add_pending,
            self.channel,
            sender_id,
            self._extract_query_from_payload(payload),
            username=meta.get("user_name") or "",
        )
        if not current():
            return True
        if decision == "allow":
            return False
        deny_msg = self._acl_msg(decision, sender_id=sender_id)

        # ── Send deny message back via the channel's own send() ─────────
        try:
            if isinstance(payload, dict):
                to_handle = sender_id
            else:
                to_handle = self.get_to_handle_from_request(payload)
            await self.send_content_parts(
                to_handle,
                [TextContent(type=ContentType.TEXT, text=deny_msg)],
                meta,
            )
        except Exception as exc:
            logger.debug(
                f"{self.channel} access denial notice could not be sent "
                f"({type(exc).__name__})",
            )

        logger.info(f"{self.channel} access control blocked a sender")
        return True

    def _check_group_mention(
        self,
        is_group: bool,
        meta: dict,
    ) -> bool:
        """Return True if message should be processed under mention policy."""
        if not is_group or not self.require_mention:
            return True
        return bool(
            meta.get("bot_mentioned") or meta.get("has_bot_command"),
        )

    def _get_acl_store(self):
        """Get the AccessControlStore for this channel's workspace."""
        workspace_dir = None
        if self._workspace is not None:
            workspace_dir = Path(self._workspace.workspace_dir)
        return get_access_control_store(workspace_dir)

    def set_enqueue(self, cb: EnqueueCallback) -> None:
        """Set enqueue callback (called by ChannelManager)."""
        self._enqueue = cb

    def set_workspace(
        self,
        workspace,
        command_registry=None,
    ) -> None:
        """Set workspace reference for SessionRegistry access.

        Args:
            workspace: Workspace instance with sessions and chat_manager
            command_registry: CommandRegistry for control command detection
        """
        self._workspace = workspace
        self._command_registry = command_registry

    def _extract_chat_name(self, payload: Any) -> str:
        """Extract chat name from payload for chat creation.

        Args:
            payload: Message payload (dict or AgentRequest)

        Returns:
            The complete first text block, suitable for the chat name.
        """
        try:
            if isinstance(payload, dict):
                parts = payload.get("content_parts", [])
                if parts:
                    first = parts[0]
                    if isinstance(first, dict):
                        text = first.get("text", "")
                    elif hasattr(first, "text"):
                        text = first.text
                    else:
                        text = str(first)
                    if text:
                        return text
                return "New Chat"
            if hasattr(payload, "input") and payload.input:
                msg = payload.input[0]
                if hasattr(msg, "content") and msg.content:
                    content = msg.content[0]
                    if hasattr(content, "text"):
                        return content.text
            return "New Chat"
        except Exception as e:
            logger.warning(
                f"Failed to extract channel chat name ({type(e).__name__})",
            )
            return "New Chat"

    def session_source(self):
        """Return the account scope and generation of this native reply adapter."""
        return self.channel, self._session_generation

    def _session_input(self, chat_id, request, source, payload=None):
        if isinstance(payload, dict):
            meta = {
                **(payload.get("meta") or {}),
                **(getattr(request, "channel_meta", None) or {}),
            }
            if payload.get("acl_sender_id"):
                request.acl_sender_id = payload["acl_sender_id"]
            if payload.get("sender_id"):
                meta.setdefault("_sdk_sender_id", payload["sender_id"])
            if payload.get("session_webhook"):
                meta["session_webhook"] = payload["session_webhook"]
            request.channel_meta = meta
        envelope = SessionInput.from_request(chat_id, request)
        account, generation = source
        envelope.source = envelope.source.model_copy(
            update={"account": account, "generation": generation},
        )
        return envelope

    async def _partition_session_items(self, items, buffered_ids):
        """Find native retries while their individual content is still available."""
        if (
            not items
            or self._workspace is None
            or self._command_registry is None
        ):
            return items, [], None
        if (
            len(items) == 1
            and not buffered_ids
            and (
                not self._no_text_debounce
                or self._extract_query_from_payload(items[0]).strip()
            )
        ):
            # Ordinary single messages get their receipt during admission.
            return items, [], None
        first = self._payload_to_request(items[0])
        chat_id = await self._workspace.chat_manager.get_chat_id_by_session(
            first.session_id,
            self.channel,
            first.user_id,
        )
        source = self.session_source()
        seen = set()
        buffered = set(buffered_ids)
        fresh, retries = [], []
        for item in items:
            request = self._payload_to_request(item)
            envelope = self._session_input(
                chat_id or "",
                request,
                source,
                item,
            )
            ids = envelope.source.event_ids
            keys = envelope.delivery_keys
            if ids and (
                buffered.issuperset(ids)
                or seen.issuperset(keys)
                or (
                    chat_id
                    and self._workspace.sessions.input_receipt(envelope)
                )
            ):
                retries.append(item)
            else:
                fresh.append(item)
                seen.update(keys)
        return fresh, retries, chat_id

    async def _deliver_session_input(
        self,
        request: "AgentRequest",
        payload: Any,
    ) -> InputReceipt:
        """Hand off admitted input while the run owns native reply delivery."""
        received_at = ingress_time() or time.monotonic_ns()
        account, generation = self.session_source()
        session_id = getattr(request, "session_id", "") or ""
        user_id = getattr(request, "user_id", "") or ""
        channel_id = getattr(request, "channel", self.channel)

        query = self._extract_query_from_payload(request)
        native = self.channel != "console"
        command = session_command(query) if native else None
        error = None
        stop_session = None
        intent = "follow_up" if native else "auto"
        control = queue_control(command)
        media = command and any(
            part.type != "text"
            for message in request.input
            for part in message.content
        )
        if control and control[0] == "list" and media:
            control = None
        if control:
            intent = "stop" if control[0] == "stop_all" else "follow_up"
            if control[0] == "invalid" or media:
                error = "invalid_queue_command"
        elif command:
            intent = SESSION_COMMAND_INTENTS[command[0]]
            request, stop_session, error = session_command_request(
                request,
                command,
            )
        elif query.lstrip().startswith("/"):
            intent = "follow_up"
        chat_manager = self._workspace.chat_manager
        chat = await chat_manager.get_or_create_chat(
            session_id,
            user_id,
            channel_id,
            name=self._extract_chat_name(payload),
        )
        chat_id = chat.id
        if stop_session and stop_session != session_id:
            target_chat_id = (
                await chat_manager.get_chat_id_by_session(
                    stop_session,
                    channel_id,
                    user_id,
                )
                if user_id
                else None
            )
            if target_chat_id is None:
                error = "no_active_run"
            else:
                chat_id = target_chat_id
        target = (
            self._workspace.sessions.active_run(chat_id)
            if not error
            and (control or intent in ("steer", "stop", "interrupt"))
            else None
        )

        logger.info(
            f"{self.channel} consuming tracked chat: chat_id={chat_id}",
        )

        # Refresh updated_at so the session list surfaces this chat as the
        # latest activity (issue #6131). get_or_create_chat returns an
        # existing chat unchanged, so without this the timestamp stays stale.
        try:
            if not control and intent != "stop":
                await chat_manager.touch_chat(chat_id)
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(
                f"Failed to touch chat updated_at: chat_id={chat_id} "
                f"({type(exc).__name__})",
            )

        envelope = self._session_input(
            chat_id,
            request,
            (account, generation),
            payload,
        )
        target_id = target.target_at(received_at) if target else None
        if intent == "interrupt":
            # An input received while idle cannot interrupt a later execution.
            envelope.submitted_during_run_id = target_id
            if target_id is None:
                intent = "follow_up"
        elif target_id:
            envelope.expected_run_id = target_id
        envelope.intent = intent
        from ..sessions.delivery import control_channel_queue, deliver

        if (
            not error
            and not control
            and intent in ("steer", "stop")
            and not target_id
        ):
            error = "no_active_run"
        items = ()
        if error:
            receipt = self._workspace.sessions.reject_targeted_input(
                envelope,
                error,
            )
        elif control:
            receipt, items = await control_channel_queue(
                self._workspace,
                self,
                envelope,
                request,
                control,
            )
        else:
            receipt = await deliver(
                self._workspace,
                envelope,
                native_request=request,
            )
        if receipt.reason == "access_denied" or self.session_source() != (
            account,
            generation,
        ):
            # The ACL gate owns its denial. A replaced adapter cannot reply.
            return receipt
        duplicate = receipt.input_id != envelope.input_id
        if (
            native
            and not duplicate
            and not control
            and intent != "stop"
            and receipt.disposition != "rejected"
        ):
            self._observe_private_reply(envelope)
        if (
            not duplicate
            and receipt.opened_queue
            and receipt.status == "pending"
        ):
            number = receipt.queue_number
            await self._send_queue_feedback(
                request,
                f"Queued #{number}. Waiting: 1. /queue to view · /sendnow #{number} · /cancel #{number}",
            )
        if not duplicate and receipt.disposition not in (
            "rejected",
            "stopped",
            "recorded",
        ):
            return receipt
        outcome = "cancelled"
        try:
            if duplicate:
                return receipt
            if receipt.status == "failed":
                await self.report_session_input_failure(
                    request,
                    receipt.reason,
                    command,
                )
            elif control:
                feedback = queue_feedback(
                    control[0],
                    receipt,
                    items,
                    envelope.route.is_private,
                )
                del items
                await self._send_queue_feedback(request, feedback)
                outcome = "completed"
            else:
                text = "Task Stopped"
                if self._workspace.sessions.active_run(chat_id):
                    text += ". Queued work continues."
                await self.send_content_parts(
                    self.get_to_handle_from_request(request),
                    [TextContent(text=text)],
                    getattr(request, "channel_meta", None),
                )
                outcome = "completed"
        finally:
            if self.session_source() == (account, generation) and callable(
                getattr(self, "discard_session_input", None),
            ):
                await self.discard_session_input(
                    request,
                    outcome,
                    self._workspace.sessions.active_payloads(chat_id),
                )
        return receipt

    def _observe_private_reply(self, envelope):
        key = envelope.session_id
        target = PrivateReplyTarget.from_input(envelope)
        if target is None:
            self.private_replies.pop(key, None)
            return
        if self.private_replies.get(key) != target:
            self.private_replies[key] = target
        self.private_replies.move_to_end(key)
        # Match the native event deduplication window, per live adapter.
        if len(self.private_replies) > 4096:
            self.private_replies.popitem(last=False)

    @property
    def accepts_private_replies(self) -> bool:
        """Only a live driver with a verifiable private destination opts in."""
        return False

    async def private_reply_target(
        self,
        chat_id: str,
    ) -> PrivateReplyTarget | None:
        """Resolve and revalidate a binding against this adapter's own ACL."""
        target = self.private_replies.get(chat_id)
        if target is None or not self.accepts_private_replies:
            return None
        if self.access_control_dm:

            def allowed():
                return self._get_acl_store().is_whitelisted(
                    self.channel,
                    target.actor,
                )

            if not await run_sync_io(allowed):
                return None
        if (
            await self._workspace.channel_manager.get_channel(self.channel)
            is self
            and self.accepts_private_replies
            and self.private_replies.get(chat_id) is target
            and self.session_source() == target.source
        ):
            return target
        return None

    async def send_private_reply(self, reply: PrivateReply, message, text):
        """Use the native sender's budget and validity guard for this answer."""
        owner = ReplyText.for_event(message)
        if owner is None or owner.superseded:
            return "skipped"
        token = native_reply_text.set(owner)
        try:
            with send_budget(self._STREAM_FLUSH_TIMEOUT_S):
                if reply.question:
                    text = await await_send(
                        run_sync_io(reply.render, text, self._language),
                    )
                chat = await await_send(
                    self._workspace.chat_manager.get_chat(reply.chat_id),
                )
                target = reply.target
                if target is None or not target.matches(chat):
                    return "failed"
                if (
                    await await_send(self.private_reply_target(reply.chat_id))
                    is not target
                    or owner.superseded
                ):
                    return "failed"
                return await await_send(target.send_text(self, text))
        except Exception as exc:
            logger.warning(
                "Private answer delivery failed (%s)",
                type(exc).__name__,
            )
            return (
                "failed"
                if getattr(exc, "side_effect_possible", None) is False
                else "unknown"
            )
        finally:
            native_reply_text.reset(token)

    async def _send_queue_feedback(self, request, text):
        """Admission is final even if its short acknowledgement cannot be sent."""
        try:
            # A failed acknowledgement must not poison the eventual answer.
            meta = dict(getattr(request, "channel_meta", None) or {})
            with send_budget(self._STREAM_FLUSH_TIMEOUT_S):
                await await_send(
                    self.send_content_parts(
                        self.get_to_handle_from_request(request),
                        [TextContent(text=text)],
                        meta,
                    ),
                )
        except Exception:
            logger.warning("Channel queue feedback failed", exc_info=True)

    async def report_session_input_failure(
        self,
        request,
        reason,
        command=None,
    ):
        """Reply on the failed input's own route. Its owner releases the route."""
        await self._on_consume_error(
            request,
            self.get_to_handle_from_request(request),
            session_command_error(command, reason),
        )

    _STREAMABLE_TYPES = {"reasoning", "message"}
    _STREAM_DELTA_MIN_INTERVAL_S: float = 0.0
    _STREAM_FLUSH_TIMEOUT_S: float = 5.0

    def _resolve_stream_type(self, event: Any) -> str:
        """Map event.type to a stream_type string.

        Returns ``"reasoning"`` or ``"message"`` for streamable text,
        or the raw type string (e.g. ``"plugin_call"``) otherwise.
        """
        msg_type = getattr(event, "type", None)
        if msg_type is None:
            return "message"
        type_str = (
            msg_type.value if hasattr(msg_type, "value") else str(msg_type)
        )
        return type_str

    async def _dispatch_streaming_event(
        self,
        request: "AgentRequest",
        to_handle: str,
        event: Any,
        send_meta: Dict[str, Any],
        msg_id_to_stream_type: Dict[str, str],
        streaming_buffers: Dict[str, str],
    ) -> bool:
        """Dispatch streaming hooks for reasoning / message events.

        Returns *True* if the event was consumed by the streaming
        path (so the caller should skip ``on_event_message_completed``).
        Non-streamable types (e.g. ``plugin_call``) return *False*,
        falling through to the normal non-streaming path.
        """
        obj = getattr(event, "object", None)
        status = getattr(event, "status", None)

        if obj == "message" and status == RunStatus.InProgress:
            return await self._on_stream_msg_start(
                request,
                to_handle,
                event,
                send_meta,
                msg_id_to_stream_type,
                streaming_buffers,
            )
        if obj == "content":
            return await self._on_stream_content_delta(
                request,
                to_handle,
                event,
                send_meta,
                msg_id_to_stream_type,
                streaming_buffers,
            )
        if obj == "message" and status == RunStatus.Completed:
            return await self._on_stream_msg_end(
                request,
                to_handle,
                event,
                send_meta,
                msg_id_to_stream_type,
                streaming_buffers,
            )
        return False

    @staticmethod
    def _safe_reason_code(value: Any) -> Optional[str]:
        """Return value only when it matches a safe ASCII reason code."""
        if isinstance(value, str) and _REASON_CODE_RE.fullmatch(value):
            return value
        return None

    @classmethod
    def _delivery_error_detail(cls, exc: Exception) -> str:
        """Build a privacy-safe diagnostic label for a delivery failure."""
        code = cls._safe_reason_code(getattr(exc, f"reason_code", None))
        if code:
            return f"{type(exc).__name__}({code})"
        if isinstance(exc, RuntimeError) and exc.args == (
            f"CHANNEL_NOT_CONNECTED",
        ):
            return f"RuntimeError(CHANNEL_NOT_CONNECTED)"
        data = getattr(exc, f"data", None)
        if isinstance(data, dict):
            rpc_code = cls._safe_reason_code(data.get(f"reason_code"))
            if rpc_code:
                return f"{type(exc).__name__}({rpc_code})"
        return f"{type(exc).__name__}"

    @staticmethod
    def _has_content_parts(parts: Any) -> bool:
        """Return True when parts carry non-empty user-visible content."""
        for part in parts or ():
            is_dict = isinstance(part, dict)
            ptype = (
                part.get(f"type") if is_dict else getattr(part, f"type", None)
            )
            if ptype in _MEDIA_PART_TYPES:
                return True
            field = (
                f"text"
                if ptype == ContentType.TEXT
                else (f"refusal" if ptype == ContentType.REFUSAL else None)
            )
            if field:
                val = part.get(field) if is_dict else getattr(part, field, f"")
                if str(val or f"").strip():
                    return True
        return False

    def _delivery_meta_targets(
        self,
        request: Any,
        send_meta: Optional[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Return deduplicated metadata dicts belonging to the current turn."""
        req_meta = (
            getattr(request, f"channel_meta", None)
            if request is not None
            else None
        )
        targets: List[Dict[str, Any]] = []
        for item in (send_meta, req_meta):
            if isinstance(item, dict) and all(item is not t for t in targets):
                targets.append(item)
        return targets

    def _mark_reply_delivered(
        self,
        request: Any,
        send_meta: Optional[Dict[str, Any]],
    ) -> None:
        """Record that contentful reply output was handed to the driver."""
        for target in self._delivery_meta_targets(request, send_meta):
            target[f"_reply_delivered"] = True

    def _active_delivery_hook(self) -> Optional[tuple[Any, Dict[str, Any]]]:
        """Return (request, send_meta) if inside an automatic reply hook."""
        active = _ACTIVE_DELIVERY_HOOK.get()
        if active is not None and active[0] is self:
            return active[1], active[2]
        return None

    @staticmethod
    @contextmanager
    def _suspend_delivery_hook():
        """Temporarily clear active reply hook context for driver calls."""
        token = _ACTIVE_DELIVERY_HOOK.set(None)
        try:
            yield
        finally:
            _ACTIVE_DELIVERY_HOOK.reset(token)

    def _mark_hook_delivery(
        self,
        request: Any,
        send_meta: Optional[Dict[str, Any]],
        has_content: bool,
    ) -> None:
        """Mark contentful delivery for simple BaseChannel subclasses."""
        active = self._active_delivery_hook() if has_content else None
        if active is None:
            return
        target_req = request if request is not None else active[0]
        target_meta = send_meta if isinstance(send_meta, dict) else active[1]
        self._mark_reply_delivered(target_req, target_meta)
        if target_req is not active[0] or target_meta is not active[1]:
            self._mark_reply_delivered(active[0], active[1])

    @contextmanager
    def _delivery_hook_context(
        self,
        request: Any,
        send_meta: Dict[str, Any],
    ):
        """Context active only while awaiting one automatic reply hook."""
        token = _ACTIVE_DELIVERY_HOOK.set((self, request, send_meta))
        try:
            yield
        finally:
            _ACTIVE_DELIVERY_HOOK.reset(token)

    async def _finalize_reply_delivery(
        self,
        request: Any,
        send_meta: Dict[str, Any],
    ) -> None:
        """Flush any deferred reply buffers before on_reply_sent checks."""

    def _should_notify_reply_sent(
        self,
        request: Any,
        send_meta: Dict[str, Any],
    ) -> bool:
        """Return True if last_dispatch may be updated for this turn."""
        targets = self._delivery_meta_targets(request, send_meta)
        failed = any(
            t.get(f"_reply_failed") or t.get(f"_reply_unknown")
            for t in targets
        )
        return not failed or any(t.get(f"_reply_delivered") for t in targets)

    def _record_delivery_failure(
        self,
        request: Any,
        send_meta: Dict[str, Any],
        stage: str,
        exc: Exception,
    ) -> None:
        """Hook for subclasses to record turn-scoped delivery failures."""

    def _handle_delivery_error(
        self,
        request: Any,
        send_meta: Dict[str, Any],
        stage: str,
        exc: Exception,
    ) -> None:
        """Log and record a channel delivery error without failing runtime."""
        for target in self._delivery_meta_targets(request, send_meta):
            target[f"_reply_failed"] = True
        detail = self._delivery_error_detail(exc)
        logger.warning(f"{self.channel} delivery failed at {stage}: {detail}")
        run = current_run.get()
        if run is not None:
            run.record_delivery_error(exc)
        self._record_delivery_failure(request, send_meta, stage, exc)

    async def _run_delivery_hook(
        self,
        request: Any,
        send_meta: Dict[str, Any],
        stage: str,
        awaitable: Awaitable[Any],
        *,
        default: Any = None,
    ) -> Any:
        """Await one channel delivery hook while isolating delivery errors."""
        try:
            with self._delivery_hook_context(request, send_meta):
                return await awaitable
        except Exception as exc:
            self._handle_delivery_error(request, send_meta, stage, exc)
            return default

    async def _on_stream_msg_start(
        self,
        request: "AgentRequest",
        to_handle: str,
        event: Any,
        send_meta: Dict[str, Any],
        msg_id_to_stream_type: Dict[str, str],
        streaming_buffers: Dict[str, str],
    ) -> bool:
        stream_type = self._resolve_stream_type(event)
        if stream_type not in self._STREAMABLE_TYPES:
            return False
        if self._superseded_text(event):
            return True
        msg_id = getattr(event, "id", None)
        if msg_id:
            msg_id_to_stream_type[msg_id] = stream_type
        if (
            stream_type == "reasoning"
            and not self._display_config.show_thinking
        ):
            return True
        streaming_buffers[stream_type] = f""
        await self._run_delivery_hook(
            request,
            send_meta,
            f"streaming_start",
            self.on_streaming_start(
                request,
                to_handle,
                event,
                send_meta,
                stream_type,
                accumulated_text=f"",
            ),
        )
        return True

    async def _on_stream_content_delta(
        self,
        request: "AgentRequest",
        to_handle: str,
        event: Any,
        send_meta: Dict[str, Any],
        msg_id_to_stream_type: Dict[str, str],
        streaming_buffers: Dict[str, str],
    ) -> bool:
        if not getattr(event, "delta", False):
            return False
        if self._superseded_text(event):
            return True
        content_msg_id = getattr(event, "msg_id", None) or ""
        stream_type = msg_id_to_stream_type.get(
            content_msg_id,
            "",
        )
        if (
            not stream_type
            or stream_type not in self._STREAMABLE_TYPES
            or stream_type not in streaming_buffers
        ):
            return False
        if (
            stream_type == "reasoning"
            and not self._display_config.show_thinking
        ):
            return True

        # Detect content index change -> split into a new streaming box
        content_index = getattr(event, "index", 0) or 0
        index_key = f"_stream_last_index_{stream_type}"
        last_index = send_meta.get(index_key, 0)
        if content_index != last_index and streaming_buffers.get(
            stream_type,
            "",
        ):
            # Finalize current streaming box before starting a new one
            await self._run_delivery_hook(
                request,
                send_meta,
                f"streaming_flush",
                self._await_stream_flush(send_meta, stream_type),
            )
            if self._superseded_text(event):
                return True
            accumulated = streaming_buffers.pop(stream_type, f"")
            end_result = await self._run_delivery_hook(
                request,
                send_meta,
                f"streaming_end",
                self.on_streaming_end(
                    request,
                    to_handle,
                    event,
                    send_meta,
                    stream_type,
                    accumulated_text=accumulated,
                ),
                default=_DELIVERY_HOOK_FAILED,
            )
            if end_result is not _DELIVERY_HOOK_FAILED and accumulated.strip():
                self._mark_hook_delivery(request, send_meta, True)
            if self._superseded_text(event):
                return True
            # Start a new streaming box
            streaming_buffers[stream_type] = f""
            await self._run_delivery_hook(
                request,
                send_meta,
                f"streaming_start",
                self.on_streaming_start(
                    request,
                    to_handle,
                    event,
                    send_meta,
                    stream_type,
                    accumulated_text=f"",
                ),
            )
        send_meta[index_key] = content_index

        delta_text = getattr(event, "text", "") or ""
        streaming_buffers[stream_type] = (
            streaming_buffers.get(stream_type, "") + delta_text
        )

        # --- Non-blocking flush with in-flight guard ---
        flush_meta = self._get_stream_flush_meta(send_meta, stream_type)
        now = time.monotonic()

        # Guard 1: previous flush still in-flight
        task = flush_meta.get("task")
        if task and not task.done():
            return True
        if task:
            flush_meta[f"task"] = None
            try:
                task.result()
            except Exception as exc:
                self._handle_delivery_error(
                    request,
                    send_meta,
                    f"streaming_delta",
                    exc,
                )

        if send_meta.get(f"_reply_unknown"):
            return True

        # Guard 2: minimum interval not elapsed
        if self._STREAM_DELTA_MIN_INTERVAL_S > 0:
            if (
                now - flush_meta.get("last_ts", 0.0)
                < self._STREAM_DELTA_MIN_INTERVAL_S
            ):
                return True

        # Fire-and-forget flush
        flush_meta["last_ts"] = now
        from qwenpaw.agents.context.scroll.serialize import strip_headline

        display_text = strip_headline(streaming_buffers[stream_type]) or ""
        timeout = self._stream_flush_timeout()
        deadline = (
            None
            if timeout is None
            else asyncio.get_running_loop().time() + timeout
        )
        flush_meta["deadline"] = deadline
        task = flush_meta["task"] = asyncio.create_task(
            self._safe_streaming_delta(
                request,
                to_handle,
                event,
                send_meta,
                stream_type,
                display_text,
                deadline,
            ),
        )
        self._stream_flush_tasks.add(task)
        task.add_done_callback(self._stream_flush_done)
        return True

    async def _on_stream_msg_end(
        self,
        request: "AgentRequest",
        to_handle: str,
        event: Any,
        send_meta: Dict[str, Any],
        msg_id_to_stream_type: Dict[str, str],
        streaming_buffers: Dict[str, str],
    ) -> bool:
        stream_type = self._resolve_stream_type(event)
        msg_id = getattr(event, "id", None)
        opened = msg_id_to_stream_type.pop(msg_id, None) if msg_id else None
        if stream_type not in self._STREAMABLE_TYPES:
            return False
        if (
            stream_type == "reasoning"
            and not self._display_config.show_thinking
        ):
            streaming_buffers.pop(stream_type, None)
            return True
        if stream_type not in streaming_buffers or (msg_id and not opened):
            # Commands and other completed-only messages have no preview.
            return False

        await self._run_delivery_hook(
            request,
            send_meta,
            "streaming_flush",
            self._await_stream_flush(send_meta, stream_type),
        )
        buffered = streaming_buffers.pop(stream_type)
        from qwenpaw.agents.context.scroll.serialize import strip_headline

        closing = event
        if self._superseded_text(event):
            accumulated = ""
            closing = self._stream_end_event(event)
        else:
            text = self._extract_text_from_event(event) or buffered
            accumulated = strip_headline(text) or ""
        delivered_message = await self._run_delivery_hook(
            request,
            send_meta,
            "streaming_end",
            self.on_streaming_end(
                request,
                to_handle,
                closing,
                send_meta,
                stream_type,
                accumulated_text=accumulated,
            ),
            default=_DELIVERY_HOOK_FAILED,
        )
        if (
            delivered_message is not _DELIVERY_HOOK_FAILED
            and accumulated.strip()
        ):
            self._mark_hook_delivery(request, send_meta, True)
        if delivered_message is not True or closing is not event:
            retained = self._message_without_text(event)
            if retained is not None:
                await self.on_event_message_completed(
                    request,
                    to_handle,
                    retained,
                    send_meta,
                )
        return True

    @staticmethod
    def _extract_text_from_event(event: Any) -> str:
        """Extract concatenated text from event.content list."""
        content = getattr(event, "content", None)
        if not content or not isinstance(content, list):
            return ""
        parts = []
        for item in content:
            text = getattr(item, "text", None)
            if text:
                parts.append(text)
        return "".join(parts)

    def _with_bot_prefix(self, send_meta: Dict[str, Any]) -> Dict[str, Any]:
        bot_prefix = getattr(self, "bot_prefix", None) or getattr(
            self,
            "_bot_prefix",
            "",
        )
        if bot_prefix and "bot_prefix" not in send_meta:
            return {**send_meta, "bot_prefix": bot_prefix}
        return send_meta

    @staticmethod
    def _superseded_text(event):
        binding = ReplyText.for_event(event)
        return binding is not None and binding.superseded

    @staticmethod
    def _stream_end_event(event):
        """Close the existing platform preview without a replacement body."""
        if getattr(event, "object", None) == "message":
            return event.model_copy(update={"content": []})
        if isinstance(event, TextContent):
            return event.model_copy(update={"text": ""})
        return event

    @staticmethod
    def _message_without_text(event):
        """Keep the original message identity for its non-text parts."""
        parts = [
            part
            for part in event.content
            if getattr(part, "type", None)
            not in {ContentType.TEXT, ContentType.REFUSAL}
        ]
        return event.model_copy(update={"content": parts}) if parts else None

    @asynccontextmanager
    async def _reply_stream_buffers(self, request, to_handle, send_meta):
        buffers = {}
        try:
            yield buffers
        finally:
            # A stop can preempt the model's final message.
            run = current_run.get()
            if run is not None and run.stopping and buffers:
                await self._stop_stream_flushes(send_meta, cancel=False)
                terminal = Event(object="response", status=RunStatus.Cancelled)
                for kind in buffers:
                    await self._run_delivery_hook(
                        request,
                        send_meta,
                        "streaming_end",
                        self.on_streaming_end(
                            request,
                            to_handle,
                            terminal,
                            send_meta,
                            kind,
                            accumulated_text="",
                        ),
                    )

    async def _deliver_response_events(
        self,
        request,
        to_handle,
        send_meta,
        events,
    ):
        """Deliver ordered snapshots using this reply's transport state."""

        async def deliver(stage, operation, default=None):
            return await self._run_delivery_hook(
                request,
                send_meta,
                stage,
                operation,
                default=default,
            )

        msg_id_to_stream_type: Dict[str, str] = {}
        notice_dispatch: Dict[str, Any] = {}
        async with (
            self._reply_stream_buffers(
                request,
                to_handle,
                send_meta,
            ) as streaming_buffers,
            events as stream,
        ):
            async for event in stream:
                obj = getattr(event, "object", None)
                status = getattr(event, "status", None)
                # Authored inputs belong in replay, separate from IM replies.
                if obj == "message" and getattr(event, "role", None) == "user":
                    continue

                kind = self._resolve_stream_type(event)
                candidate = (
                    obj == "message"
                    and kind in self._STREAMABLE_TYPES
                    and getattr(event, "role", None) in {"assistant", None}
                    and not getattr(request, "_channel_control_state", None)
                ) or (
                    obj == "content"
                    and kind in {ContentType.TEXT, ContentType.REFUSAL}
                )
                binding = ReplyText.for_event(event) if candidate else None
                token = native_reply_text.set(binding)
                try:
                    handled = self.streaming_enabled and await deliver(
                        "streaming_event",
                        self._dispatch_streaming_event(
                            request,
                            to_handle,
                            event,
                            send_meta,
                            msg_id_to_stream_type,
                            streaming_buffers,
                        ),
                        default=(
                            obj == "message" and kind in self._STREAMABLE_TYPES
                        ),
                    )
                    if obj == "content":
                        await deliver(
                            "event_content",
                            self.on_event_content(
                                request,
                                to_handle,
                                event,
                                send_meta,
                            ),
                        )
                    if obj == "message" and status == RunStatus.Completed:
                        message = event
                        if handled:
                            message = None
                        elif binding and binding.superseded:
                            message = self._message_without_text(event)
                        if message is not None:
                            await deliver(
                                "message_completed",
                                self.on_event_message_completed(
                                    request,
                                    to_handle,
                                    message,
                                    send_meta,
                                ),
                            )
                finally:
                    native_reply_text.reset(token)
                if obj == "message" and status == RunStatus.Completed:
                    await deliver(
                        "model_fallback_notice",
                        self._send_model_fallback_notice(
                            to_handle,
                            event,
                            send_meta,
                            dispatched=notice_dispatch,
                        ),
                    )
                elif obj == "response":
                    await deliver(
                        "event_response",
                        self.on_event_response(request, event),
                    )

    @asynccontextmanager
    async def _native_reply_sender(self, request, to_handle, send_meta):
        """Drain one bounded reply in order before releasing its route."""
        outbound, incoming = create_memory_object_stream(
            DEFAULT_SUBSCRIBER_QUEUE_MAX,
        )
        pending = None

        async def snapshots():
            last = None
            async with incoming:
                async for last in incoming:
                    yield last
            run = current_run.get()
            # Cancellation can race with the handoff of a blocked send.
            # Both sides see the same snapshot, so drain it exactly once.
            if (
                pending is not None
                and pending is not last
                and run is not None
                and run.stopping
            ):
                yield pending

        sender = asyncio.create_task(
            self._deliver_response_events(
                request,
                to_handle,
                send_meta,
                aclosing(snapshots()),
            ),
        )

        async def enqueue(event):
            nonlocal pending
            if not sender.done():
                # The producer mutates open messages between deltas.
                pending = deepcopy(event)
                try:
                    await outbound.send(pending)
                except BrokenResourceError:
                    # The transport error is reported after model execution.
                    pass
                pending = None

        try:
            yield enqueue
        except Exception:
            # Facts already emitted by a failed producer still belong to
            # this route. A transport error must not mask its exception.
            outbound.close()
            await self._run_delivery_hook(
                request,
                send_meta,
                "native_reply_sender",
                asyncio.shield(sender),
            )
            raise
        else:
            outbound.close()
            await _await_reply_delivery(asyncio.shield(sender))
        finally:
            outbound.close()
            try:
                run = current_run.get()
                if run is not None and run.stopping:
                    # The native route belongs to this run until an in-flight
                    # send, retained facts and open card finals have settled.
                    await _await_reply_delivery(
                        run_async_to_completion(sender),
                    )
                else:
                    if not sender.done():
                        sender.cancel()
                    await asyncio.gather(sender, return_exceptions=True)
            finally:
                incoming.close()

    async def stream_one(
        self,
        payload: Any,
    ) -> AsyncGenerator[str, None]:
        """Stream events via SessionRegistry, yielding SSE strings.

        When ``streaming_enabled``, streaming hooks are invoked for
        reasoning / message events alongside the normal path.
        """
        request = self._payload_to_request(payload)
        request.channel_instance = self

        if isinstance(payload, dict):
            send_meta = dict(payload.get("meta") or {})
            if payload.get("session_webhook"):
                send_meta["session_webhook"] = payload["session_webhook"]
        else:
            send_meta = getattr(request, "channel_meta", None) or {}

        send_meta = self._with_bot_prefix(send_meta)

        to_handle = self.get_to_handle_from_request(request)
        session_id = getattr(request, "session_id", "") or ""
        self._clear_session_turn_usage(session_id)

        request.channel_meta = send_meta

        async def _guard(
            stage: str,
            coro: Awaitable[Any],
            default: Any = None,
        ) -> Any:
            return await self._run_delivery_hook(
                request,
                send_meta,
                stage,
                coro,
                default=default,
            )

        await _guard(
            f"before_consume_process",
            self._before_consume_process(request),
        )
        send_meta = request.channel_meta

        last_response = None
        flush_cleanup_attempted = False
        flush_cleanup_complete = False
        headline_stream_states: dict[str, Any] = {}
        try:
            async with (
                self._native_reply_sender(
                    request,
                    to_handle,
                    send_meta,
                ) as enqueue,
                AsyncExitStack() as process_cleanup,
            ):
                process_iterator = self._process(request)
                close_process = getattr(process_iterator, "aclose", None)
                if close_process is not None:
                    process_cleanup.push_async_callback(close_process)
                async for event in process_iterator:
                    obj = getattr(event, "object", None)
                    status = getattr(event, "status", None)
                    if obj == "message" and status == RunStatus.Completed:
                        msg_id = str(
                            getattr(event, "msg_id", "")
                            or getattr(event, "id", "")
                            or "",
                        )
                        for pending_data in self._flush_headline_stream_states(
                            headline_stream_states,
                            msg_id=msg_id,
                        ):
                            yield f"data: {pending_data}\n\n"
                    elif obj == "response" and status == RunStatus.Completed:
                        for pending_data in self._flush_headline_stream_states(
                            headline_stream_states,
                        ):
                            yield f"data: {pending_data}\n\n"

                    data = self._serialize_event_for_sse(
                        event,
                        headline_stream_states,
                    )

                    yield f"data: {data}\n\n"

                    if obj == "response":
                        last_response = event
                    await enqueue(event)

            for pending_data in self._flush_headline_stream_states(
                headline_stream_states,
            ):
                yield f"data: {pending_data}\n\n"

            err_msg = self._get_response_error_message(last_response)
            if err_msg:
                self._clear_session_turn_usage(session_id)
                flush_cleanup_attempted = True
                await _guard(
                    f"stop_stream_flushes",
                    self._stop_stream_flushes(send_meta),
                )
                flush_cleanup_complete = True
                await _guard(
                    f"consume_error",
                    self._on_consume_error(
                        request,
                        to_handle,
                        f"Error: {err_msg}",
                    ),
                )
            else:
                await _guard(
                    f"process_completed",
                    self._on_process_completed(request, to_handle, send_meta),
                )
                for sse in await self._commit_turn_usage(
                    request,
                    session_id,
                    emit_sse=True,
                ):
                    yield sse

            await _guard(
                f"finalize_reply_delivery",
                self._finalize_reply_delivery(request, send_meta),
            )
            if self._on_reply_sent and self._should_notify_reply_sent(
                request,
                send_meta,
            ):
                args = self.get_on_reply_sent_args(request, to_handle)
                await self._on_reply_sent(self.channel, *args)

        except asyncio.CancelledError:
            logger.debug(f"{self.channel} tracked channel stream cancelled")
            self._clear_session_turn_usage(session_id)
            raise

        except ReplyDeliveryError:
            self._clear_session_turn_usage(session_id)
            raise

        except Exception as e:
            logger.error(
                f"{self.channel} stream_one failed: " f"{type(e).__name__}",
            )
            self._clear_session_turn_usage(session_id)
            if not flush_cleanup_attempted:
                flush_cleanup_attempted = True
                try:
                    await self._stop_stream_flushes(send_meta)
                except TimeoutError as cleanup_error:
                    raise e from cleanup_error
                flush_cleanup_complete = True
            if not flush_cleanup_complete:
                raise
            await _guard(
                f"consume_error",
                self._on_consume_error(request, to_handle, f"Internal error"),
            )
            raise
        finally:
            try:
                if not flush_cleanup_attempted:
                    await self._stop_stream_flushes(send_meta)
            except TimeoutError:
                # Stop/replacement must retry these still-owned tasks.
                logger.warning("streaming flush cleanup pending")
            finally:
                await self._finish_response_cycle(session_id)

    @staticmethod
    def _sanitize_surrogate_text(text: str) -> str:
        try:
            text.encode("utf-8")
            return text
        except UnicodeEncodeError:
            return text.encode("utf-8", errors="replace").decode(
                "utf-8",
                errors="replace",
            )

    @classmethod
    def _sanitize_for_json(cls, value: Any) -> Any:
        if isinstance(value, str):
            return cls._sanitize_surrogate_text(value)
        if isinstance(value, list):
            return [cls._sanitize_for_json(v) for v in value]
        if isinstance(value, dict):
            out: Dict[Any, Any] = {}
            for k, v in value.items():
                nk = (
                    cls._sanitize_surrogate_text(k)
                    if isinstance(k, str)
                    else k
                )
                out[nk] = cls._sanitize_for_json(v)
            return out
        return value

    @staticmethod
    def _strip_event_headlines(
        event: Any,
        fallback: str,
        headline_stream_states: dict[str, Any] | None = None,
    ) -> str:
        """Drop scroll headlines (``<!-- ⟦ … ⟧ -->``) from an SSE payload.

        Channels strip headlines via ``MessageRenderer``, but this raw-event
        SSE path (console + web UI) bypasses it, so the comment leaks into the
        rendered chat. We strip a dumped *copy* here — the live event, the
        persisted ``conversation_history`` row, and the durable index all keep
        the headline verbatim (those go through separate paths). A no-op on any
        text block that holds no headline, so user/tool text is untouched.
        """
        from qwenpaw.agents.context.scroll.serialize import (
            HeadlineDeltaState,
            strip_headline,
            strip_headline_delta,
        )

        try:
            payload = event.model_dump(mode="json")
        except Exception:  # noqa: BLE001 - fall back to the unstripped data
            return fallback

        # A content delta may split the protocol line over several events.
        # Track that state inside the current SSE request rather than on the
        # shared channel instance, where concurrent sessions could interfere.
        if (
            headline_stream_states is not None
            and getattr(event, "object", None) == "content"
            and getattr(event, "delta", False)
        ):
            msg_id = str(getattr(event, "msg_id", "") or "")
            index = int(getattr(event, "index", 0) or 0)
            stream_key = f"{msg_id}:{index}"
            raw_text = getattr(event, "text", "") or ""
            state = headline_stream_states.get(
                stream_key,
                HeadlineDeltaState(),
            )
            clean_text, state = strip_headline_delta(
                raw_text,
                state=state,
            )
            if isinstance(payload, dict) and "text" in payload:
                payload["text"] = clean_text
            if state.suppressing or state.pending:
                headline_stream_states[stream_key] = state
            else:
                headline_stream_states.pop(stream_key, None)

        def walk(node: Any) -> Any:
            if isinstance(node, str):
                return strip_headline(node)
            if isinstance(node, dict):
                for key, value in list(node.items()):
                    node[key] = walk(value)
                return node
            if isinstance(node, list):
                return [walk(value) for value in node]
            return node

        payload = walk(payload)
        return json.dumps(payload, ensure_ascii=False, default=str)

    def _serialize_event_for_sse(
        self,
        event: Any,
        headline_stream_states: dict[str, Any] | None = None,
    ) -> str:
        try:
            if hasattr(event, "model_dump_json"):
                data = event.model_dump_json()
            elif hasattr(event, "json"):
                data = event.json()
            else:
                data = json.dumps({"text": str(event)}, ensure_ascii=True)

            # Headlines reach the UI only through this raw-event path; rewrite
            # to strip them, but only when a fence marker is actually present
            # so the common (headline-free) event pays nothing.
            is_tracked_delta = (
                headline_stream_states is not None
                and getattr(event, "object", None) == "content"
                and getattr(event, "delta", False)
            )
            should_strip = (
                "⟦" in data
                or "〚" in data
                or bool(headline_stream_states)
                or is_tracked_delta
            )
            if hasattr(event, "model_dump") and should_strip:
                data = self._strip_event_headlines(
                    event,
                    data,
                    headline_stream_states,
                )

            return self._sanitize_surrogate_text(data)

        except Exception as err:
            logger.warning(
                f"Event JSON serialization failed ({type(err).__name__}); "
                f"using fallback",
            )
            try:
                if hasattr(event, "model_dump"):
                    payload = event.model_dump(mode="python")
                elif hasattr(event, "dict"):
                    payload = event.dict()
                else:
                    payload = {"text": str(event)}

                payload = self._sanitize_for_json(payload)
                return json.dumps(payload, ensure_ascii=True, default=str)
            except Exception as fallback_err:
                logger.error(
                    f"Fallback event serialization failed "
                    f"({type(fallback_err).__name__})",
                )
                return json.dumps(
                    {
                        "text": self._sanitize_surrogate_text(str(event)),
                    },
                    ensure_ascii=True,
                )

    @staticmethod
    def _flush_headline_stream_states(
        headline_stream_states: dict[str, Any],
        *,
        msg_id: str | None = None,
    ) -> list[str]:
        """Finalize buffered marker prefixes as ordinary content deltas."""
        from qwenpaw.agents.context.scroll.serialize import (
            flush_headline_delta,
        )

        flushed: list[str] = []
        for stream_key, state in list(headline_stream_states.items()):
            stream_msg_id, separator, raw_index = stream_key.rpartition(":")
            if not separator:
                stream_msg_id, raw_index = stream_key, "0"
            if msg_id is not None and stream_msg_id != msg_id:
                continue
            headline_stream_states.pop(stream_key, None)
            text = flush_headline_delta(state)
            if not text:
                continue
            try:
                index = int(raw_index)
            except ValueError:
                index = 0
            flushed.append(
                json.dumps(
                    {
                        "object": "content",
                        "delta": True,
                        "msg_id": stream_msg_id,
                        "index": index,
                        "text": text,
                    },
                    ensure_ascii=False,
                ),
            )
        return flushed

    @classmethod
    def from_env(
        cls,
        process: ProcessHandler,
        on_reply_sent: OnReplySent = None,
    ) -> "BaseChannel":
        raise NotImplementedError

    @classmethod
    def from_config(
        cls,
        process: ProcessHandler,
        config: Any,
        on_reply_sent: OnReplySent = None,
        display_config: ChannelDisplayConfig | None = None,
        no_text_debounce: bool = True,
    ) -> "BaseChannel":
        raise NotImplementedError

    def resolve_session_id(
        self,
        sender_id: str,
        channel_meta: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Map sender and optional channel meta to session_id.
        Override in subclasses for channel-specific session keys
        (e.g. short suffix of conversation_id for cron lookup).
        """
        return f"{self.channel}:{sender_id}"

    def build_agent_request_from_user_content(
        self,
        channel_id: str,
        sender_id: str,
        session_id: str,
        content_parts: List[Any],
        channel_meta: Optional[Dict[str, Any]] = None,
    ) -> "AgentRequest":
        """
        Build AgentRequest from runtime content parts (Message content list).
        Uses :mod:`qwenpaw.schemas` Message / Content types directly — no
        intermediate envelope. Subclasses call this after parsing the
        native payload into ``content_parts``.
        """
        from qwenpaw.schemas import (
            AgentRequest,
            Message,
            Role,
        )

        if not content_parts:
            content_parts = [
                TextContent(type=ContentType.TEXT, text=" "),
            ]
        msg = Message(
            type=MessageType.MESSAGE,
            role=Role.USER,
            content=content_parts,
        )
        return AgentRequest(
            session_id=session_id,
            user_id=sender_id,
            input=[msg],
            channel=channel_id,
        )

    def build_agent_request_from_native(
        self,
        native_payload: Any,
    ) -> "AgentRequest":
        """
        Convert channel-native message payload to AgentRequest.
        Subclasses must implement: parse native -> content_parts (runtime
        Content types), session_id, then build_agent_request_from_user_content.
        Attach channel_meta to result for send path:
        request.channel_meta = meta.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} must implement "
            "build_agent_request_from_native(native_payload)",
        )

    def _payload_to_request(self, payload: Any) -> "AgentRequest":
        """
        Convert queue payload to AgentRequest. Default: if payload looks like
        AgentRequest (has session_id, input), return it; else
        build_agent_request_from_native(payload). Override if needed.
        """
        if payload is None:
            raise ValueError("payload is None")
        if hasattr(payload, "session_id") and hasattr(payload, "input"):
            return payload
        return self.build_agent_request_from_native(payload)

    def get_to_handle_from_request(self, request: "AgentRequest") -> str:
        """
        Resolve send target (to_handle) from AgentRequest. Default: user_id.
        Override for channels that send by session_id (e.g. Feishu).
        """
        return getattr(request, "user_id", "") or ""

    def get_on_reply_sent_args(
        self,
        request: "AgentRequest",
        to_handle: str,
    ) -> tuple:
        """
        Args for _on_reply_sent(channel, *args). Default: (to_handle,
        session_id). Override e.g. to pass (user_id, session_id).
        """
        session_id = (
            getattr(request, "session_id", "") or f"{self.channel}:{to_handle}"
        )
        return (to_handle, session_id)

    async def refresh_webhook_or_token(self) -> None:
        """
        Optional: refresh webhook URL or API token. Override for channels
        that need periodic or on-401 refresh. Default no-op.
        """

    async def consume_one(self, payload: Any) -> InputReceipt | None:
        """
        Process one payload from the manager-owned queue. If
        _debounce_seconds > 0 and payload is native (dict with
        content_parts), append to buffer and flush after delay;
        otherwise call _consume_one_request(payload). Messages
        with no text are buffered until text arrives (see
        _apply_no_text_debounce). Override only when you need
        a different flow (e.g. print).
        """
        if self._debounce_seconds > 0 and self._is_native_payload(payload):
            key = self._message_debounce_key(payload)
            command = (
                self._extract_query_from_payload(payload)
                .lstrip()
                .startswith("/")
            )
            pending = self._debounce_pending.get(key)
            if command or (
                pending and not self._waits_for_caption(pending[-1])
            ):
                timer = self._debounce_timers.pop(key, None)
                if timer:
                    timer.cancel()
                await self._consume_buffered_batch(key)
                if command:
                    if await self._prepare_native_batch([payload]):
                        return await self._consume_one_request(payload)
                    return None
            if key in self._debounce_pending and self._debounce_pending[key]:
                self._on_debounce_buffer_append(
                    key,
                    payload,
                    self._debounce_pending[key],
                )
            self._debounce_pending.setdefault(key, []).append(payload)
            old = self._debounce_timers.pop(key, None)
            if old and not old.done():
                old.cancel()

            async def flush(k: str) -> None:
                await asyncio.sleep(self._debounce_seconds)
                self._debounce_timers.pop(k, None)
                await self._consume_buffered_batch(k)

            self._debounce_timers[key] = asyncio.create_task(flush(key))
            return None
        if self._is_native_payload(
            payload,
        ) and not await self._prepare_native_batch([payload]):
            return None
        return await self._consume_one_request(payload)

    async def _consume_buffered_batch(self, key: str) -> None:
        items = await self._prepare_native_batch(
            self._debounce_pending.pop(key, []),
        )
        if items:
            await self._consume_one_request(self.merge_native_items(items))

    def _input_parts(self, payload):
        if isinstance(payload, dict):
            return payload.get("content_parts") or []
        messages = getattr(payload, "input", None) or []
        return getattr(messages[0], "content", []) if messages else []

    def _waits_for_caption(self, payload):
        """Whether this upload can be combined with the next input."""
        parts = self._input_parts(payload)
        return (
            bool(parts)
            and self._no_text_debounce
            and not self._content_has_text(parts)
            and not self._content_has_audio(parts)
        )

    def _extract_query_from_payload(self, payload: Any) -> str:
        """Extract query text from payload for command detection.

        Args:
            payload: Native dict or AgentRequest

        Returns:
            Query text string (empty if not found)
        """
        for part in self._input_parts(payload):
            if isinstance(part, dict):
                text = part.get("text") if part.get("type") == "text" else ""
            else:
                text = (
                    part.text if getattr(part, "type", None) == "text" else ""
                )
            if text and text.strip():
                return text
        return ""

    def _debounce_payload(self, payload: Any) -> bool:
        """Apply no-text debounce on payload; return False if buffered."""
        if isinstance(payload, dict):
            content_parts = payload.get("content_parts") or []
        elif hasattr(payload, "input") and payload.input:
            content_parts = getattr(payload.input[0], "content", None) or []
        else:
            return True

        if not content_parts:
            return True

        session_id = self._message_debounce_key(payload)
        should_process, merged = self._apply_no_text_debounce(
            session_id,
            content_parts,
        )
        if not should_process:
            return False

        # Write merged parts back so downstream paths see full content.
        if isinstance(payload, dict):
            payload["content_parts"] = merged
        elif hasattr(payload, "input") and payload.input:
            first = payload.input[0]
            if hasattr(first, "model_copy"):
                payload.input[0] = first.model_copy(
                    update={"content": merged},
                )
            elif hasattr(first, "content"):
                first.content = merged
        return True

    def _input_route(self, payload):
        """Classify execution and whether the input can occupy a session slot."""
        if self._workspace is None or self._command_registry is None:
            return "direct"
        query = self._extract_query_from_payload(payload)
        command = session_command(query) if self.channel != "console" else None
        if command:
            if command == ("queue", "") and any(
                (p.get("type") if isinstance(p, dict) else p.type) != "text"
                for p in self._input_parts(payload)
            ):
                return "session"
            return (
                "stop"
                if command[0] == "stop" or queue_control(command)
                else "session"
            )
        if self._command_registry.is_control_command(query):
            return "control"
        return "session"

    async def _consume_one_request(self, payload: Any) -> InputReceipt | None:
        """
        Convert payload to request, apply no-text debounce, run _process,
        send messages, handle errors and on_reply_sent. Used by
        consume_one (direct or after time-debounce flush).

        If workspace is available, routes through SessionRegistry for tracking.
        Control commands bypass SessionRegistry for immediate response.
        """
        logger.debug(
            "base _consume_one_request: "
            f"has_workspace={self._workspace is not None}",
        )

        if await self.deny_unauthorized_input(payload):
            return None

        route = self._input_route(payload)
        # An upload belongs to the next content-bearing input, including
        # commands such as /queue. Control operations have no message body.
        if route in ("session", "direct"):
            if self._no_text_debounce and self.channel != "console":
                key = self._message_debounce_key(payload)
                if self._waits_for_caption(payload):
                    # Buffered uploads survive the ingress batch. Bound the live
                    # adapter, including metadata held by the SDK for a caption.
                    size = input_size(payload)
                    buffered = sum(
                        sum(sizes) for sizes in self._upload_sizes.values()
                    )
                    if (
                        len(self._upload_sizes.get(key, ())) >= MAX_WAITING
                        or buffered + size > MAX_INPUT_BYTES
                    ):
                        request = self._payload_to_request(payload)
                        try:
                            await self.report_session_input_failure(
                                request,
                                "upload_full",
                            )
                        finally:
                            if callable(
                                getattr(self, "discard_session_input", None),
                            ):
                                await self.discard_session_input(
                                    request,
                                    "cancelled",
                                )
                        return None
                    self._upload_sizes.setdefault(key, []).append(size)
                elif self._input_parts(payload):
                    self._upload_sizes.pop(key, None)
            if not self._debounce_payload(payload):
                return None

        request = self._payload_to_request(payload)
        if route in ("session", "stop"):
            return await self._deliver_session_input(request, payload)
        if route == "control":
            request._channel_control = True
        # Build meta from payload so session_webhook is never lost when
        # request has no channel_meta (e.g. AgentRequest schema has no field).
        if isinstance(payload, dict):
            meta_from_payload = dict(payload.get("meta") or {})
            if payload.get("session_webhook"):
                meta_from_payload["session_webhook"] = payload[
                    "session_webhook"
                ]
            # Always attach so channel _before_consume_process can use it
            # (e.g. Feishu save receive_id for cron send).
            setattr(request, "channel_meta", meta_from_payload)
        await self._consume_request(request, payload)
        return None

    async def _consume_request(
        self,
        request: "AgentRequest",
        payload: Any,
    ) -> None:
        """Run an admitted direct request, including response preparation."""
        to_handle = self.get_to_handle_from_request(request)
        prepare_meta = getattr(request, f"channel_meta", None)
        if not isinstance(prepare_meta, dict):
            prepare_meta = {}
        await self._run_delivery_hook(
            request,
            prepare_meta,
            f"before_consume_process",
            self._before_consume_process(request),
        )
        # Prefer meta built from payload so session_webhook is present when
        # request.channel_meta is missing (AgentRequest may not have the attr).
        if isinstance(payload, dict):
            send_meta = dict(payload.get("meta") or {})
            if payload.get("session_webhook"):
                send_meta["session_webhook"] = payload["session_webhook"]
        else:
            send_meta = getattr(request, "channel_meta", None) or {}
        if prepare_meta.get(f"_reply_failed"):
            send_meta[f"_reply_failed"] = True
        if prepare_meta.get(f"_reply_unknown"):
            send_meta[f"_reply_unknown"] = True
        send_meta = self._with_bot_prefix(send_meta)
        logger.info(
            "base _consume_one_request: send_meta has_session_webhook=%s",
            bool((send_meta or {}).get("session_webhook")),
        )
        await self._run_process_loop(request, to_handle, send_meta)

    async def _run_process_loop(
        self,
        request: "AgentRequest",
        to_handle: str,
        send_meta: Dict[str, Any],
    ) -> None:
        """
        Run _process and send events. Override to use channel-specific
        loop (e.g. DingTalk _process_one_request with webhook sends).
        """
        last_response = None
        session_id = getattr(request, "session_id", "") or ""
        notice_dispatch: Dict[str, Any] = {}
        self._clear_session_turn_usage(session_id)

        async def _guard(
            stage: str,
            coro: Awaitable[Any],
            default: Any = None,
        ) -> Any:
            return await self._run_delivery_hook(
                request,
                send_meta,
                stage,
                coro,
                default=default,
            )

        try:
            async for event in self._process(request):
                obj = getattr(event, "object", None)
                status = getattr(event, "status", None)
                if obj == "content":
                    if await _guard(
                        f"event_content",
                        self.on_event_content(
                            request,
                            to_handle,
                            event,
                            send_meta,
                        ),
                        default=False,
                    ):
                        continue
                if obj == "message" and status == RunStatus.Completed:
                    await _guard(
                        f"message_completed",
                        self.on_event_message_completed(
                            request,
                            to_handle,
                            event,
                            send_meta,
                        ),
                    )
                    await _guard(
                        f"model_fallback_notice",
                        self._send_model_fallback_notice(
                            to_handle,
                            event,
                            send_meta,
                            dispatched=notice_dispatch,
                        ),
                    )
                elif obj == "response":
                    last_response = event
                    await _guard(
                        f"event_response",
                        self.on_event_response(request, event),
                    )
            err_msg = self._get_response_error_message(last_response)
            if err_msg:
                self._clear_session_turn_usage(session_id)
                await _guard(
                    f"consume_error",
                    self._on_consume_error(
                        request,
                        to_handle,
                        f"Error: {err_msg}",
                    ),
                )
            else:
                await _guard(
                    f"process_completed",
                    self._on_process_completed(request, to_handle, send_meta),
                )
                await self._commit_turn_usage(
                    request,
                    session_id,
                    emit_sse=False,
                )
            await _guard(
                f"finalize_reply_delivery",
                self._finalize_reply_delivery(request, send_meta),
            )
            if self._on_reply_sent and self._should_notify_reply_sent(
                request,
                send_meta,
            ):
                args = self.get_on_reply_sent_args(request, to_handle)
                await self._on_reply_sent(self.channel, *args)
        except asyncio.CancelledError:
            logger.info(f"{self.channel} direct channel task cancelled")
            self._clear_session_turn_usage(session_id)
            raise
        except Exception as exc:
            logger.error(
                f"{self.channel} channel consume_one failed "
                f"({type(exc).__name__})",
            )
            self._clear_session_turn_usage(session_id)
            await _guard(
                f"consume_error",
                self._on_consume_error(
                    request,
                    to_handle,
                    f"An error occurred while processing your request.",
                ),
            )
        finally:
            await self._finish_response_cycle(session_id)

    def _get_response_error_message(self, last_response: Any) -> Optional[str]:
        """
        Extract error message from runtime response event.
        Handles AgentResponse.error or Event wrapper (e.g. .data / .response).
        """
        if not last_response:
            return None
        resp = last_response
        if getattr(last_response, "data", None) is not None:
            resp = last_response.data
        elif getattr(last_response, "response", None) is not None:
            resp = last_response.response
        err = getattr(resp, "error", None)
        if not err:
            return None
        if hasattr(err, "message"):
            return getattr(err, "message", None) or str(err)
        if isinstance(err, dict):
            return err.get("message") or str(err)
        return str(err)

    async def _before_consume_process(self, request: "AgentRequest") -> None:
        """
        Hook called once per consume_one before running _process. Override
        to e.g. save receive_id for send path (Feishu).
        """

    async def on_event_content(
        self,
        request: "AgentRequest",
        to_handle: str,
        event: Any,
        send_meta: Dict[str, Any],
    ) -> bool:
        """Hook: one content event. Return True if handled."""
        del request
        if getattr(event, "type", None) != ContentType.DATA:
            return False
        status = getattr(event, "status", None)
        if status != RunStatus.InProgress:
            return False
        if not self._display_config.show_tool_results:
            return False
        data = getattr(event, "data", None) or {}
        if not isinstance(data, dict) or "output" not in data:
            return False
        body = self._format_stream_tool_output_body(event)
        if not body:
            return False
        await self.send_content_parts(
            to_handle,
            [TextContent(text=body)],
            send_meta,
        )
        return True

    # ------------------------------------------------------------------
    # Streaming hooks — override in subclasses
    # ------------------------------------------------------------------

    def _stream_flush_timeout(self) -> float | None:
        """Fallback for hooks without their own outbound execution budget."""
        return self._STREAM_FLUSH_TIMEOUT_S

    def _stream_flush_done(self, task: asyncio.Task[None]) -> None:
        self._stream_flush_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.warning(
                f"{self.channel} streaming delta failed "
                f"({type(task.exception()).__name__})",
            )

    async def _await_stream_flush(self, send_meta, stream_type) -> None:
        from ...plugins.custody import TASK_STOP_SECONDS

        flushes = send_meta.get("_stream_flush", {})
        state = flushes.get(stream_type, {})
        task = state.get("task")
        try:
            if task is not None:
                # The task owns its execution deadline; joining never resets it.
                deadline = state.get("deadline")
                timeout = (
                    None
                    if deadline is None
                    else max(
                        0,
                        deadline
                        + TASK_STOP_SECONDS
                        - asyncio.get_running_loop().time(),
                    )
                )
                _, pending = await asyncio.wait({task}, timeout=timeout)
                if pending:
                    raise TimeoutError("Channel streaming flush did not stop")
                task.result()
        finally:
            if task is None or task.done():
                flushes.pop(stream_type, None)

    async def _stop_stream_flushes(
        self,
        send_meta=None,
        *,
        cancel=True,
    ) -> None:
        from ...plugins.custody import TASK_STOP_SECONDS

        flushes = (send_meta or {}).get("_stream_flush", {})
        tasks = (
            {state["task"] for state in flushes.values() if state.get("task")}
            if send_meta is not None
            else set(self._stream_flush_tasks)
        )
        for task in tasks:
            if cancel and not task.done() and not task.cancelling():
                task.cancel()
        try:
            if tasks:
                _, pending = await asyncio.wait(
                    tasks,
                    timeout=TASK_STOP_SECONDS,
                )
                if pending:
                    run = current_run.get()
                    if send_meta is None or run is None or not run.stopping:
                        raise TimeoutError(
                            "Channel streaming flush did not stop",
                        )
                    # A replacement run must not overtake the exact native
                    # callback if it ignored cancellation or its send budget.
                    await run_async_to_completion(
                        asyncio.gather(*pending, return_exceptions=True),
                    )
        finally:
            for kind, state in tuple(flushes.items()):
                task = state.get("task")
                if task is None or task.done():
                    flushes.pop(kind, None)

    def _get_stream_flush_meta(
        self,
        send_meta: Dict[str, Any],
        stream_type: str,
    ) -> Dict[str, Any]:
        """Return per-stream_type flush state dict from *send_meta*."""
        key = "_stream_flush"
        if key not in send_meta:
            send_meta[key] = {}
        if stream_type not in send_meta[key]:
            send_meta[key][stream_type] = {
                "task": None,
                "last_ts": 0.0,
            }
        return send_meta[key][stream_type]

    async def _safe_streaming_delta(
        self,
        request: "AgentRequest",
        to_handle: str,
        event: Any,
        send_meta: Dict[str, Any],
        stream_type: str,
        accumulated_text: str,
        deadline: float | None,
    ) -> None:
        """Install a fallback deadline once, at execution start."""
        task = asyncio.current_task()
        expiry = object()

        def expire():
            # Lifecycle cancellation may already be awaiting hook cleanup.
            if not task.done() and not task.cancelling():
                task.cancel(expiry)

        timer = (
            asyncio.get_running_loop().call_at(deadline, expire)
            if deadline is not None
            else None
        )
        try:
            if self._superseded_text(event):
                return
            with self._delivery_hook_context(request, send_meta):
                await self.on_streaming_delta(
                    request,
                    to_handle,
                    event,
                    send_meta,
                    stream_type,
                    accumulated_text=accumulated_text,
                )
            if accumulated_text.strip():
                self._mark_hook_delivery(request, send_meta, True)
        except asyncio.CancelledError as exc:
            if exc.args == (expiry,) and task.uncancel() == 0:
                raise TimeoutError(
                    "Channel streaming flush timed out",
                ) from None
            raise
        finally:
            if timer is not None:
                timer.cancel()

    async def on_streaming_start(
        self,
        request: "AgentRequest",
        to_handle: str,
        event: Any,
        send_meta: Dict[str, Any],
        stream_type: str,
        accumulated_text: str = "",
    ) -> None:
        """Called when a new streaming segment begins.

        *stream_type* is ``"reasoning"`` or ``"message"``.
        ``accumulated_text`` is always ``""`` at this point.
        """

    async def on_streaming_delta(
        self,
        request: "AgentRequest",
        to_handle: str,
        event: Any,
        send_meta: Dict[str, Any],
        stream_type: str,
        accumulated_text: str = "",
    ) -> None:
        """Called for each incremental text chunk.

        ``accumulated_text`` contains all text received so far
        for this *stream_type*, including the current delta.
        Useful for channels that overwrite the message bubble
        with full text on each update (e.g. WeCom).
        """

    async def on_streaming_end(
        self,
        request: "AgentRequest",
        to_handle: str,
        event: Any,
        send_meta: Dict[str, Any],
        stream_type: str,
        accumulated_text: str = "",
    ) -> bool | None:
        """Called when a streaming segment completes.

        An empty ``accumulated_text`` closes the existing preview in place.
        A nonempty value supplies its final text.
        Return True when the backend received the complete event including
        its non-text content. Those parts must not be submitted twice.
        """

    async def on_event_message_completed(
        self,
        request: "AgentRequest",
        to_handle: str,
        event: Any,
        send_meta: Dict[str, Any],
    ) -> None:
        """
        Hook: one message event completed. Default: send_message_content.
        Override for batch/debounce (e.g. DingTalk merge then send).
        """
        await self.send_message_content(to_handle, event, send_meta)

    @staticmethod
    def _model_fallback_events(event: Any) -> List[Dict[str, str]]:
        """Return valid, unique model fallback events from message metadata."""
        metadata = getattr(event, "metadata", None)
        if not isinstance(metadata, dict):
            message = getattr(event, "message", None)
            metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            return []

        nested_metadata = metadata.get("metadata")
        event_source = (
            nested_metadata if isinstance(nested_metadata, dict) else metadata
        )
        raw_events = event_source.get("qwenpaw_model_fallbacks")
        if not isinstance(raw_events, list):
            return []

        required_fields = (
            "from_provider_id",
            "from_model_id",
            "to_provider_id",
            "to_model_id",
            "reason_kind",
        )
        events: List[Dict[str, str]] = []
        seen: set[tuple[str, ...]] = set()
        for raw_event in raw_events:
            if not isinstance(raw_event, dict):
                continue
            if raw_event.get("type") != "model_fallback":
                continue
            if not all(
                isinstance(raw_event.get(field), str)
                for field in required_fields
            ):
                continue
            event_key = tuple(
                str(raw_event[field]) for field in required_fields
            )
            if event_key in seen:
                continue
            seen.add(event_key)
            events.append(
                {field: str(raw_event[field]) for field in required_fields},
            )
        return events

    @staticmethod
    def _format_model_fallback_notice(event: Dict[str, str]) -> str:
        """Format one model fallback event for channel users."""
        source = f"{event['from_provider_id']}:{event['from_model_id']}"
        target = f"{event['to_provider_id']}:{event['to_model_id']}"
        return (
            f"Model switched from {source} to {target} "
            f"({event['reason_kind']})."
        )

    @staticmethod
    def _media_omitted_notice(event: Any) -> str:
        """Return a one-line notice when media was left out of the request.

        Media that exceeds a provider limit is replaced with a text
        placeholder before the request is sent, so the model answers as if
        the file had never been attached. Without this line the user has no
        way to tell the difference between "the model ignored my image" and
        "the image never reached the model".
        """
        metadata = getattr(event, "metadata", None)
        if not isinstance(metadata, dict):
            message = getattr(event, "message", None)
            metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            return ""
        nested_metadata = metadata.get("metadata")
        event_source = (
            nested_metadata if isinstance(nested_metadata, dict) else metadata
        )
        raw_notice = event_source.get("qwenpaw_media_omitted")
        if not isinstance(raw_notice, dict):
            return ""
        count = raw_notice.get("count")
        if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            return ""
        reason = raw_notice.get("reason")
        suffix = (
            f" ({reason})"
            if isinstance(reason, str) and reason.strip()
            else ""
        )
        return (
            f"{count} media item(s) did not reach the model{suffix}. "
            "The original files are still available."
        )

    async def _send_model_fallback_notice(
        self,
        to_handle: str,
        event: Any,
        send_meta: Dict[str, Any],
        *,
        dispatched: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Send fallback and media-omission notices to non-Console channels.

        ``dispatched`` is the per-turn delivery state. One reply can emit
        two completed messages — a thinking block and the final text — and
        both carry the same omission metadata. The notice describes the
        turn, so it must be sent once.
        """
        if self.channel == "console":
            return
        notices = [
            self._format_model_fallback_notice(item)
            for item in self._model_fallback_events(event)
        ]
        omitted_notice = self._media_omitted_notice(event)
        if omitted_notice and dispatched is not None:
            if dispatched.get("media_omission_sent"):
                omitted_notice = ""
            else:
                dispatched["media_omission_sent"] = True
        if omitted_notice:
            notices.append(omitted_notice)
        if not notices:
            return
        await self.send_content_parts(
            to_handle,
            [
                TextContent(
                    type=ContentType.TEXT,
                    text="\n".join(notices),
                ),
            ],
            send_meta,
        )
        self._mark_hook_delivery(None, send_meta, True)

    async def on_event_response(
        self,
        request: "AgentRequest",
        event: Any,
    ) -> None:
        """Hook: response event received. Default: no-op."""

    async def _on_process_completed(
        self,
        request: "AgentRequest",
        to_handle: str,
        send_meta: Dict[str, Any],
    ) -> None:
        """Hook called after all events processed without error.

        Override for post-processing (e.g. Feishu DONE reaction).
        """

    async def _finish_response_cycle(self, session_id: str) -> None:
        """Run best-effort browser cleanup after one channel response cycle."""
        if not session_id or self._workspace is None:
            return
        workspace_dir = getattr(self._workspace, "workspace_dir", None)
        if workspace_dir is None:
            return
        try:
            from ...browser.execution.kernel import get_default_kernel_manager
            from ...browser.tool_entrypoint import derive_workspace_id

            await get_default_kernel_manager().on_response_cycle_end(
                derive_workspace_id(Path(workspace_dir)),
                session_id,
            )
        # Intentional boundary: provider cleanup cannot fail a channel reply.
        except Exception as exc:
            logger.warning(
                f"{self.channel} browser response-cycle cleanup failed "
                f"({type(exc).__name__})",
            )

    @staticmethod
    def _clear_session_turn_usage(session_id: str) -> None:
        """Drop any staged per-session usage (turn start / cancel / error)."""
        from ...token_usage.turn_usage import discard_turn_usage

        discard_turn_usage(session_id)

    async def _commit_turn_usage(
        self,
        request: "AgentRequest",
        session_id: str,
        *,
        emit_sse: bool = True,
    ) -> List[str]:
        """Finalize workspace usage and optionally emit its SSE view."""
        if not session_id:
            return []
        try:
            import importlib

            turn_usage = importlib.import_module(
                "qwenpaw.token_usage.turn_usage",
            )
            workspace = self._workspace
            finalizer = getattr(
                workspace,
                "finalize_turn_usage",
                None,
            )
            if inspect.iscoroutinefunction(finalizer):
                turn, ctx = await finalizer(  # pylint: disable=not-callable
                    request,
                )
            else:
                turn, ctx, _ = await turn_usage.resolve_turn_usage(
                    session_id=session_id,
                    agent_id=(
                        getattr(workspace, "agent_id", "default")
                        if workspace is not None
                        else "default"
                    ),
                    session=None,
                    user_id=getattr(request, "user_id", "") or "",
                    channel=(getattr(request, "channel", "") or self.channel),
                )
            if turn is None and ctx is None:
                return []
            self._on_turn_usage_ready(turn, ctx)
            if turn:
                logger.info(
                    "%s turn usage: prompt_tokens=%s "
                    "completion_tokens=%s total_tokens=%s",
                    self.channel,
                    turn.get("prompt_tokens", 0),
                    turn.get("completion_tokens", 0),
                    turn.get("total_tokens", 0),
                )
            if not emit_sse:
                return []
            payload: Dict[str, Any] = {
                "type": "turn_usage",
                "session_id": session_id,
                "usage": turn,
                "context_usage": ctx,
            }
            return [
                f"data: {json.dumps(payload, ensure_ascii=False)}\n\n",
            ]
        except Exception as exc:
            logger.warning(f"Turn usage commit skipped ({type(exc).__name__})")
            return []

    def _on_turn_usage_ready(
        self,
        turn: Optional[Dict[str, Any]],
        ctx: Optional[Dict[str, Any]],
    ) -> None:
        """Hook: channel-specific side effect once per-turn usage is staged
        (e.g. console prints a terminal status line). Default: no-op.
        """

    async def _on_consume_error(
        self,
        request: Any,
        to_handle: str,
        err_text: str,
    ) -> None:
        """
        Called when consume_one hits an error or response.error. Default:
        send err_text via send_content_parts. Override to send via channel
        API (e.g. imessage _send_sync).
        """
        meta = getattr(request, f"channel_meta", None) or {}
        await self.send_content_parts(
            to_handle,
            [TextContent(type=ContentType.TEXT, text=err_text)],
            meta,
        )
        self._mark_hook_delivery(
            request,
            meta,
            bool(err_text and err_text.strip()),
        )

    async def send_response(
        self,
        to_handle: str,
        response: "AgentResponse",
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Convert AgentResponse to this channel's reply and send.
        Default: take last message text from output and call
        send(to_handle, text, meta).
        Subclasses may override to support image, video attachments.
        """
        text = self._response_to_text(response)
        await self.send(to_handle, text or "", meta)

    def _message_to_content_parts(
        self,
        message: Any,
    ) -> List[OutgoingContentPart]:
        """
        Convert a Message (object=='message') into sendable parts.
        Delegates to self._renderer; override _renderer or _render_style
        for channel-specific formatting.
        """
        return self._renderer.message_to_parts(message)

    async def send_message_content(
        self,
        to_handle: str,
        message: Any,
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Send all content of a Message
        (text, image, video, audio, file, refusal).
        Subclasses may override send_content_parts for channel-specific
        multi-part sending.
        """
        parts = self._message_to_content_parts(message)
        if not parts:
            logger.debug(f"{self.channel} skipping send without content parts")
            return
        logger.debug(
            f"{self.channel} sending message content: "
            f"parts_count={len(parts)} "
            f"part_types={[getattr(p, 'type', None) for p in parts]}",
        )
        await self.send_content_parts(to_handle, parts, meta)
        self._mark_hook_delivery(None, meta, self._has_content_parts(parts))

    def _truncate_stream_tool_chunk(
        self,
        text: Any,
        limit: int = 72,
    ) -> str:
        preview = " ".join(str(text or "").split()).strip()
        if len(preview) > limit:
            return preview[:limit] + "..."
        return preview

    def _format_stream_tool_output_body(
        self,
        event: Any,
    ) -> Optional[str]:
        data = getattr(event, "data", None) or {}
        if not isinstance(data, dict):
            return None
        output = data.get("output")
        if isinstance(output, str):
            try:
                output = json.loads(output)
            except json.JSONDecodeError:
                return None
        if not isinstance(output, list):
            return None

        tool_name = data.get("name") or "tool"
        chunks: List[str] = []
        seen_chunks: set[str] = set()
        used = 0
        for block in output:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            raw_text = ""
            if block_type == "text":
                raw_text = str(block.get("text") or "")
            elif (
                block_type == "thinking" and self._display_config.show_thinking
            ):
                raw_text = str(block.get("thinking") or "")
            if not raw_text.strip():
                continue
            if not self._display_config.show_tool_details:
                return f"⌛️ **{tool_name}**:\n`...`"
            configured_limit = self._display_config.tool_result_max_length
            remaining = configured_limit - used
            if configured_limit and remaining <= 0:
                break
            preview = self._truncate_stream_tool_chunk(
                raw_text,
                min(72, remaining) if configured_limit else 72,
            )
            if not preview or preview in seen_chunks:
                continue
            seen_chunks.add(preview)
            chunks.append(preview)
            used += len(preview)
        if not chunks:
            return None
        return f"⌛️ **{tool_name}**:\n" + "\n".join(
            f"`{text}`" for text in chunks
        )

    async def send_content_parts(
        self,
        to_handle: str,
        parts: List[OutgoingContentPart],
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Send a list of content parts.
        Default: merge text/refusal into one text, append media URLs as
        fallback, send one message; optionally call send_media for each
        media part if overridden.
        """
        text_parts: List[str] = []
        media_parts: List[OutgoingContentPart] = []
        for p in parts:
            t = getattr(p, "type", None)
            if t == ContentType.TEXT and getattr(p, "text", None):
                text_parts.append(p.text or "")
            elif t == ContentType.REFUSAL and getattr(p, "refusal", None):
                text_parts.append(p.refusal or "")
            elif t in (
                ContentType.IMAGE,
                ContentType.VIDEO,
                ContentType.AUDIO,
                ContentType.FILE,
            ):
                media_parts.append(p)
        body = "\n".join(text_parts) if text_parts else ""
        prefix = (meta or {}).get("bot_prefix", "") or ""
        if prefix and body:
            body = prefix + "  " + body
        for m in media_parts:
            t = getattr(m, "type", None)
            if t == ContentType.IMAGE and getattr(m, "image_url", None):
                body += f"\n[Image: {m.image_url}]"
            elif t == ContentType.VIDEO and getattr(m, "video_url", None):
                body += f"\n[Video: {m.video_url}]"
            elif t == ContentType.FILE and (
                getattr(m, "file_url", None) or getattr(m, "file_id", None)
            ):
                body += f"\n[File: {m.file_url or m.file_id}]"
            elif t == ContentType.AUDIO and getattr(m, "data", None):
                body += "\n[Audio]"
        if body.strip():
            logger.debug(
                f"{self.channel} send_content_parts: "
                f"body_len={len(body)} media_parts={len(media_parts)}",
            )
            await self.send(to_handle, body.strip(), meta)
            self._mark_hook_delivery(None, meta, True)
        for m in media_parts:
            await self.send_media(to_handle, m, meta)
            self._mark_hook_delivery(None, meta, True)

    async def send_media(
        self,
        to_handle: str,
        part: OutgoingContentPart,
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Send a single media part (image, video, audio, file).
        Default: no-op (already appended to text in send_content_parts).
        Subclasses override to send real attachments.
        """
        pass

    def _response_to_text(self, response: "AgentResponse") -> str:
        """Extract reply text from the last ``message``-type output item.

        Searches backwards so trailing reasoning / tool-output items are
        skipped.
        """
        if not response.output:
            return ""

        last_msg = None
        for msg in reversed(response.output):
            if msg.type == MessageType.MESSAGE and msg.content:
                last_msg = msg
                break

        if not last_msg:
            return ""
        parts = []
        for c in last_msg.content:
            if getattr(c, "type", None) == ContentType.TEXT and getattr(
                c,
                "text",
                None,
            ):
                parts.append(c.text)
            elif getattr(c, "type", None) == ContentType.REFUSAL and getattr(
                c,
                "refusal",
                None,
            ):
                parts.append(c.refusal)
        return "".join(parts)

    def clone(self, config) -> "BaseChannel":
        """Clone a new channel instance with updated config, cloning
        process and on_reply_sent from self.

        Subclasses must implement from_config(process, config, on_reply_sent).

        Global tool detail visibility is preserved while per-channel display
        settings are reloaded from the new configuration.
        """
        return self.__class__.from_config(
            process=self._process,
            config=config,
            on_reply_sent=self._on_reply_sent,
            display_config=ChannelDisplayConfig.from_config(
                config,
                show_tool_details=self._display_config.show_tool_details,
            ),
        )

    async def health_check(self) -> Dict[str, Any]:
        """Return health status for this channel.

        Default implementation returns a basic status dict.
        Subclasses can override to add channel-specific checks
        (e.g. webhook reachability, token validity, polling status).

        Returns:
            Dict with at least: channel, status ("healthy" / "unhealthy"),
            and optional detail, error fields.
        """
        return {
            "channel": self.channel,
            "status": "healthy",
            "detail": "Channel is loaded and running.",
        }

    async def start(self) -> None:
        raise NotImplementedError

    async def prepare_stop(self) -> bool:
        """Settle owned calls before draining.

        Return True when preparation requires ingress to remain closed, even
        if draining fails. This default leaves legacy channels resumable.
        """
        await self._stop_stream_flushes(cancel=False)
        return False

    async def stop(self) -> None:
        raise NotImplementedError

    async def send(
        self,
        to_handle: str,
        text: str,
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Subclass implements: send one text
        (and optional attachments) to to_handle.
        """
        raise NotImplementedError

    def to_handle_from_target(self, *, user_id: str, session_id: str) -> str:
        """Map cron dispatch target to channel-specific to_handle.

        Default: use user_id. For many channels, this is enough.
        Discord proactive send relies on meta['channel_id'] or
         meta['user_id'] anyway.
        """
        return user_id

    def prepare_replay(
        self,
        to_handle: str,
        meta: Optional[Dict[str, Any]] = None,
    ) -> tuple[str, Dict[str, Any]]:
        """Prepare a replayable target handle and cleaned metadata.

        Refuses to strip delivery state when the prior outcome is unknown
        so idempotency fences cannot be bypassed.
        """
        source_meta = meta or {}
        if source_meta.get(f"_reply_unknown"):
            raise ValueError(f"REPLY_RESULT_UNKNOWN")
        clean_meta = {
            key: value
            for key, value in source_meta.items()
            if not (isinstance(key, str) and key.startswith(f"_"))
        }
        return to_handle, clean_meta

    async def send_event(
        self,
        *,
        user_id: str,
        session_id: str,
        event: "Event",
        meta: Optional[Dict[str, Any]] = None,
        dispatched: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Send a runner Event to this channel (non-stream).

        We only send when event is a completed message, then reuse
        send_message_content().

        ``dispatched`` is the turn-scoped delivery state. Direct dispatch
        has no process loop of its own, and one reply emits two completed
        messages (a thinking block and the final text), so a caller that
        walks a whole turn must hand the same mapping to every event of that
        turn — otherwise the media-omission notice is sent twice.
        """
        # Delay import to avoid hard dependency at module import time

        obj = getattr(event, "object", None)
        status = getattr(event, "status", None)

        if obj != "message" or status != RunStatus.Completed:
            return

        to_handle = self.to_handle_from_target(
            user_id=user_id,
            session_id=session_id,
        )
        await self.send_message_content(to_handle, event, meta)
        await self._send_model_fallback_notice(
            to_handle,
            event,
            meta or {},
            dispatched=dispatched,
        )

    async def send_approval_notification(
        self,
        *,
        session_id: str,
        user_id: str,
        request_id: str,
        tool_name: str,
        severity: str,
        result_summary: str,
        channel_meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Push a tool-guard approval notification.

        Constructs a mock event with metadata.message_type=tool_guard_approval
        so card-capable channels render interactive cards, while others fall
        back to plain text.
        """
        from qwenpaw.schemas import AgentRequest, Event

        to_handle = self.to_handle_from_target(
            user_id=user_id,
            session_id=session_id,
        )
        send_meta: Dict[str, Any] = dict(channel_meta or {})
        send_meta.setdefault("session_id", session_id)
        send_meta.setdefault("user_id", user_id)
        send_meta = self._with_bot_prefix(send_meta)

        event = Event(
            object="message",
            status=RunStatus.Completed,
            metadata={
                "metadata": {
                    "message_type": "tool_guard_approval",
                    "approval_request_id": request_id,
                    "tool_name": tool_name,
                    "severity": severity,
                },
            },
            content=[
                TextContent(type=ContentType.TEXT, text=result_summary),
            ],
        )
        request = AgentRequest(session_id=session_id, user_id=user_id)

        await self.on_event_message_completed(
            request,
            to_handle,
            event,
            send_meta,
        )
