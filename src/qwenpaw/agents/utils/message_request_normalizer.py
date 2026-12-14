# -*- coding: utf-8 -*-
"""Normalization helpers for provider chat payloads.

The persisted session history remains AgentScope ``Msg`` objects. For
provider requests we build a normalized copy before formatting so
request-time repair and multimodal downgrade logic does not mutate the
stored conversation state.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from copy import deepcopy
from typing import Any

from agentscope.message import Msg, TextBlock

from ...constant import (
    MEDIA_UNSUPPORTED_PLACEHOLDER,
    QWENPAW_MESSAGE_TAG_KEY,
    SCROLL_MEMORY_MESSAGE_TAG,
    SYNTHETIC_USER_MESSAGE_TAGS,
)
from ...providers.capping_formatter import (
    MAX_IMAGE_SIDE,
    MAX_INLINE_MEDIA_BYTES,
)
from .image_resize import downscale_oversized_images_async
from .tool_message_utils import _sanitize_tool_messages

logger = logging.getLogger(__name__)

# Block types stripped from copied messages during request-time
# normalization when the target model cannot accept them.  ``file`` is
# included so the OpenAI/Anthropic strip path matches the
# model-rejection fallback in QwenPawAgent.  Note:
# ``model_factory._fixup_media_list`` converts ``file`` blocks to text
# placeholders rather than stripping them — that path preserves
# user-facing history; this one prepares retryable requests.
_MEDIA_BLOCK_TYPES = {"image", "audio", "video", "file"}
_MEDIA_MIME_PREFIXES = ("image/", "audio/", "video/")
_DOCUMENT_MIME_TYPES = frozenset({"application/pdf"})

# Fields that are provider-specific and should not leak across families.
# Gemini: extra_content carries thought_signature.
# AgentScope internal: raw_input is a stream-parsing artefact.
_PROVIDER_ONLY_TOOL_USE_FIELDS = frozenset({"extra_content", "raw_input"})

# The subset that is preserved when the target is its native family.
_GEMINI_NATIVE_FIELDS = frozenset({"extra_content"})

_OMITTED_MEDIA_IDS = "qwenpaw_omitted_media_ids"

# Why the media was left out, recorded beside the ids so the placeholder the
# model reads can name the actual limit instead of guessing "body size".
_OMITTED_MEDIA_REASON = "qwenpaw_omitted_media_reason"

# The success text ``view_media`` appends next to the media it returns. When
# the media is stripped the line stays behind and still tells the model the
# file arrived, which is the misreading reported in #8629. Only the tool that
# produced the media owns that line, and only for its own modality: a
# third-party tool can return ``Image loaded: scan.png; OCR result: 42`` and
# that text has to survive. The multimodal fallback hint says the model cannot
# receive the file, so it must also survive.
_MEDIA_TOOL_ANNOUNCEMENTS = {
    "view_image": (
        re.compile(r"Image loaded(?:: .+| from remote source\.)"),
        "image",
    ),
    "view_video": (
        re.compile(r"Video loaded(?:: .+| from URL: .+)"),
        "video",
    ),
    "view_audio": (
        re.compile(r"Audio loaded in native mode: .+"),
        "audio",
    ),
}


def _get(value: Any, key: str, default: Any = None) -> Any:
    return (
        value.get(key, default)
        if isinstance(value, dict)
        else getattr(value, key, default)
    )


def _omitted_ids(msg: Msg) -> set[str]:
    metadata = getattr(msg, "metadata", None)
    value = (
        metadata.get(_OMITTED_MEDIA_IDS) if isinstance(metadata, dict) else []
    )
    return (
        {item for item in value if isinstance(item, str) and item}
        if isinstance(value, list)
        else set()
    )


def _omitted_reason(msg: Msg) -> str | None:
    """The recorded reason the media on this message was left out, if any."""
    metadata = getattr(msg, "metadata", None)
    value = (
        metadata.get(_OMITTED_MEDIA_REASON)
        if isinstance(metadata, dict)
        else None
    )
    return value if isinstance(value, str) and value else None


def _media_block_lists(msg: Msg) -> Iterator[list[Any]]:
    """Yield top-level and nested media-bearing block lists."""
    content = _get(msg, "content")
    if not isinstance(content, list):
        return
    yield content
    for block in content:
        block_type = _get(block, "type")
        field = {"tool_result": "output", "hint": "hint"}.get(block_type)
        nested = _get(block, field) if field else None
        if isinstance(nested, list):
            yield nested


def _historical_media(msgs: list[Msg]) -> Iterator[tuple[Msg, Any]]:
    """Yield eligible media before the latest real user turn, oldest first."""
    boundary = 0
    for index, msg in enumerate(msgs):
        metadata = getattr(msg, "metadata", None)
        tag = (
            metadata.get(QWENPAW_MESSAGE_TAG_KEY)
            if isinstance(metadata, dict)
            else None
        )
        if (
            msg.role == "user"
            and (
                not isinstance(tag, str)
                or tag not in SYNTHETIC_USER_MESSAGE_TAGS
            )
            and tag != SCROLL_MEMORY_MESSAGE_TAG
        ):
            boundary = index
    for msg in msgs[:boundary]:
        if not isinstance(getattr(msg, "metadata", None), dict):
            continue
        omitted = _omitted_ids(msg)
        for blocks in _media_block_lists(msg):
            for block in blocks:
                block_id = _get(block, "id")
                if (
                    _is_media_block(block)
                    and isinstance(block_id, str)
                    and block_id
                    and block_id not in omitted
                ):
                    omitted.add(block_id)
                    yield msg, block


def mark_media_omitted_after_overflow(
    msgs: list[Msg],
    reason: str | None = None,
) -> int:
    """Mark historical omissions in memory while retaining original media.

    Keep original assets and the active turn. Only mark historical media
    after the provider has rejected the request body size. The next session
    state save serializes these markers; this function does not write to
    disk or update history.db.

    ``reason`` records the limit the provider actually named, so the
    placeholder the model later reads can repeat it. Without it the
    placeholder fell back to "body size limit" even when the refusal was about
    image dimensions or total pixels.
    """
    count = 0
    for msg, block in _historical_media(msgs):
        block_id = _get(block, "id")
        metadata = msg.metadata
        metadata[_OMITTED_MEDIA_IDS] = sorted(
            _omitted_ids(msg) | {block_id},
        )
        if reason:
            metadata[_OMITTED_MEDIA_REASON] = reason
        count += 1
    return count


def _media_type_of(block: Any) -> str:
    """The media type a block declares, falling back to its block type."""
    source = _get(block, "source")
    return _get(source, "media_type") or _get(block, "type", "media")


def _media_reference_of(block: Any) -> str | None:
    """A printable name for the media, or ``None`` when it has no usable one."""
    source = _get(block, "source")
    reference = (
        _get(source, "path")
        or _get(source, "url")
        or _get(source, "name")
        or _get(block, "name")
    )
    if not isinstance(reference, str) or reference.startswith("data:"):
        return None
    return reference


def _media_placeholder(block: Any, reason: str | None = None) -> str:
    """Text standing in for media the request does not carry.

    ``reason`` names the limit the provider actually refused. It is optional
    because the body-size case predates the others; without it the placeholder
    keeps the original wording.
    """
    return _media_placeholder_text(
        _media_type_of(block),
        _media_reference_of(block),
        reason,
    )


def _media_placeholder_text(
    media_type: str,
    reference: str | None,
    reason: str | None = None,
) -> str:
    """Render the placeholder, naming whichever limit caused the omission."""
    suffix = f": {reference}" if reference else ""
    limit = reason or "body size limit"
    return f"[{media_type} omitted ({limit}){suffix}]"


def _media_loaded_announcement_kind(
    tool_name: Any,
    item: Any,
) -> str | None:
    """Return the modality of ``view_media``'s success line, if this is one.

    ``view_image`` and friends return ``[media, TextBlock("Image loaded: ...")]``.
    Stripping the media leaves the line announcing a file the model is not
    receiving, so the strip pass has to swap it rather than keep it.

    The owning tool is part of the identity: a third-party tool can return an
    image and text such as ``Image loaded: scan.png; OCR result: 42``. Matching
    the text alone still deleted that result from the three paths that clean
    tool results. Only the tool that emits the success line may have it
    replaced.
    """
    entry = _MEDIA_TOOL_ANNOUNCEMENTS.get(tool_name)
    if entry is None:
        return None
    pattern, kind = entry
    text = _get(item, "text")
    if not isinstance(text, str):
        return None
    if pattern.fullmatch(text.strip()) is None:
        return None
    return kind


def _replace_omitted_media(
    blocks: list[Any],
    omitted: set[str],
    reason: str | None,
) -> set[str]:
    """Swap recorded-omitted media blocks for text; return their modalities."""
    kinds: set[str] = set()
    for index, block in enumerate(blocks):
        block_id = _get(block, "id")
        if not (
            _is_media_block(block)
            and isinstance(block_id, str)
            and block_id in omitted
        ):
            continue
        if _is_audio_block(block):
            kinds.add("audio")
        elif _is_video_block(block):
            kinds.add("video")
        elif not _is_document_block(block):
            kinds.add("image")
        blocks[index] = TextBlock(
            id=block_id,
            text=_media_placeholder(block, reason),
        )
    return kinds


def _omit_rejected_media(msgs: list[Msg]) -> None:
    """Replace rejected media only in request copies, before merging."""
    for msg in msgs:
        omitted = _omitted_ids(msg)
        if not omitted:
            continue
        reason = _omitted_reason(msg)
        content = _get(msg, "content")
        if not isinstance(content, list):
            continue
        # The message itself may carry user media. Replace it, but do not
        # touch text: a user's own sentence can look like a status line.
        _replace_omitted_media(content, omitted, reason)
        for block in content:
            block_type = _get(block, "type")
            if block_type not in ("tool_result", "hint"):
                continue
            nested = _get(
                block,
                "output" if block_type == "tool_result" else "hint",
            )
            if not isinstance(nested, list):
                continue
            replaced_kinds = _replace_omitted_media(
                nested,
                omitted,
                reason,
            )
            if not replaced_kinds or block_type != "tool_result":
                continue
            # The success line beside the media still says the model received
            # a file this request does not carry. Drop only the line that
            # belongs to the removed modality and to the tool that emitted it:
            # another media block in the same result (and its own success
            # line) is still being sent.
            tool_name = _get(block, "name")
            nested[:] = [
                item
                for item in nested
                if _media_loaded_announcement_kind(tool_name, item)
                not in replaced_kinds
            ]


def _clean_provider_specific_fields(
    msgs: list[Msg],
    target_family: str,
) -> None:
    """Remove provider-specific fields that may leak from a previous provider.

    Operates **in-place** on already-cloned messages so the stored
    conversation history is never mutated.

    Current rules
    ~~~~~~~~~~~~~
    * ``extra_content`` – Gemini-specific (``thought_signature``).
      Kept only when *target_family* is ``"gemini"``.
    * ``raw_input`` – AgentScope stream-parsing artefact.
      Stripped unconditionally; some providers reject unknown fields.
    """
    preserve = (
        _GEMINI_NATIVE_FIELDS if target_family == "gemini" else frozenset()
    )
    strip_fields = _PROVIDER_ONLY_TOOL_USE_FIELDS - preserve

    if not strip_fields:
        return

    for msg in msgs:
        if not isinstance(msg.content, list):
            continue
        for block in msg.content:
            btype = (
                block.get("type")
                if isinstance(block, dict)
                else getattr(block, "type", None)
            )
            if btype not in ("tool_use", "tool_call"):
                continue
            for field in strip_fields:
                if isinstance(block, dict):
                    block.pop(field, None)
                elif hasattr(block, field):
                    try:
                        delattr(block, field)
                    except (AttributeError, ValueError):
                        pass


def _strip_unsigned_thinking_for_anthropic(msgs: list[Msg]) -> None:
    """Drop thinking blocks that lack a non-empty ``signature``.

    Anthropic requires ``thinking.signature`` on every thinking block in the
    request. Blocks carried over from other providers (OpenAI/Qwen reasoning,
    Gemini thoughts, etc.) have no signature and would 400 the request. Native
    Claude thinking blocks always carry one, so they survive untouched.
    """
    for msg in msgs:
        if not isinstance(msg.content, list):
            continue

        def _is_unsigned_thinking(block: Any) -> bool:
            btype = (
                block.get("type")
                if isinstance(block, dict)
                else getattr(block, "type", None)
            )
            if btype != "thinking":
                return False
            sig = (
                block.get("signature")
                if isinstance(block, dict)
                else getattr(block, "signature", None)
            )
            return not sig

        msg.content = [b for b in msg.content if not _is_unsigned_thinking(b)]


# Content block types the AgentScope ``Msg`` validator accepts per role. A
# message can carry a block its role cannot express when it bypassed validation
# — a legacy row restored into the context, a third-party middleware, or an
# in-place content append (#9257) — so the request copy is repaired below
# rather than raising ``ValidationError`` on every request.
_ROLE_CONTENT_BLOCK_TYPES = {
    "user": frozenset({"text", "data"}),
    "system": frozenset({"text"}),
}

# Blocks whose payload is the model-facing content a role-limited message can
# still carry. A hint and a tool result both hold ``str`` or a list of text /
# data blocks, which is exactly what unfolding them needs.
_UNFOLDABLE_BLOCK_FIELDS = {"hint": "hint", "tool_result": "output"}


def _unfold_role_rejected_block(
    block: Any,
    allowed: frozenset[str],
) -> list[Any]:
    """Return the blocks *block* can contribute to a role-limited message."""
    field = _UNFOLDABLE_BLOCK_FIELDS.get(_get(block, "type"))
    if field is None:
        return []
    value = _get(block, field)
    if isinstance(value, str):
        return [{"type": "text", "text": value}] if value else []
    if not isinstance(value, list):
        return []
    return [item for item in value if _get(item, "type") in allowed]


def _repair_role_content(
    payload: dict[str, Any],
    role: str,
    msg_id: str,
) -> None:
    """Make a cloned message's content valid for its role.

    ``user`` messages may only carry text/data blocks and ``system`` messages
    only text. A message that bypassed validation — the cap-cutoff hint left
    in a persisted user message (#9257), a legacy row, a third-party
    middleware — made every later request raise ``ValidationError`` before it
    reached any provider. A hint/tool result is unfolded into that content; a
    block the role cannot express is dropped. Only the request copy is
    repaired: stored history keeps its own shape.
    """
    allowed = _ROLE_CONTENT_BLOCK_TYPES.get(role)
    content = payload.get("content")
    if allowed is None or not isinstance(content, list):
        return
    repaired: list[Any] = []
    for block in content:
        block_type = _get(block, "type")
        if block_type in allowed:
            repaired.append(block)
            continue
        unfolded = _unfold_role_rejected_block(block, allowed)
        outcome = "unfolded into its content" if unfolded else "dropped"
        logger.warning(
            f"Message {msg_id}: {block_type!r} block cannot stay in a "
            f"{role} message; {outcome} for the request copy.",
        )
        repaired.extend(unfolded)
    payload["content"] = repaired


def _clone_msg(msg: Msg) -> Msg:
    """Return a deep copy of an AgentScope message."""
    payload = deepcopy(msg.model_dump(mode="json"))
    if not isinstance(payload.get("metadata"), dict):
        payload["metadata"] = {}
    for blocks in _media_block_lists(payload):
        for block in blocks:
            if _is_media_block(block) and block.get("id") is None:
                block.pop("id", None)
    _repair_role_content(payload, msg.role, msg.id)
    return Msg.model_validate(payload)


def _clone_messages(msgs: list[Msg]) -> list[Msg]:
    """Return deep-copied messages suitable for request-time normalization."""
    return [_clone_msg(msg) for msg in msgs]


def _is_media_block(block: Any) -> bool:
    """Check if a block carries media or a supported document payload."""
    btype = (
        block.get("type")
        if isinstance(block, dict)
        else getattr(block, "type", None)
    )
    if btype in _MEDIA_BLOCK_TYPES:
        return True
    # 2.0 DataBlock: type="data", media type in source.media_type
    if btype == "data":
        source = (
            block.get("source")
            if isinstance(block, dict)
            else getattr(block, "source", None)
        )
        mt = (
            source.get("media_type", "")
            if isinstance(source, dict)
            else getattr(source, "media_type", "")
        ) or ""
        return (
            mt.startswith(_MEDIA_MIME_PREFIXES) or mt in _DOCUMENT_MIME_TYPES
        )
    return False


def _is_audio_block(block: Any) -> bool:
    """Check if a block carries audio content."""
    if isinstance(block, dict):
        block_type = block.get("type")
        if block_type == "audio":
            return True
        if block_type == "data":
            source = block.get("source")
            media_type = (
                source.get("media_type", "")
                if isinstance(source, dict)
                else ""
            )
            return media_type.startswith("audio/")
        return False

    block_type = getattr(block, "type", None)
    if block_type == "audio":
        return True
    if block_type == "data":
        source = getattr(block, "source", None)
        media_type = getattr(source, "media_type", "") or ""
        return media_type.startswith("audio/")
    return False


def _is_document_block(block: Any) -> bool:
    """Check if a block carries a PDF document payload.

    ``application/pdf`` is rendered as an OpenAI ``file`` content part (or
    ``input_file`` on the Responses API). OpenAI-compatible Chat Completions
    servers (vLLM, DeepSeek, DashScope, ...) reject ``file`` parts, so
    document blocks must be stripped at request time irrespective of the
    model's multimodal support.
    """
    if isinstance(block, dict):
        block_type = block.get("type")
        if block_type == "file":
            return True
        if block_type == "data":
            source = block.get("source")
            media_type = (
                source.get("media_type", "")
                if isinstance(source, dict)
                else ""
            )
            return media_type == "application/pdf"
        return False

    block_type = getattr(block, "type", None)
    if block_type == "file":
        return True
    if block_type == "data":
        source = getattr(block, "source", None)
        media_type = getattr(source, "media_type", "") or ""
        return media_type == "application/pdf"
    return False


def _is_video_block(block: Any) -> bool:
    """Recognize legacy video blocks and current video DataBlocks."""
    if isinstance(block, dict):
        block_type = block.get("type")
        source = block.get("source")
    else:
        block_type = getattr(block, "type", None)
        source = getattr(block, "source", None)
    media_type = (
        source.get("media_type")
        if isinstance(source, dict)
        else getattr(source, "media_type", None)
    ) or ""
    return block_type == "video" or (
        block_type == "data" and media_type.startswith("video/")
    )


def _is_empty_media_block(block: Any) -> bool:
    """Check if a media block carries an empty payload.

    A zero-length base64 payload is serialized by the formatters as an empty
    data URI (``data:image/png;base64,``), which every provider rejects
    (e.g. OpenAI's *"Image data cannot be empty"*). Such a block carries no
    information and must be dropped before formatting. URL sources are left
    alone: their emptiness cannot be determined without fetching them.
    """
    if not _is_media_block(block):
        return False
    source = (
        block.get("source")
        if isinstance(block, dict)
        else getattr(block, "source", None)
    )
    if source is None:
        return False
    stype = (
        source.get("type")
        if isinstance(source, dict)
        else getattr(source, "type", None)
    )
    if stype != "base64":
        return False
    data = (
        source.get("data")
        if isinstance(source, dict)
        else getattr(source, "data", None)
    )
    return not data


def omitted_media_marker(peers: list[Any]) -> Any:
    """Return a "media was removed" text item shaped like *peers*.

    ``tool_result.output`` holds plain dicts in the 1.x message shape and
    block objects in 2.0. The marker must match the shape of its siblings,
    otherwise the provider formatter chokes on a mixed list.

    Why this exists: when only *some* media is stripped, the surviving text
    keeps talking about content the model never received (a ``view_image``
    result still says "Image loaded: x.png"). Without a marker the model
    answers as if it had seen the image.
    """
    if peers and isinstance(peers[0], dict):
        return {"type": "text", "text": MEDIA_UNSUPPORTED_PLACEHOLDER}
    return TextBlock(type="text", text=MEDIA_UNSUPPORTED_PLACEHOLDER)


def _strip_media_blocks_in_place(  # pylint: disable=too-many-branches,too-many-statements,too-many-nested-blocks
    msgs: list[Msg],
    *,
    audio_only: bool = False,
    video_only: bool = False,
    document_only: bool = False,
    tool_result_only: bool = False,
    empty_only: bool = False,
) -> int:
    """Strip media blocks from copied messages only.

    Handles both 1.x dict blocks and 2.0 Pydantic block objects. When
    ``audio_only`` is true, image, video, and file blocks are preserved.
    With ``video_only``, only video blocks are removed.
    When ``document_only`` is true, only PDF document blocks are removed
    (image/audio/video blocks are preserved). With ``tool_result_only``,
    stripping applies only to blocks nested inside tool results, so
    user-supplied document blocks keep their upstream formatting path.
    With ``empty_only``, only media blocks with a zero-length payload are
    removed (see :func:`_is_empty_media_block`).
    """
    total_stripped = 0
    if empty_only:
        should_strip = _is_empty_media_block
    elif document_only:
        should_strip = _is_document_block
    elif audio_only:
        should_strip = _is_audio_block
    elif video_only:
        should_strip = _is_video_block
    else:
        should_strip = _is_media_block

    # A blanket "this model takes no media at all" strip, and the targeted
    # audio/video strips, must not leave the modality's success line behind.
    # The targeted strips only replace an announcement that is actually
    # there; they do not invent a marker for a tool result that never
    # announced the media. Document/empty-payload strips keep their current
    # output shape.
    mark_omission = not (
        empty_only or document_only or audio_only or video_only
    )
    replace_announcement = not (empty_only or document_only)

    for msg in msgs:
        if not isinstance(msg.content, list):
            continue

        new_content = []
        stripped_this_message = 0
        for block in msg.content:
            if should_strip(block) and not tool_result_only:
                total_stripped += 1
                stripped_this_message += 1
                continue

            # Handle tool_result with nested media (dict format)
            btype = (
                block.get("type")
                if isinstance(block, dict)
                else getattr(block, "type", None)
            )
            output = (
                block.get("output")
                if isinstance(block, dict)
                else getattr(block, "output", None)
            )
            if btype == "tool_result" and isinstance(output, list):
                original_len = len(output)
                removed = [item for item in output if should_strip(item)]
                filtered = [item for item in output if not should_strip(item)]
                stripped_count = original_len - len(filtered)
                total_stripped += stripped_count
                stripped_this_message += stripped_count
                if filtered:
                    replacement: Any = filtered
                    if stripped_count and replace_announcement:
                        # A surviving "Image loaded: x.png" tells the model it
                        # saw the image. Replace that line with the omission
                        # marker instead of keeping both: #8629 asks for the
                        # success text to be replaced, not announced beside.
                        # Only the modalities actually removed from this
                        # result own those lines: stripping audio must leave
                        # the image's "Image loaded: ..." alone.
                        stripped_kinds: set[str] = set()
                        for item in removed:
                            if _is_audio_block(item):
                                stripped_kinds.add("audio")
                            elif _is_video_block(item):
                                stripped_kinds.add("video")
                            elif not _is_document_block(item):
                                stripped_kinds.add("image")
                        tool_name = _get(block, "name")
                        marker = omitted_media_marker(filtered)
                        marked: list[Any] = []
                        replaced_announcement = False
                        for item in filtered:
                            kind = _media_loaded_announcement_kind(
                                tool_name,
                                item,
                            )
                            if kind is not None and kind in stripped_kinds:
                                if not replaced_announcement:
                                    marked.append(marker)
                                    replaced_announcement = True
                                continue
                            marked.append(item)
                        if not replaced_announcement and mark_omission:
                            marked.append(marker)
                        replacement = marked
                elif stripped_count:
                    replacement = MEDIA_UNSUPPORTED_PLACEHOLDER
                else:
                    # Nothing was stripped: keep the original output as it is.
                    # An already-empty tool result must stay empty, otherwise
                    # the model is told that media was dropped from a result
                    # that never carried any.
                    replacement = output
                if isinstance(block, dict):
                    block["output"] = replacement
                else:
                    block.output = replacement

            new_content.append(block)

        if not new_content and stripped_this_message > 0:
            new_content.append(
                TextBlock(type="text", text=MEDIA_UNSUPPORTED_PLACEHOLDER),
            )

        msg.content = new_content

    return total_stripped


def _collapse_consecutive_user_messages(msgs: list[Msg]) -> list[Msg]:
    """Merge runs of consecutive ``user`` messages into a single message.

    Why this exists: virtually every LLM API (Anthropic, OpenAI, DashScope's
    anthropic-compat, ...) requires strict ``user``/``assistant``
    alternation.  CoPaw's state can drift into broken shapes when a prior
    reply failed mid-stream (the user input was already appended to
    ``state.context`` but no assistant message followed); the next user
    message then sits next to the orphan, and the request 400s with
    ``"Request body format invalid"``.

    Strategy: for any run of ``N`` consecutive user messages, concat their
    text-block content into the first one and drop the rest.  Non-text
    blocks (images, etc.) on the later messages are preserved.  We **do
    not** drop information — duplicate "hello" runs become a single
    multi-line "hello\\nhello..." which is ugly but unblocks the chat
    instead of failing it.

    Only ``user`` is collapsed; assistant message runs are rarer and
    usually meaningful (different tool-call rounds), so they're left
    alone — if the API really rejects them, that surfaces a different
    upstream bug worth seeing.
    """
    if not msgs:
        return msgs

    collapsed: list[Msg] = []
    for msg in msgs:
        if collapsed and msg.role == "user" and collapsed[-1].role == "user":
            prev = collapsed[-1]
            prev_content = (
                list(prev.content) if isinstance(prev.content, list) else []
            )
            this_content = (
                list(msg.content) if isinstance(msg.content, list) else []
            )
            prev.content = prev_content + this_content
        else:
            collapsed.append(msg)
    return collapsed


def normalize_messages_for_model_request(
    msgs: list[Msg],
    *,
    supports_multimodal: bool,
    target_family: str = "openai",
    strip_audio: bool = False,
    strip_video: bool = False,
) -> list[Msg]:
    """Return a normalized copy for provider request formatting.

    Args:
        msgs: Source messages (will **not** be mutated).
        supports_multimodal: Whether the target model handles media.
        target_family: Provider family of the *current* model
            (``"openai"`` | ``"anthropic"`` | ``"gemini"``).
            Used to strip fields that belong to other providers.
        strip_audio: Whether to remove only audio blocks from the request copy.
        strip_video: Whether to remove video blocks before media preparation.

    Returns:
        A filtered copy. Image downscaling is **not** done here: it decodes,
    resizes and re-encodes pixels, which must not happen on the event loop and
    must not happen before the media this request will not send has been
    dropped. Call :func:`normalize_messages_for_model_request_async` for the
    complete request preparation.
    """
    normalized = _clone_messages(msgs)
    _omit_rejected_media(normalized)
    # Sanitize first: _repair_empty_tool_inputs needs raw_input to fix
    # empty input fields.  _clean_provider_specific_fields runs after so
    # that raw_input (and other provider artefacts) are stripped only once
    # the repair has had its chance.
    normalized = _sanitize_tool_messages(normalized)
    normalized = _collapse_consecutive_user_messages(normalized)
    _clean_provider_specific_fields(normalized, target_family)
    if target_family == "anthropic":
        _strip_unsigned_thinking_for_anthropic(normalized)
    # Empty media blocks (e.g. a tool returning a zero-byte image) would be
    # serialized as ``data:<mime>;base64,`` — an empty data URI every
    # provider rejects. Drop them unconditionally, before the multimodal
    # branching below, since no endpoint accepts an empty data URI.
    _strip_media_blocks_in_place(normalized, empty_only=True)
    if not supports_multimodal:
        _strip_media_blocks_in_place(normalized)
    elif strip_audio:
        _strip_media_blocks_in_place(normalized, audio_only=True)
    elif target_family == "openai":
        # OpenAI-compatible Chat Completions servers (vLLM, DeepSeek,
        # DashScope, ...) reject ``file`` content parts (that shape exists
        # only in the Responses API). PDF documents returned by tools would
        # otherwise be serialized as ``{"type": "file"}`` and rejected with
        # 400 even by multimodal servers, so strip tool-result document
        # blocks for the OpenAI chat family regardless of multimodal
        # support. User-supplied documents keep the upstream formatting
        # path (formatters emit ``file`` parts from them). Images, audio
        # and video are preserved: ``image_url`` / ``input_audio`` parts
        # are accepted by these endpoints.
        _strip_media_blocks_in_place(
            normalized,
            document_only=True,
            tool_result_only=True,
        )
    if supports_multimodal and strip_video:
        _strip_media_blocks_in_place(normalized, video_only=True)
    return normalized


async def normalize_messages_for_model_request_async(
    msgs: list[Msg],
    *,
    supports_multimodal: bool,
    target_family: str = "openai",
    strip_audio: bool = False,
    strip_video: bool = False,
    max_bytes: int = MAX_INLINE_MEDIA_BYTES,
    max_side: int = MAX_IMAGE_SIDE,
    max_total_bytes: int | None = None,
    max_total_pixels: int | None = None,
    cumulative_total_bytes: int | None = None,
    retry_budget: bool = False,
    dedup_media: bool = False,
    observed_sides: list[int] | None = None,
    observed_pixels: list[int] | None = None,
    observed_bytes: list[int] | None = None,
) -> list[Msg]:
    """Prepare a provider request copy, downscaling images off the loop.

    Filtering happens first, so media the target cannot receive is dropped
    instead of being resized and then discarded — otherwise each later turn
    carrying that history pays the decode-and-encode cost again.

    ``max_bytes`` and ``max_side`` are resolved by the caller from the
    provisioned formatter, so this pass shrinks an image to the same limits
    the formatter will later enforce. ``max_total_bytes`` is the per-request
    media budget; a tall image is only cut into tiles when the whole group
    fits inside it. ``max_total_pixels`` is the same request cap in pixels,
    used when a retry must not grow the payload it replaces.
    ``retry_budget`` disables tiling on that retry so a smaller side cannot
    split one image into a larger group. ``dedup_media`` lets identical
    sources share one scaled rendition and one budget entry.

    ``observed_sides`` collects the longest side of every image inspected,
    so a rejection can be answered with a rendition smaller than the image
    the provider refused instead of a smaller configured limit.
    ``observed_pixels`` and ``observed_bytes`` collect the matching totals
    so the retry can be bounded by what the refused request actually carried.
    """
    normalized = normalize_messages_for_model_request(
        msgs,
        supports_multimodal=supports_multimodal,
        target_family=target_family,
        strip_audio=strip_audio,
        strip_video=strip_video,
    )
    # Rescale only the request copy: the stored message keeps its original
    # bytes, so the user can still retrieve the full-resolution image later.
    await downscale_oversized_images_async(
        normalized,
        max_bytes=max_bytes,
        max_side=max_side,
        max_total_bytes=max_total_bytes,
        max_total_pixels=max_total_pixels,
        cumulative_total_bytes=cumulative_total_bytes,
        retry_budget=retry_budget,
        dedup_media=dedup_media,
        observed_sides=observed_sides,
        observed_pixels=observed_pixels,
        observed_bytes=observed_bytes,
    )
    return normalized


__all__ = [
    "normalize_messages_for_model_request",
    "normalize_messages_for_model_request_async",
    "omitted_media_marker",
]
