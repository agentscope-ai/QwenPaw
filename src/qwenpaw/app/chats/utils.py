# -*- coding: utf-8 -*-
import json
import logging
import platform
import re
from datetime import datetime, timezone, tzinfo
from functools import lru_cache
from typing import List, Optional, Union
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from agentscope.message import Msg
from agentscope.state import AgentState
from pydantic import ValidationError
from qwenpaw.agents.context.scroll.serialize import strip_headline
from qwenpaw.schemas import (
    Message,
    TextContent,
    ImageContent,
    AudioContent,
    VideoContent,
    FileContent,
    DataContent,
    FunctionCall,
    FunctionCallOutput,
    MessageType,
    ContentType,
)
from qwenpaw.exceptions import (
    AgentRuntimeErrorException,
)

from ...config import load_config
from ...config.timezone import detect_system_timezone
from ...constant import (
    QWENPAW_MESSAGE_TAG_KEY,
    QWENPAW_USER_CONTENT_KEY,
    SCROLL_MEMORY_MESSAGE_TAG,
    TIMELINE_HIDDEN_USER_MESSAGE_TAGS,
)
from ...runtime.reply_cycle import reply_block_metadata, reply_item_id

# Maximum characters of a single ``tool_result`` output included in served
# chat history when ``truncate_oversized_outputs=True``. Tool outputs such as
# files sent via ``send_file_to_user`` or screenshots are persisted as base64
# inside ``tool_result``; returning them verbatim can inflate one chat-history
# response to 10+ MB and reliably trip the console's fixed 30 s request
# timeout on slow links (GH-8228).
_MAX_TOOL_OUTPUT_CHARS = 64 * 1024

# Inline base64 blobs above this size are replaced structurally before
# serialisation. 4 KB matches the console's ``LARGE_BASE64_CHARS``: the UI
# never renders base64 from the output blob (it reads ``source.url`` and
# replaces large inline blobs), so dropping the payload is safe and makes
# the served response both smaller and still valid JSON.
_BASE64_KEEP_CHARS = 4 * 1024


def _cap_tool_output(
    output: Optional[Union[str, list, dict]],
    max_chars: int,
) -> Optional[Union[str, list, dict]]:
    """Bound a served ``tool_result`` output without breaking JSON.

    ``ToolResultBlock.output`` is ``str | list[TextBlock | DataBlock]``;
    screenshots and ``view_image`` results persist as a list with the
    base64 inside ``DataBlock.source.data``. Slicing the serialised JSON
    string would cut inside a string literal and yield invalid JSON, so
    oversized base64 blocks are replaced structurally *before* JSON
    serialisation, and only plain ``str`` outputs are sliced. ``None``
    (no output) is returned unchanged.
    """
    if isinstance(output, list):
        capped = []
        for block in output:
            block = dict(block) if isinstance(block, dict) else block
            if isinstance(block, dict):
                src = block.get("source")
                if (
                    isinstance(src, dict)
                    and src.get("type") == "base64"
                    and len(src.get("data", "")) > _BASE64_KEEP_CHARS
                ):
                    n = len(src["data"])
                    name = block.get("name") or "media"
                    block = {
                        "type": "text",
                        "text": f"[{name}: base64 omitted from history,"
                        f" {n} chars]",
                    }
            capped.append(block)
        return capped
    if isinstance(output, str) and len(output) > max_chars:
        return output[:max_chars] + f" [output truncated: {len(output)} chars]"
    return output


logger = logging.getLogger(__name__)


def _fixed_local_tz() -> tzinfo:
    """The process's current fixed offset, as ``datetime.now()`` sees it."""
    return datetime.now().astimezone().tzinfo or timezone.utc


def _resolve_process_zone() -> Optional[ZoneInfo]:
    """Return the host's IANA zone, or ``None`` when none can be resolved."""
    try:
        return ZoneInfo(detect_system_timezone())
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return None


def _zone_explains_offset(zone: ZoneInfo, fixed: tzinfo) -> bool:
    """Whether *zone* puts the current wall clock at *fixed*'s offset.

    ``detect_system_timezone()`` cannot report failure — it falls back to
    ``"UTC"`` — so a resolved zone is only trustworthy when it agrees with
    the offset the process is actually running at.  Otherwise a host whose
    zone cannot be resolved would be stamped ``+00:00`` — off by the whole
    UTC offset, not by the DST delta.
    """
    now = datetime.now()
    return (
        now.replace(tzinfo=zone).utcoffset()
        == now.replace(
            tzinfo=fixed,
        ).utcoffset()
    )


@lru_cache(maxsize=1)
def _process_local_tz():
    """Return the process-local timezone used by ``datetime.now()``.

    Resolve the host's IANA zone so the returned ``tzinfo`` carries DST
    rules.  ``datetime.now().astimezone().tzinfo`` only ever describes the
    *current* offset (a fixed ``datetime.timezone``), so attaching it to a
    naive timestamp recorded in the opposite DST half-year silently shifts
    the value by the DST delta.  The resolved zone is kept only when it
    explains the process's current offset; otherwise it falls back to the
    previous behaviour and uses the fixed offset.
    """
    fixed = _fixed_local_tz()
    zone = _resolve_process_zone()
    if zone is not None and _zone_explains_offset(zone, fixed):
        return zone
    return fixed


def _timestamp_instant(ts_value: str) -> datetime | None:
    """Parse one stored timestamp into an aware UTC instant."""
    try:
        dt_obj = datetime.fromisoformat(ts_value)
    except (ValueError, TypeError):
        return None
    if dt_obj.tzinfo is None:
        dt_obj = dt_obj.replace(tzinfo=_process_local_tz())
    return dt_obj.astimezone(timezone.utc)


def _normalize_msg_timestamp(ts_value: str, user_tz: ZoneInfo) -> str:
    """Normalize a Msg timestamp string into the user's timezone.

    AgentScope writes ``Msg.created_at`` with ``datetime.now().isoformat()``,
    so a naive value is a process-local wall clock — not UTC and not
    ``user_timezone``. Aware values keep their encoded offset.
    Unparseable inputs are returned unchanged.
    """
    instant = _timestamp_instant(ts_value)
    if instant is None:
        return ts_value
    return instant.astimezone(user_tz).isoformat()


def _is_scroll_memory_placeholder(msg: Msg) -> bool:
    """Return whether *msg* is model-only Scroll context, not transcript.

    New placeholders carry an explicit metadata tag. The structural fallback
    hides already-persisted sessions created before that tag existed, while
    remaining narrow enough not to suppress an ordinary user message that
    merely discusses ``[context compressed]``.
    """
    metadata = getattr(msg, "metadata", None)
    if (
        isinstance(metadata, dict)
        and metadata.get(QWENPAW_MESSAGE_TAG_KEY) == SCROLL_MEMORY_MESSAGE_TAG
    ):
        return True

    if msg.role != "user" or msg.name != "memory":
        return False
    text = msg.get_text_content() or ""
    return (
        text.lstrip().startswith("<system-info>")
        and "[context compressed]" in text
    )


# Visual compression collapses history/context ranges into user-role
# messages with these names. They are model-only reconstructions.
_VISUAL_PLACEHOLDER_NAMES = frozenset(
    {"visual_context", "visual_history"},
)


def _is_timeline_hidden_user_message(msg: Msg) -> bool:
    """Return whether *msg* has another authoritative timeline entry.

    Loop gates, stop handlers, and rubric evaluation append tagged
    ``role="user"`` stubs to keep a turn going; visual compression
    collapses history into ``visual_history`` / ``visual_context``
    user messages. Voice-routed task payloads remain real Agent context,
    but their finalized transcript is already the visible user event.
    """
    if msg.role != "user":
        return False
    if msg.name in _VISUAL_PLACEHOLDER_NAMES:
        return True
    metadata = getattr(msg, "metadata", None)
    return (
        isinstance(metadata, dict)
        and metadata.get(QWENPAW_MESSAGE_TAG_KEY)
        in TIMELINE_HIDDEN_USER_MESSAGE_TAGS
    )


def parse_legacy_memory_state(
    memory_raw: dict,
) -> tuple[List[Msg], str]:
    """Parse a 1.x ``InMemoryMemory.state_dict()`` payload.

    1.x stored ``{"content": [[msg_dict, marks], ...],
    "_compressed_summary": str}``.  2.0 keeps messages on
    ``AgentState.context`` instead, so this helper exists only for
    sessions on disk that pre-date the migration.  ``marks`` are dropped
    (only ``HINT`` / ``COMPRESSED`` were used and neither is reachable
    from the new state schema).

    Returns ``(messages, summary)``; either may be empty.
    """
    messages: List[Msg] = []
    for item in memory_raw.get("content", []) or []:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            payload = item[0]
        else:
            payload = item
        if isinstance(payload, dict):
            messages.append(Msg.from_dict(payload))
        elif isinstance(payload, Msg):
            messages.append(payload)
    summary = memory_raw.get("_compressed_summary") or ""
    return messages, summary


def session_state_to_messages(state: dict) -> List[Message]:
    """Convert persisted agent state into user-visible history messages."""
    agent_raw = state.get("agent") or {}
    memories: List[Msg] = []
    state_raw = agent_raw.get("state")
    if isinstance(state_raw, dict):
        try:
            memories = list(AgentState.model_validate(state_raw).context)
        except Exception:
            logger.debug(
                "Failed to parse agent.state, falling back to legacy",
                exc_info=True,
            )
    if not memories:
        memory_raw = agent_raw.get("memory") or {}
        if memory_raw:
            memories, _summary = parse_legacy_memory_state(memory_raw)
    return agentscope_msg_to_message(memories)


def build_env_context(
    session_id: Optional[str] = None,
    user_id: Optional[str] = None,
    user_name: Optional[str] = None,
    channel: Optional[str] = None,
    working_dir: Optional[str] = None,
    default_shell: Optional[str] = None,
    project_dir: Optional[str] = None,
    active_model_name: Optional[str] = None,
    agent_id: Optional[str] = None,
) -> str:
    """
    Build environment context with current request context prepended.

    Args:
        session_id: Current session ID
        user_id: Current user ID
        user_name: Optional human-readable sender name (e.g. IM nickname).
            Only rendered when provided by the channel via channel_meta.
        channel: Current channel name
        working_dir: Working directory path
        default_shell: Shell executable used by execute_shell_command.
            When provided, included in the context so the LLM can
            generate syntax appropriate for that shell.
        project_dir: When set, the agent's "Working
            directory" line is replaced with an explicit
            "Project directory" + "Agent workspace (internal)" pair
            so the LLM stops treating the workspace as home.
        active_model_name: Current active model name for runtime
            identity (e.g. "qwen-max", "gpt-4o").
        agent_id: Current agent identifier.

    Returns:
        Formatted environment context string
    """
    parts = []

    # Runtime identity
    powered = f", powered by {active_model_name}" if active_model_name else ""
    parts.append(
        f"- About: You are a personal AI assistant{powered}. "
        f"You operate in QwenPaw, an open-source agent "
        f"framework built by AgentScope team from Qwen lab.",
    )
    parts.append(
        "- GitHub: https://github.com/agentscope-ai/QwenPaw",
    )
    parts.append(
        "- Docs: https://qwenpaw.agentscope.io/",
    )
    parts.append(
        f"- OS: {platform.system()} {platform.release()} "
        f"({platform.machine()})",
    )

    if default_shell:
        parts.append(f"- Default Shell: {default_shell}")

    if project_dir:
        parts.append(
            f"- Project directory (relative files and commands resolve "
            f"here): {project_dir}",
        )
        if working_dir is not None and str(working_dir) != str(project_dir):
            parts.append(
                f"- Agent workspace (internal — do NOT touch unless "
                f"the user explicitly asks): {working_dir}",
            )
    elif working_dir is not None:
        parts.append(f"- Working directory: {working_dir}")

    if agent_id:
        parts.append(
            f"- Agent Identity: Your agent id is "
            f"{json.dumps(str(agent_id))}. "
            f"This is your unique identifier in the multi-agent system.",
        )

    # Keep request-specific values after the reusable environment prefix.
    if channel is not None:
        parts.append(f"- Channel: {channel}")
    if user_name:
        parts.append(f"- User Name: {user_name}")
    if user_id is not None:
        parts.append(f"- User ID: {user_id}")
    if session_id is not None:
        parts.append(f"- Session ID: {session_id}")

    user_tz = load_config().user_timezone or "UTC"
    try:
        now = datetime.now(ZoneInfo(user_tz))
    except (ZoneInfoNotFoundError, KeyError):
        logger.warning("Invalid timezone %r, falling back to UTC", user_tz)
        now = datetime.now(timezone.utc)
        user_tz = "UTC"
    parts.append(
        f"- Current date: {now.strftime('%Y-%m-%d')} "
        f"{user_tz} ({now.strftime('%A')})",
    )

    return (
        "====================\n" + "\n".join(parts) + "\n===================="
    )


def _is_local_file_url(url: str) -> bool:
    """True if url is a local file reference (file:// or absolute path)."""
    if not url or not isinstance(url, str):
        return False
    s = url.strip()
    if not s:
        return False
    lower = s.lower()

    # Check for remote URLs
    if lower.startswith(("http://", "https://", "data:")):
        return False

    # Check for local file patterns: file://, Unix paths, or Windows drives
    return (
        lower.startswith("file:")
        or (s.startswith("/") and not s.startswith("//"))
        or (len(s) >= 2 and s[1] == ":" and s[0].isalpha())
    )


def _abspath_from_url(url: str) -> str:
    """Extract absolute path from file:// URL.

    Percent-decodes the path so non-ASCII filenames resolve correctly.
    """
    s = url.strip()
    if s.lower().startswith("file:"):
        parsed = urlparse(s)
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            if len(parsed.netloc) == 2 and parsed.netloc[1] == ":":
                s = f"{parsed.netloc}{parsed.path}"
            else:
                s = f"//{parsed.netloc}{parsed.path}"
        else:
            s = parsed.path
    s = unquote(s)
    if re.match(r"^/[A-Za-z]:[/\\]", s):
        return s[1:]
    return s


def _resolve_content_url(url: str) -> str:
    """If url is local, return filename only; frontend builds URL."""
    if not isinstance(url, str):
        return url
    if not _is_local_file_url(url):
        return url
    return _abspath_from_url(url)


# pylint: disable=too-many-branches,too-many-statements, too-many-nested-blocks
def _build_media_message_from_block(
    block: dict,
    role: str,
    metadata: dict,
) -> Message:
    output = block.get("output")
    media_message = None
    if isinstance(output, list):

        def _resolve_media_type(item):
            if not isinstance(item, dict):
                return None
            t = item.get("type")
            if t in ("image", "audio", "video", "file"):
                return t
            if t == "data":
                src = item.get("source") or {}
                mt = src.get("media_type", "") if isinstance(src, dict) else ""
                for prefix in ("image", "audio", "video"):
                    if mt.startswith(f"{prefix}/"):
                        return prefix
                return "file"
            return None

        media_items = [
            item for item in output if _resolve_media_type(item) is not None
        ]
        if media_items:
            media_message = Message(
                type=MessageType.MESSAGE,
                role=role,
            )
            media_message.metadata = metadata

            for item in media_items:
                itype = _resolve_media_type(item)

                if itype == "image":
                    kwargs = {}
                    source = item.get("source")
                    if (
                        isinstance(source, dict)
                        and source.get("type") == "url"
                    ):
                        kwargs["image_url"] = _resolve_content_url(
                            source.get("url", ""),
                        )
                    elif (
                        isinstance(source, dict)
                        and source.get("type") == "base64"
                    ):
                        media_type = source.get(
                            "media_type",
                            "image/jpeg",
                        )
                        base64_data = source.get("data", "")
                        kwargs[
                            "image_url"
                        ] = f"data:{media_type};base64,{base64_data}"
                    media_message.add_content(
                        new_content=ImageContent(
                            delta=False,
                            index=None,
                            **kwargs,
                        ),
                    )

                elif itype == "audio":
                    kwargs = {}
                    source = item.get("source")
                    if (
                        isinstance(source, dict)
                        and source.get("type") == "url"
                    ):
                        url = _resolve_content_url(
                            source.get("url", ""),
                        )
                        kwargs["data"] = url
                        try:
                            kwargs["format"] = urlparse(
                                url,
                            ).path.split(
                                ".",
                            )[-1]
                        except (
                            AttributeError,
                            IndexError,
                            ValueError,
                        ):
                            kwargs["format"] = None
                    elif (
                        isinstance(source, dict)
                        and source.get("type") == "base64"
                    ):
                        media_type = source.get("media_type")
                        base64_data = source.get("data", "")
                        kwargs[
                            "data"
                        ] = f"data:{media_type};base64,{base64_data}"
                        kwargs["format"] = media_type
                    media_message.add_content(
                        new_content=AudioContent(
                            delta=False,
                            index=None,
                            **kwargs,
                        ),
                    )

                elif itype == "video":
                    kwargs = {}
                    source = item.get("source")
                    if (
                        isinstance(source, dict)
                        and source.get("type") == "url"
                    ):
                        kwargs["video_url"] = _resolve_content_url(
                            source.get("url", ""),
                        )
                    elif (
                        isinstance(source, dict)
                        and source.get("type") == "base64"
                    ):
                        media_type = source.get(
                            "media_type",
                            "video/mp4",
                        )
                        base64_data = source.get("data", "")
                        kwargs[
                            "video_url"
                        ] = f"data:{media_type};base64,{base64_data}"
                    media_message.add_content(
                        new_content=VideoContent(
                            delta=False,
                            index=None,
                            **kwargs,
                        ),
                    )

                elif itype == "file":
                    kwargs = {"filename": item.get("filename", "")}
                    source = item.get("source")
                    if (
                        isinstance(source, dict)
                        and source.get("type") == "url"
                    ):
                        kwargs["file_url"] = _resolve_content_url(
                            source.get("url", ""),
                        )
                    elif (
                        isinstance(source, dict)
                        and source.get("type") == "base64"
                    ):
                        media_type = source.get(
                            "media_type",
                            "application/octet-stream",
                        )
                        base64_data = source.get("data", "")
                        kwargs[
                            "file_url"
                        ] = f"data:{media_type};base64,{base64_data}"
                    elif isinstance(source, str):
                        kwargs["file_url"] = _resolve_content_url(
                            source,
                        )
                    media_message.add_content(
                        new_content=FileContent(
                            delta=False,
                            index=None,
                            **kwargs,
                        ),
                    )
    return media_message


# Matches the trailing <skill> block appended to a user message by
# slash-command skill expansion
# (runtime.builtin_commands._skill_fallback_handler).
_INJECTED_SKILL_BLOCK_RE = re.compile(
    r"\s*<skill\b[^>]*>.*</skill>\s*$",
    re.DOTALL,
)


def strip_injected_skill_block(text: str, role: str) -> str:
    """Hide the system-injected <skill> block from display.

    Slash-command skill expansion keeps the user's typed text at the
    head of the message and appends the skill body in a trailing
    <skill> block. The block is model-facing context; transcripts
    should show only what the user typed.
    """
    if role != "user" or "<skill" not in text:
        return text
    return _INJECTED_SKILL_BLOCK_RE.sub("", text)


def clean_display_text(text: str, role: str) -> str:
    """Hide assistant headlines and user skill expansions.

    Each cleanup is limited to the role that owns the injected content.
    """
    if role == "assistant":
        text = strip_headline(text) or ""
    return strip_injected_skill_block(text, role)


def _original_user_message(msg: Msg, metadata: dict) -> Message | None:
    """Restore attachment input without exposing model-only file hints."""
    if msg.role != "user" or not isinstance(msg.metadata, dict):
        return None
    content = msg.metadata.get(QWENPAW_USER_CONTENT_KEY)
    if not isinstance(content, list) or not content:
        return None
    try:
        message = Message(
            type=MessageType.MESSAGE,
            role=msg.role,
            content=content,
            metadata=metadata,
        ).completed()
    except ValidationError:
        logger.debug("Invalid original user content for message %s", msg.id)
        return None
    if not all(
        isinstance(getattr(part, "type", None), ContentType)
        for part in message.content
    ):
        return None
    message.content = [
        part
        for part in message.content
        if not (isinstance(part, TextContent) and not part.text)
    ]
    return message


# pylint: disable=too-many-branches,too-many-statements, too-many-nested-blocks
def agentscope_msg_to_message(
    messages: Union[Msg, List[Msg]],
    truncate_oversized_outputs: bool = False,
) -> List[Message]:
    """
    Convert AgentScope Msg(s) into one or more runtime Message objects.

    Args:
        messages: AgentScope message(s) from streaming.
        truncate_oversized_outputs: When True, cap oversized
            ``tool_result`` outputs (files/screenshots persisted as
            base64) so served chat-history responses stay small enough
            to transfer within the console's fixed 30 s request timeout
            on slow links. Defaults to False to keep all other callers
            byte-for-byte unchanged.

    Returns:
        List[Message]: One or more constructed runtime Message objects.
    """
    if isinstance(messages, Msg):
        msgs = [messages]
    elif isinstance(messages, list):
        msgs = messages
    else:
        raise AgentRuntimeErrorException(
            code="INVALID_MESSAGE_TYPE",
            message=(
                f"Expected Msg or list[Msg], got {type(messages).__name__}"
            ),
        )

    results: List[Message] = []

    user_tz_name = load_config().user_timezone or "UTC"
    try:
        user_tz = ZoneInfo(user_tz_name)
    except (ZoneInfoNotFoundError, KeyError):
        user_tz = timezone.utc

    for msg in msgs:
        if msg.role == "assistant" and (msg.metadata or {}).get(
            "internal_result_id"
        ):
            # Model-only observation. Its ordinary Agent answer is the visible
            # result; never display protocol notifications as a second answer.
            continue
        if _is_scroll_memory_placeholder(msg):
            continue
        if _is_timeline_hidden_user_message(msg):
            continue
        role = msg.role or "assistant"

        ts_value = msg.timestamp
        if ts_value:
            ts_value = _normalize_msg_timestamp(ts_value, user_tz)

        # ``finished_at`` marks when the reply actually completed (stamped
        # on REPLY_END by the runtime executor).  ``timestamp`` is the
        # created_at alias — the first-segment save time — which can be
        # far earlier for turns with long tool calls.  Expose both so the
        # frontend can display the true completion time; ``finished_at``
        # stays None for messages that never received a stamp (e.g. legacy
        # sessions), letting consumers fall back to ``timestamp``.
        finished_value = getattr(msg, "finished_at", None)
        if finished_value:
            finished_value = _normalize_msg_timestamp(finished_value, user_tz)

        metadata = {
            "original_id": msg.id,
            "original_name": msg.name,
            "metadata": {
                key: value
                for key, value in (msg.metadata or {}).items()
                if key != QWENPAW_USER_CONTENT_KEY
            },
            "timestamp": ts_value,
            "finished_at": finished_value or None,
        }

        original_message = _original_user_message(msg, metadata)
        if original_message is not None:
            results.append(original_message)
            continue

        termination = (msg.metadata or {}).get("request_termination")
        if role == "assistant" and isinstance(termination, dict):
            text = {
                "cancelled": "已取消尚未完成的请求；已执行的操作不会回滚。",
                "failed": "请求执行失败，已停止；已执行的操作不会回滚。",
            }.get(termination.get("status"))
            if text:
                message = Message(
                    id=f"{msg.id}:0",
                    type=MessageType.MESSAGE,
                    role=role,
                )
                message.metadata = metadata
                message.add_content(new_content=TextContent(text=text))
                results.append(message.completed())
            continue

        if isinstance(msg.content, str):
            message = Message(
                id=f"{msg.id}:0",
                type=MessageType.MESSAGE,
                role=role,
            )
            message.metadata = metadata
            text_content = TextContent(
                delta=False,
                index=None,
                text=clean_display_text(msg.content, role),
            )
            message.add_content(new_content=text_content)
            results.append(message)
            continue

        current_message = None
        current_type = None

        for block_index, block in enumerate(msg.content):
            raw_block_metadata = reply_block_metadata(msg, block)
            # Normalize pydantic block models to dict so the rest of
            # this conversion (which uses .get) handles both shapes.
            block_has_explicit_timestamp = isinstance(block, dict) and (
                "created_at" in block
            )
            if hasattr(block, "model_dump"):
                block_has_explicit_timestamp = "created_at" in getattr(
                    block,
                    "model_fields_set",
                    set(),
                )
                block = block.model_dump()
            if not isinstance(block, dict):
                continue
            block_metadata = metadata
            if raw_block_metadata:
                message_metadata = (
                    metadata.get("metadata")
                    if isinstance(metadata.get("metadata"), dict)
                    else {}
                )
                block_metadata = {
                    **metadata,
                    "metadata": {
                        **message_metadata,
                        **raw_block_metadata,
                    },
                }
            block_timestamp = (
                block.get("created_at")
                if block_has_explicit_timestamp
                else None
            )
            if block_timestamp:
                block_metadata = {
                    **block_metadata,
                    "timestamp": _normalize_msg_timestamp(
                        str(block_timestamp),
                        user_tz,
                    ),
                }
            btype = block.get("type", "text")
            block_message_id = (
                f"{msg.id}:{btype}:{block.get('id') or block_index}"
            )
            if role in {"assistant", "tool"} and block.get("id"):
                owner = block_metadata.get("metadata") or {}
                block_message_id = reply_item_id(
                    btype, block["id"], str(owner.get("run_id") or "")
                )
            distinct_assistant_block = (
                role == "assistant"
                and bool(block.get("id"))
                and current_message is not None
                and current_message.id != block_message_id
            )

            # DataBlock (2.0): map type="data" to concrete media type
            if btype == "data":
                source = block.get("source") or {}
                mt = (
                    source.get("media_type", "")
                    if isinstance(source, dict)
                    else ""
                )
                if mt.startswith("image/"):
                    btype = "image"
                elif mt.startswith("audio/"):
                    btype = "audio"
                elif mt.startswith("video/"):
                    btype = "video"
                else:
                    btype = "file"

            if btype == "text":
                if (
                    distinct_assistant_block
                    or current_type != MessageType.MESSAGE
                    or (
                        current_message is not None
                        and current_message.metadata != block_metadata
                    )
                ):
                    if current_message:
                        results.append(current_message.completed())
                    current_message = Message(
                        id=block_message_id,
                        type=MessageType.MESSAGE,
                        role=role,
                    )
                    current_message.metadata = block_metadata
                    current_type = MessageType.MESSAGE

                text_content = TextContent(
                    delta=False,
                    index=None,
                    text=clean_display_text(
                        block.get("text", ""),
                        role,
                    ),
                )
                current_message.add_content(new_content=text_content)

            elif btype == "hint":
                # Hint blocks are runtime/model-facing state (for example,
                # current-time reminders). They belong in the agent context,
                # but never in a user-visible transcript restored by either
                # the console chat UI or a PawApp.
                continue

            elif btype == "thinking":
                # The stream emits one item per reasoning block, including
                # adjacent blocks in the same persisted assistant Msg.
                if current_message:
                    results.append(current_message.completed())
                current_message = Message(
                    id=block_message_id,
                    type=MessageType.REASONING,
                    role=role,
                )
                current_message.metadata = block_metadata
                current_type = MessageType.REASONING

                text_content = TextContent(
                    delta=False,
                    index=None,
                    text=block.get("thinking", ""),
                )
                current_message.add_content(new_content=text_content)

            elif btype in ("tool_use", "tool_call"):
                if current_message:
                    results.append(current_message.completed())

                current_message = Message(
                    id=block_message_id,
                    type=MessageType.PLUGIN_CALL,
                    role=role,
                )
                current_message.metadata = block_metadata
                current_type = MessageType.PLUGIN_CALL

                if isinstance(block.get("input"), (dict, list)):
                    arguments = json.dumps(
                        block.get("input"),
                        ensure_ascii=False,
                    )
                else:
                    arguments = block.get("input")

                call_data = FunctionCall(
                    call_id=block.get("id"),
                    name=block.get("name"),
                    arguments=arguments,
                ).model_dump()

                data_content = DataContent(
                    delta=False,
                    index=None,
                    data=call_data,
                )
                current_message.add_content(new_content=data_content)

            elif btype == "tool_result":
                if current_message:
                    results.append(current_message.completed())

                current_message = Message(
                    id=block_message_id,
                    type=MessageType.PLUGIN_CALL_OUTPUT,
                    role=role,
                )
                current_message.metadata = block_metadata
                current_type = MessageType.PLUGIN_CALL_OUTPUT

                output = block.get("output")
                if truncate_oversized_outputs:
                    output = _cap_tool_output(
                        output,
                        _MAX_TOOL_OUTPUT_CHARS,
                    )
                if isinstance(output, (dict, list)):
                    output = json.dumps(output, ensure_ascii=False)

                output_data = FunctionCallOutput(
                    call_id=block.get("id"),
                    name=block.get("name"),
                    output=output,
                ).model_dump(exclude_none=True)

                tool_state = block.get("state")
                if hasattr(tool_state, "value"):
                    tool_state = tool_state.value
                if tool_state is not None:
                    output_data["state"] = tool_state

                data_content = DataContent(
                    delta=False,
                    index=None,
                    data=output_data,
                )
                current_message.add_content(new_content=data_content)

            elif btype == "image":
                if (
                    distinct_assistant_block
                    or current_type != MessageType.MESSAGE
                    or (
                        current_message is not None
                        and current_message.metadata != block_metadata
                    )
                ):
                    if current_message:
                        results.append(current_message.completed())
                    current_message = Message(
                        id=block_message_id,
                        type=MessageType.MESSAGE,
                        role=role,
                    )
                    current_message.metadata = block_metadata
                    current_type = MessageType.MESSAGE

                kwargs = {}
                if (
                    isinstance(block.get("source"), dict)
                    and block.get("source", {}).get("type") == "url"
                ):
                    url = block.get("source", {}).get("url")
                    url = _resolve_content_url(url)
                    kwargs["image_url"] = url

                elif (
                    isinstance(block.get("source"), dict)
                    and block.get("source").get("type") == "base64"
                ):
                    media_type = block.get("source", {}).get(
                        "media_type",
                        "image/jpeg",
                    )
                    base64_data = block.get("source", {}).get("data", "")
                    url = f"data:{media_type};base64,{base64_data}"
                    kwargs["image_url"] = url

                image_content = ImageContent(
                    delta=False,
                    index=None,
                    **kwargs,
                )
                current_message.add_content(new_content=image_content)

            elif btype == "audio":
                if (
                    distinct_assistant_block
                    or current_type != MessageType.MESSAGE
                    or (
                        current_message is not None
                        and current_message.metadata != block_metadata
                    )
                ):
                    if current_message:
                        results.append(current_message.completed())
                    current_message = Message(
                        id=block_message_id,
                        type=MessageType.MESSAGE,
                        role=role,
                    )
                    current_message.metadata = block_metadata
                    current_type = MessageType.MESSAGE

                kwargs = {}
                if (
                    isinstance(block.get("source"), dict)
                    and block.get("source", {}).get("type") == "url"
                ):
                    url = block.get("source", {}).get("url")
                    url = _resolve_content_url(url)
                    kwargs["data"] = url
                    try:
                        kwargs["format"] = urlparse(url).path.split(".")[-1]
                    except (AttributeError, IndexError, ValueError):
                        kwargs["format"] = None

                elif (
                    isinstance(block.get("source"), dict)
                    and block.get("source").get("type") == "base64"
                ):
                    media_type = block.get("source", {}).get("media_type")
                    base64_data = block.get("source", {}).get("data", "")
                    url = f"data:{media_type};base64,{base64_data}"
                    kwargs["data"] = url
                    kwargs["format"] = media_type

                audio_content = AudioContent(
                    delta=False,
                    index=None,
                    **kwargs,
                )
                current_message.add_content(new_content=audio_content)

            elif btype == "video":
                if (
                    distinct_assistant_block
                    or current_type != MessageType.MESSAGE
                    or (
                        current_message is not None
                        and current_message.metadata != block_metadata
                    )
                ):
                    if current_message:
                        results.append(current_message.completed())
                    current_message = Message(
                        id=block_message_id,
                        type=MessageType.MESSAGE,
                        role=role,
                    )
                    current_message.metadata = block_metadata
                    current_type = MessageType.MESSAGE

                kwargs = {}
                if (
                    isinstance(block.get("source"), dict)
                    and block.get("source", {}).get("type") == "url"
                ):
                    url = block.get("source", {}).get("url")
                    url = _resolve_content_url(url)
                    kwargs["video_url"] = url

                elif (
                    isinstance(block.get("source"), dict)
                    and block.get("source").get("type") == "base64"
                ):
                    media_type = block.get("source", {}).get(
                        "media_type",
                        "video/mp4",
                    )
                    base64_data = block.get("source", {}).get("data", "")
                    url = f"data:{media_type};base64,{base64_data}"
                    kwargs["video_url"] = url

                video_content = VideoContent(
                    delta=False,
                    index=None,
                    **kwargs,
                )
                current_message.add_content(new_content=video_content)

            elif btype == "file":
                if (
                    distinct_assistant_block
                    or current_type != MessageType.MESSAGE
                    or (
                        current_message is not None
                        and current_message.metadata != block_metadata
                    )
                ):
                    if current_message:
                        results.append(current_message.completed())
                    current_message = Message(
                        id=block_message_id,
                        type=MessageType.MESSAGE,
                        role=role,
                    )
                    current_message.metadata = block_metadata
                    current_type = MessageType.MESSAGE

                kwargs = {
                    "filename": block.get("filename") or block.get("name"),
                }
                if (
                    isinstance(block.get("source"), dict)
                    and block.get("source", {}).get("type") == "url"
                ):
                    url = block.get("source", {}).get("url")
                    url = _resolve_content_url(url)
                    kwargs["file_url"] = url

                elif (
                    isinstance(block.get("source"), dict)
                    and block.get("source").get("type") == "base64"
                ):
                    media_type = block.get("source", {}).get(
                        "media_type",
                        "application/octet-stream",
                    )
                    base64_data = block.get("source", {}).get("data", "")
                    url = f"data:{media_type};base64,{base64_data}"
                    kwargs["file_url"] = url
                elif isinstance(block.get("source"), str):
                    url = _resolve_content_url(block.get("source", ""))
                    kwargs["file_url"] = url

                file_content = FileContent(
                    delta=False,
                    index=None,
                    **kwargs,
                )
                current_message.add_content(new_content=file_content)

            else:
                if (
                    distinct_assistant_block
                    or current_type != MessageType.MESSAGE
                    or (
                        current_message is not None
                        and current_message.metadata != block_metadata
                    )
                ):
                    if current_message:
                        results.append(current_message.completed())
                    current_message = Message(
                        id=block_message_id,
                        type=MessageType.MESSAGE,
                        role=role,
                    )
                    current_message.metadata = block_metadata
                    current_type = MessageType.MESSAGE

                text_content = TextContent(
                    delta=False,
                    index=None,
                    text=str(block),
                )
                current_message.add_content(new_content=text_content)

        if current_message:
            results.append(current_message.completed())

    return results
