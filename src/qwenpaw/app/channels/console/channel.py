# -*- coding: utf-8 -*-
# pylint: disable=too-many-branches,too-many-statements
"""Console Channel.

A lightweight channel that prints all agent responses to stdout.

Messages are sent to the agent via POST /api/console/chat. This channel
handles the **output** side: whenever a completed message event or a
proactive send arrives, it is pretty-printed to the terminal.
"""

from __future__ import annotations

import asyncio
import copy
import errno
import json as _json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Union

from qwenpaw.schemas import (
    AgentResponse,
    MessageType,
    Message,
    RunStatus,
)

from ....config.config import ConsoleConfig as ConsoleChannelConfig
from ...console_push_store import append as push_store_append
from ...replay_persistence import ReplayEvent
from ...chats.transcript_recorder import TRANSCRIPT_TURN_ID_CONTEXT_KEY
from ...notification_store import publish as publish_notification
from ....constant import DEFAULT_MEDIA_DIR
from ....token_usage.model_wrapper import TokenRecordingModelWrapper
from ....exceptions import ModelQuotaExceededException
from ....plugins.activity import PluginBusyError
from ....plugins.errors import SDKError
from ..private_reply import PrivateReply
from ..renderer import ChannelDisplayConfig
from ..base import (
    BaseChannel,
    AudioContent,
    ContentType,
    FileContent,
    ImageContent,
    OnReplySent,
    OutgoingContentPart,
    ProcessHandler,
    VideoContent,
    TextContent,
)
from ..utils import file_url_to_local_path

logger = logging.getLogger(__name__)

# ANSI colour helpers (degrade gracefully if not a tty)
_USE_COLOR = hasattr(sys.stdout, "isatty") and sys.stdout.isatty()

_GREEN = "\033[32m" if _USE_COLOR else ""
_YELLOW = "\033[33m" if _USE_COLOR else ""
_RED = "\033[31m" if _USE_COLOR else ""
_BOLD = "\033[1m" if _USE_COLOR else ""
_RESET = "\033[0m" if _USE_COLOR else ""


def _ts() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _replay_event(event: Any, data: str, request: Any) -> str:
    wire = f"data: {data}\n\n"
    if getattr(event, "object", None) == "response" and (
        getattr(request, "request_context", None) or {}
    ).get(
        TRANSCRIPT_TURN_ID_CONTEXT_KEY,
    ):
        # Envelope already emitted each Message; output stays on the wire.
        compact = event.model_dump_json(exclude={"output"})
        return ReplayEvent(wire, f"data: {compact}\n\n")
    return wire


def _started_by_agent(request: Any) -> bool:
    """True for a turn another agent started, not the user.

    spawn_subagent marks its requests with ``_spawn_subagent``, and both
    spawn_subagent and chat_with_agent / submit_to_agent name the calling
    agent in ``root_agent_id`` (agents/tools/agent_management.py).
    """
    request_context = getattr(request, "request_context", None)
    if not isinstance(request_context, dict):
        return False
    return bool(
        request_context.get("_spawn_subagent")
        or request_context.get("root_agent_id"),
    )


class ConsoleChannel(BaseChannel):
    """Console Channel: prints agent responses to stdout.

    Input is handled by ``POST /api/console/chat``; this channel only
    takes care of output (printing to the terminal).

    Supports filtering options via config:
        - display_config: Control thinking and tool message presentation
    """

    channel = "console"

    def __init__(
        self,
        process: ProcessHandler,
        enabled: bool,
        bot_prefix: str,
        on_reply_sent: OnReplySent = None,
        display_config: ChannelDisplayConfig | None = None,
        workspace_dir: Optional[Union[str, Path]] = None,
        media_dir: Optional[str] = None,
    ):
        """Initialize ConsoleChannel.

        Args:
            process: Handler for agent requests.
            enabled: Whether this channel is active.
            bot_prefix: Prefix string for bot messages.
            on_reply_sent: Callback when reply is sent.
            display_config: Thinking and tool display settings.
            workspace_dir: Agent workspace directory; used to resolve uploaded
                file names (media_dir = workspace_dir / "media").
            media_dir: Agent workspace directory for resolving uploads.
        """
        super().__init__(
            process,
            on_reply_sent=on_reply_sent,
            display_config=display_config,
            # Each console HTTP submission is a complete user message.
            # Attachments must run without waiting for a later text message.
            no_text_debounce=False,
        )
        self.enabled = enabled
        self.bot_prefix = bot_prefix
        self._workspace_dir = (
            Path(workspace_dir).expanduser() if workspace_dir else None
        )

        # Use workspace-specific media dir if workspace_dir is provided
        if not media_dir and self._workspace_dir:
            self._media_dir = self._workspace_dir / "media"
        elif media_dir:
            self._media_dir = Path(media_dir).expanduser()
        else:
            self._media_dir = DEFAULT_MEDIA_DIR
        self._media_dir.mkdir(parents=True, exist_ok=True)

        # When the controlling TTY/pipe is gone (e.g. daemon after terminal
        # close), further print() calls raise EIO/EPIPE; skip them after
        # one warning so daemon logs are not flooded.
        self._stdout_broken = False

        # Windows stdout encoding fix
        if sys.platform == "win32":
            try:
                sys.stdout.reconfigure(encoding="utf-8", errors="replace")
                sys.stderr.reconfigure(encoding="utf-8", errors="replace")
            except Exception as e:
                logger.debug(
                    "Failed to reconfigure stdout encoding on Windows: %s",
                    e,
                )

    @property
    def media_dir(self) -> Path:
        """Media directory"""
        return self._media_dir

    @classmethod
    def from_env(
        cls,
        process: ProcessHandler,
        on_reply_sent: OnReplySent = None,
    ) -> "ConsoleChannel":
        return cls(
            process=process,
            enabled=os.getenv("CONSOLE_CHANNEL_ENABLED", "1") == "1",
            bot_prefix=os.getenv("CONSOLE_BOT_PREFIX", ""),
            on_reply_sent=on_reply_sent,
            media_dir=os.getenv("CONSOLE_MEDIA_DIR", ""),
        )

    @classmethod
    def from_config(
        cls,
        process: ProcessHandler,
        config: ConsoleChannelConfig,
        on_reply_sent: OnReplySent = None,
        display_config: ChannelDisplayConfig | None = None,
        no_text_debounce: bool = True,
        workspace_dir: Optional[Union[str, Path]] = None,
    ) -> "ConsoleChannel":
        """Create ConsoleChannel from config.

        Args:
            process: Handler for agent requests.
            config: Console channel configuration.
            on_reply_sent: Callback when reply is sent.
            display_config: Thinking and tool display settings.
            workspace_dir: Agent workspace directory for resolving uploads.

        Returns:
            Configured ConsoleChannel instance.
        """
        return cls(
            process=process,
            enabled=config.enabled,
            bot_prefix=config.bot_prefix or "",
            on_reply_sent=on_reply_sent,
            display_config=display_config
            or ChannelDisplayConfig.from_config(config),
            workspace_dir=workspace_dir,
            media_dir=config.media_dir or "",
        )

    def resolve_session_id(
        self,
        sender_id: str,
        channel_meta: Optional[dict] = None,
    ) -> str:
        """Resolve session_id: use explicit meta['session_id'] when provided
        (e.g. from the HTTP /console/chat API), otherwise fall back to
        'console:<sender_id>'.
        """
        if channel_meta and channel_meta.get("session_id"):
            return channel_meta["session_id"]
        return f"{self.channel}:{sender_id}"

    def _resolve_console_upload_refs(
        self,
        content_parts: List[Any],
    ) -> List[Any]:
        """Resolve Image/File/Audio/VideoContent."""
        if not self._media_dir:
            return content_parts

        def resolve_one(part: Any) -> Optional[OutgoingContentPart]:
            content_type = getattr(part, "type", None)
            if content_type == ContentType.IMAGE:
                url = getattr(part, "image_url", None)
                if url:
                    return ImageContent(
                        type=ContentType.IMAGE,
                        image_url=url,
                    )
            elif content_type == ContentType.VIDEO:
                url = getattr(part, "video_url", None)
                if url:
                    return VideoContent(
                        type=ContentType.VIDEO,
                        video_url=url,
                    )
            elif content_type == ContentType.AUDIO:
                url = getattr(part, "data", None)
                if url:
                    return AudioContent(
                        type=ContentType.AUDIO,
                        data=url,
                    )
            elif content_type == ContentType.FILE:
                url = getattr(part, "file_url", None)
                if url:
                    return FileContent(
                        type=ContentType.FILE,
                        filename=getattr(part, "filename", None)
                        or Path(url).name,
                        file_url=url,
                    )
            elif content_type == ContentType.TEXT:
                return TextContent(type=ContentType.TEXT, text=part.text)
            return part

        input_content_parts = []
        for content in content_parts:
            part = resolve_one(content)
            if part is not None:
                input_content_parts.append(part)
        return input_content_parts

    def build_agent_request_from_native(self, native_payload: Any) -> Any:
        """
        Build AgentRequest from console native payload (dict with
        channel_id, sender_id, content_parts, meta). content_parts are
        runtime Content types.
        """
        payload = native_payload if isinstance(native_payload, dict) else {}
        channel_id = payload.get("channel_id") or self.channel
        sender_id = payload.get("sender_id") or ""
        content_parts = payload.get("content_parts") or []
        meta = payload.get("meta") or {}
        session_id = self.resolve_session_id(sender_id, meta)
        request = self.build_agent_request_from_user_content(
            channel_id=channel_id,
            sender_id=sender_id,
            session_id=session_id,
            content_parts=content_parts,
            channel_meta=meta,
        )
        message_metadata = payload.get("message_metadata")
        if isinstance(message_metadata, dict) and request.input:
            request.input[0].metadata = message_metadata
        request.channel_meta = meta
        request.root_session_id = (
            str(meta.get("root_session_id") or "").strip() or session_id
        )
        rc = meta.get("request_context")
        if isinstance(rc, dict) and rc:
            request.request_context = rc
        mso = payload.get("model_slot_override")
        if mso is not None:
            request.model_slot_override = mso
        return request

    async def _extract_media_message(self, message: Message) -> Message | None:
        """Extract media message from message."""
        parts = self._message_to_content_parts(message)
        media_message = None
        if message.type in (
            MessageType.FUNCTION_CALL_OUTPUT,
            MessageType.PLUGIN_CALL_OUTPUT,
            MessageType.MCP_TOOL_CALL_OUTPUT,
        ):
            new_parts = []
            for part in parts:
                if part.type == ContentType.IMAGE:
                    new_part = copy.deepcopy(part)
                    new_part.image_url = file_url_to_local_path(
                        new_part.image_url,
                    )
                    new_parts.append(new_part)
                elif part.type == ContentType.VIDEO:
                    new_part = copy.deepcopy(part)
                    new_part.video_url = file_url_to_local_path(
                        new_part.video_url,
                    )
                    new_parts.append(new_part)
                elif part.type == ContentType.AUDIO:
                    new_part = copy.deepcopy(part)
                    new_part.data = file_url_to_local_path(new_part.data)
                    new_parts.append(new_part)
                elif part.type == ContentType.FILE:
                    new_part = copy.deepcopy(part)
                    new_part.file_url = file_url_to_local_path(
                        new_part.file_url,
                    )
                    new_parts.append(new_part)
            if new_parts:
                media_message = Message(
                    type=MessageType.MESSAGE,
                    role="assistant",
                    content=new_parts,
                    status=RunStatus.Completed,
                )
                media_message.object = "message"
        return media_message

    def _on_turn_usage_ready(
        self,
        turn: Optional[Dict[str, Any]],
        ctx: Optional[Dict[str, Any]],
    ) -> None:
        """Print a one-line terminal summary when per-turn usage is staged.

        The shared SSE block is built by ``BaseChannel`` — the console only
        adds the terminal status line on top of it.
        """
        if turn and ctx:
            self._print_status_line(turn, ctx)

    def _print_status_line(
        self,
        turn: Dict[str, Any],
        ctx: Dict[str, Any],
    ) -> None:
        """Print a one-line terminal summary of turn + context usage."""
        from ....token_usage import fmt_tokens

        pt = turn.get("prompt_tokens", 0)
        ct = turn.get("completion_tokens", 0)
        tt = turn.get("total_tokens", 0)
        est = int(ctx.get("estimated_tokens", 0) or 0)
        mx = int(ctx.get("max_input_length", 0) or 0)
        ratio = ctx.get("context_usage_ratio", 0) or 0
        turn_line = (
            f"{_GREEN}Turn {_BOLD}{fmt_tokens(tt)}{_RESET} "
            f"(in {fmt_tokens(pt)} · out {fmt_tokens(ct)})"
        )
        ctx_line = (
            f" · Context {_BOLD}{fmt_tokens(est)}{_RESET} / "
            f"{fmt_tokens(mx)} ({ratio:.1f}%)"
        )
        self._safe_print(f"📝 {turn_line}{ctx_line}")

    async def stream_one(
        self,
        payload: Any,
        private_reply: PrivateReply | None = None,
    ) -> AsyncGenerator[str, None]:
        """Process one payload and yield SSE-formatted events"""
        if isinstance(payload, dict) and "content_parts" in payload:
            session_id = self.resolve_session_id(
                payload.get("sender_id") or "",
                payload.get("meta"),
            )
            content_parts = payload.get("content_parts") or []
            should_process, merged = self._apply_no_text_debounce(
                session_id,
                content_parts,
            )
            if not should_process:
                return
            payload = {**payload, "content_parts": merged}
            request = self.build_agent_request_from_native(payload)
        else:
            request = payload
            session_id = getattr(request, "session_id", "") or ""
            if getattr(request, "input", None):
                contents = list(
                    getattr(request.input[0], "content", None) or [],
                )
                should_process, merged = self._apply_no_text_debounce(
                    session_id,
                    contents,
                )
                if not should_process:
                    return
                if merged and hasattr(request.input[0], "content"):
                    request.input[0].content = merged
        session_id = getattr(request, "session_id", "") or session_id
        self._clear_session_turn_usage(session_id)
        user_id = getattr(request, "user_id", "") or ""
        channel_name = getattr(request, "channel", "") or self.channel
        notification_session_id = session_id

        # Refresh the chat's updated_at so the console session list surfaces
        # this new message as the latest activity (issue #6131). stream_one is
        # the single console executor for the web streaming, background-task,
        # and terminal CLI paths, so touching here covers them all. We only
        # touch an already-existing chat (never create one) to preserve the
        # current behavior for sessions that have no ChatSpec yet.
        if self._workspace is not None and session_id:
            try:
                chat_mgr = getattr(self._workspace, "chat_manager", None)
                if chat_mgr is not None:
                    touched_chat = await chat_mgr.touch_chat_by_session(
                        session_id=session_id,
                        channel=channel_name,
                        user_id=user_id or None,
                    )
                    if touched_chat is not None:
                        notification_session_id = touched_chat.id
            except Exception as exc:  # pylint: disable=broad-except
                logger.debug(
                    f"Console could not touch chat updated_at "
                    f"({type(exc).__name__})",
                )

        process_iterator = None
        try:
            send_meta = getattr(request, "channel_meta", None) or {}
            send_meta.setdefault("bot_prefix", self.bot_prefix)
            last_response = None
            event_count = 0
            last_usage = None
            headline_stream_states: dict[str, Any] = {}
            completed_response: Any | None = None

            process_iterator = self._process(request)
            async for event in process_iterator:
                usage = TokenRecordingModelWrapper.peek_usage_for_session(
                    session_id,
                )
                if usage is not None and usage is not last_usage:
                    last_usage = usage
                    tokens = usage.get(f"context_tokens")
                    limit = usage.get(f"context_size", 0)
                    payload = {
                        f"type": f"turn_usage",
                        f"session_id": session_id,
                        f"usage": usage,
                        f"context_usage": (
                            {
                                f"estimated_tokens": tokens,
                                f"max_input_length": limit,
                                f"context_usage_ratio": (
                                    min(tokens / limit * 100, 100)
                                    if limit
                                    else 0
                                ),
                            }
                            if tokens is not None
                            else None
                        ),
                    }
                    yield f"data: {_json.dumps(payload)}\n\n"
                event_count += 1
                obj = getattr(event, "object", None)
                status = getattr(event, "status", None)
                ev_type = getattr(event, "type", None)

                logger.debug(
                    "console event #%s: object=%s status=%s type=%s",
                    event_count,
                    obj,
                    status,
                    ev_type,
                )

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

                if obj == "response" and status == RunStatus.Completed:
                    completed_response = event
                else:
                    data = self._serialize_event_for_sse(
                        event,
                        headline_stream_states,
                    )
                    yield _replay_event(event, data, request)

                if obj == "message" and status == RunStatus.Completed:
                    parts = self._message_to_content_parts(event)
                    self._print_parts(
                        parts,
                        ev_type,
                        role=getattr(event, "role", None),
                    )

                elif obj == "response":
                    last_response = event

            for pending_data in self._flush_headline_stream_states(
                headline_stream_states,
            ):
                yield f"data: {pending_data}\n\n"

            err_msg = self._get_response_error_message(last_response)
            usage_sse: list[str] = []
            if err_msg:
                self._clear_session_turn_usage(session_id)
                self._print_error(err_msg)
            else:
                usage_sse = await self._commit_turn_usage(
                    request,
                    session_id,
                    emit_sse=True,
                )

            # Emit usage before the terminal response. Some consumers stop
            # reading as soon as ``response.completed`` arrives.
            for sse in usage_sse:
                yield sse

            if completed_response is not None:
                if (
                    private_reply
                    and not err_msg
                    and not _started_by_agent(request)
                ):
                    try:
                        result = await private_reply.send(
                            self._workspace,
                            completed_response,
                        )
                    except Exception as exc:
                        logger.warning(
                            "Private reply unavailable (%s)",
                            type(exc).__name__,
                        )
                        result = "failed"
                    delivery = {"type": "private_reply", "status": result}
                    yield f"data: {_json.dumps(delivery)}\n\n"
                data = self._serialize_event_for_sse(
                    completed_response,
                    headline_stream_states,
                )
                yield _replay_event(completed_response, data, request)

            logger.info(
                "console stream done: event_count=%s has_response=%s",
                event_count,
                last_response is not None,
            )

            to_handle = request.user_id or ""
            if self._on_reply_sent:
                await self._on_reply_sent(
                    self.channel,
                    to_handle,
                    request.session_id or f"{self.channel}:{to_handle}",
                )

            # "Reply completion" is about the user's own turns: a subagent
            # or another agent's call finishing is not a reply to the user
            if (
                not err_msg
                and last_response is not None
                and last_response.status == RunStatus.Completed
                and session_id
                and not _started_by_agent(request)
            ):
                publish_notification(
                    category=f"conversation",
                    agent_id=getattr(self._workspace, f"agent_id", f"default"),
                    title=f"QwenPaw",
                    body=f"",
                    session_id=notification_session_id,
                )

        except asyncio.CancelledError:
            self._clear_session_turn_usage(session_id)
            raise
        except ModelQuotaExceededException as e:
            self._clear_session_turn_usage(session_id)
            logger.warning("rate limit hit: %s", e)
            alternatives = self._get_free_model_alternatives()
            rl_event = _json.dumps(
                {
                    "type": "rate_limited",
                    "error": str(e).strip(),
                    "alternatives": alternatives,
                },
            )
            yield f"data: {rl_event}\n\n"
            self._print_error(str(e).strip())
        except Exception as e:
            self._clear_session_turn_usage(session_id)
            logger.exception("console process/reply failed")
            err_msg = str(e).strip() or "An error occurred while processing."
            self._print_error(err_msg)
            if isinstance(e, (SDKError, PluginBusyError)):
                response = AgentResponse(
                    object="response",
                    session_id=session_id,
                    status=RunStatus.Failed,
                    error={
                        "code": (
                            "plugin_busy"
                            if isinstance(e, PluginBusyError)
                            else (
                                "backend_unavailable"
                                if err_msg.startswith("backend_unavailable:")
                                else "sdk_error"
                            )
                        ),
                        "message": err_msg,
                    },
                )
                yield f"data: {self._serialize_event_for_sse(response)}\n\n"
        finally:
            try:
                close_process = getattr(process_iterator, "aclose", None)
                if close_process is not None:
                    await close_process()
            finally:
                try:
                    await self._on_response_cycle_end(session_id)
                except Exception as exc:  # pylint: disable=broad-except
                    logger.warning(
                        f"Console response-cycle cleanup failed "
                        f"({type(exc).__name__})",
                    )

    async def _on_response_cycle_end(self, session_id: str) -> None:
        """Delegate console streaming cleanup to the shared channel path."""
        await self._finish_response_cycle(session_id)

    async def consume_one(self, payload: Any) -> None:
        """Process one payload; drain stream_one (queue/terminal)."""
        async for _ in self.stream_one(payload):
            pass

    # ── pretty-print helpers ────────────────────────────────────────

    def _mark_stdout_broken(self, exc: OSError) -> None:
        """Disable further console prints after stdout becomes unusable."""
        if self._stdout_broken:
            return
        self._stdout_broken = True
        logger.warning(
            "Console stdout is unavailable (%s); "
            "suppressing further console prints",
            exc,
        )

    def _safe_print(self, text: str) -> None:
        """Safely print text, handling Windows encoding and pipe issues.

        On Windows, print() can raise OSError [Errno 22] when output is
        piped or contains unsupported characters. This wrapper handles
        such cases gracefully.

        When stdout is detached/closed (common for ``qwenpaw app`` after
        the launching terminal exits), print() raises EIO/EPIPE. Log once
        and suppress further prints instead of flooding ERROR logs.
        """
        if self._stdout_broken:
            return
        try:
            print(text)
        except BrokenPipeError as e:
            self._mark_stdout_broken(e)
        except OSError as e:
            if e.errno == 22:
                logger.warning(
                    "Print failed with OSError [Errno 22], attempting "
                    "fallback encoding",
                )
                try:
                    sys.stdout.buffer.write(
                        text.encode("utf-8", errors="replace"),
                    )
                    sys.stdout.buffer.write(b"\n")
                    sys.stdout.buffer.flush()
                except Exception as fallback_err:
                    logger.error(
                        "Failed to print even with fallback: %s",
                        fallback_err,
                    )
            elif e.errno in (errno.EIO, errno.EPIPE):
                self._mark_stdout_broken(e)
            else:
                logger.error("Print failed with OSError: %s", e)

    def _print_parts(
        self,
        parts: List[OutgoingContentPart],
        ev_type: Optional[str] = None,
        role: Optional[str] = None,
    ) -> None:
        """Print a completed message with its author and content."""
        ts = _ts()
        label = f" ({ev_type})" if ev_type else ""
        is_user = role == "user"
        icon, author = ("👤", "User") if is_user else ("🤖", "Bot")
        prefix = "" if is_user else self.bot_prefix
        self._safe_print(
            f"\n{_GREEN}{_BOLD}{icon} [{ts}] {author}{label}{_RESET}",
        )
        for p in parts:
            t = getattr(p, "type", None)
            if t == ContentType.TEXT and getattr(p, "text", None):
                self._safe_print(f"{prefix}{p.text}")
            elif t == ContentType.REFUSAL and getattr(p, "refusal", None):
                self._safe_print(f"{_RED}⚠ Refusal: {p.refusal}{_RESET}")
            elif t == ContentType.IMAGE and getattr(p, "image_url", None):
                self._safe_print(f"{_YELLOW}🖼  [Image: {p.image_url}]{_RESET}")
            elif t == ContentType.VIDEO and getattr(p, "video_url", None):
                self._safe_print(f"{_YELLOW}🎬 [Video: {p.video_url}]{_RESET}")
            elif t == ContentType.AUDIO and getattr(p, "data", None):
                self._safe_print(f"{_YELLOW}🔊 [Audio]{_RESET}")
            elif t == ContentType.FILE:
                url = (
                    getattr(p, "file_url", None)
                    or getattr(p, "file_id", None)
                    or ""
                )
                self._safe_print(f"{_YELLOW}📎 [File: {url}]{_RESET}")
        self._safe_print("")

    def _get_free_model_alternatives(self) -> list:
        """Return a list of alternative free models."""
        try:
            from ....providers.provider_manager import (
                ProviderManager,
            )

            pm = ProviderManager.get_instance()
            if pm is None:
                return []
            alternatives = []
            all_providers = list(
                pm.builtin_providers.values(),
            ) + list(pm.custom_providers.values())
            for p in all_providers:
                for m in p.models + p.extra_models:
                    if p.model_pricing(m) == f"free" and not m.remote_missing:
                        alternatives.append(
                            {
                                "provider_id": p.id,
                                "provider_name": p.name,
                                "model_id": m.id,
                                "model_name": m.name or m.id,
                            },
                        )
            return alternatives[:8]
        except Exception:
            return []

    def _print_error(self, err: str) -> None:
        ts = _ts()
        self._safe_print(
            f"\n{_RED}{_BOLD}❌ [{ts}] Error{_RESET}\n{_RED}{err}{_RESET}\n",
        )

    def _parts_to_text(
        self,
        parts: List[OutgoingContentPart],
        meta: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Merge parts to one body string (same logic as base send_content_parts).
        """
        text_parts: List[str] = []
        for p in parts:
            t = getattr(p, "type", None)
            if t == ContentType.TEXT and getattr(p, "text", None):
                text_parts.append(p.text or "")
            elif t == ContentType.REFUSAL and getattr(p, "refusal", None):
                text_parts.append(p.refusal or "")
        body = "\n".join(text_parts) if text_parts else ""
        prefix = (meta or {}).get("bot_prefix", self.bot_prefix) or ""
        if prefix and body:
            body = prefix + "  " + body
        return body

    # ── send (for proactive sends / cron) ───────────────────────────

    async def send(
        self,
        to_handle: str,
        text: str,
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Send a text message — prints to stdout and pushes to frontend."""
        if not self.enabled:
            return
        ts = _ts()
        prefix = (meta or {}).get("bot_prefix", self.bot_prefix) or ""
        self._safe_print(
            f"\n{_GREEN}{_BOLD}🤖 [{ts}] Bot → {to_handle}{_RESET}\n"
            f"{prefix}{text}\n",
        )
        sid = (meta or {}).get("session_id")
        if (
            sid
            and text.strip()
            and not (meta or {}).get("suppress_console_push")
        ):
            await push_store_append(sid, text.strip())

    async def send_content_parts(
        self,
        to_handle: str,
        parts: List[OutgoingContentPart],
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Send content parts — prints to stdout and pushes to frontend store.
        """
        self._print_parts(parts)
        sid = (meta or {}).get("session_id")
        if sid and not (meta or {}).get("suppress_console_push"):
            body = self._parts_to_text(parts, meta)
            if body.strip():
                await push_store_append(sid, body.strip())

    # ── lifecycle ───────────────────────────────────────────────────

    async def health_check(self) -> Dict[str, Any]:
        """Console channel is always healthy when enabled."""
        if not self.enabled:
            return {
                "channel": self.channel,
                "status": "disabled",
                "detail": "Console channel is disabled.",
            }
        return {
            "channel": self.channel,
            "status": "healthy",
            "detail": "Console channel is running.",
        }

    async def start(self) -> None:
        if not self.enabled:
            logger.debug("console channel disabled")
            return
        logger.info("Console channel started")

    async def stop(self) -> None:
        if not self.enabled:
            return
        logger.info("console channel stopped")
