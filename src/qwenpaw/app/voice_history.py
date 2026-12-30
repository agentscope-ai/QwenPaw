# -*- coding: utf-8 -*-
"""Prepare chat messages and speech for the start of a voice call."""

from __future__ import annotations

import logging
import sqlite3
from itertools import groupby
from typing import TYPE_CHECKING, Iterable, Iterator

from ..agents.context.scroll.continuation_summary import (
    ContinuationSummary,
    contains_secret,
)
from ..constant import PARTIAL_TEXT_BLOCK_IDS_KEY, QWENPAW_USER_CONTENT_KEY
from ..plugins.voice import VoiceStartup
from ..runtime.steering_history import (
    authored_corrections,
    restore_authored_correction,
    split_authored_blocks,
)
from .chats.utils import (
    clean_display_text,
    is_synthetic_user,
    is_voice_message,
)

if TYPE_CHECKING:
    from .chats.transcript import TranscriptStore
    from .voice_dialogue import Conversation

logger = logging.getLogger(__name__)

# Blocks that end a message in Console. An image or a file does not.
_ENDS_MESSAGE = ("thinking", "tool_call", "tool_use", "tool_result")


def recent_speech(
    store: TranscriptStore,
    chat: Conversation,
    limit: int,
) -> list[dict[str, str]]:
    """Read the latest speech from this generation of the chat."""
    if limit <= 0:
        return []
    try:
        rows = store.recent_text_by_prefix(
            **chat.identity,
            prefix=chat.voice_scope,
            limit=limit,
        )
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Voice history unavailable (%s)", type(exc).__name__)
        return []
    return [
        {"id": ident, "role": role, "content": text.strip()}
        for ident, role, text in rows
        if text.strip() and not contains_secret(text)
    ]


def history_text(
    snapshot: dict | None,
    speech: Iterable[dict[str, str]] = (),
    *,
    startup: VoiceStartup,
) -> list[dict[str, str]]:
    """Filter before the plugin selects, budgets or truncates any text."""
    agent = (snapshot or {}).get("agent") or {}
    scroll = agent.get("scroll") or {}
    memory = ""
    summary = scroll.get("continuation_summary")
    if summary and not scroll.get("summary_update_failed"):
        parsed = ContinuationSummary.from_dict(summary)
        if parsed:
            memory = parsed.render()
            if contains_secret(memory):
                memory = ""
    # The plugin can remove private sections and join the public parts
    # of one reply. Check that actual result, too.
    return [
        item
        for item in startup(_recent_text(agent), list(speech), memory)
        if item["role"] != "assistant" or not contains_secret(item["content"])
    ]


def _authored_messages(msg: dict) -> Iterable[dict]:
    """Restore Console's user corrections in their original positions."""
    blocks = msg.get("content")
    records = authored_corrections(msg.get("metadata"))
    if (
        msg["role"] != "assistant"
        or not records
        or not isinstance(blocks, list)
    ):
        yield msg
        return
    for record, parts in reversed(
        list(split_authored_blocks(blocks, records))
    ):
        if record is None:
            yield {**msg, "content": parts}
            continue
        # Voice hints carry a private delegation. Only a recorded original
        # can be used for these, never the hint itself.
        if not isinstance(record, dict) or not isinstance(
            record.get("id"), str
        ):
            continue
        if record.get("content") is None and is_voice_message(record["id"]):
            continue
        try:
            original = restore_authored_correction(
                record, parts[0].get("hint")
            )
        except (KeyError, TypeError, ValueError):
            # Incomplete history must never fall back to a private hint.
            continue
        yield {
            "id": original.id,
            "role": "user",
            "content": original.text_content,
        }


def _console_texts(msg: dict) -> list[str]:
    """What the chat shows of a message, split where Console splits it."""
    metadata = msg.get("metadata") or {}
    # What the model read for a voice handoff is not what the chat shows.
    content = metadata.get(QWENPAW_USER_CONTENT_KEY) or msg.get("content")
    role = msg["role"]
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return []
    # A draft that a stop or a failure cut off was never an answer.
    drafts = metadata.get(PARTIAL_TEXT_BLOCK_IDS_KEY)
    if role != "assistant" or not isinstance(drafts, list):
        drafts = ()
    blocks = [
        block
        for block in content
        if isinstance(block, dict)
        and (
            block.get("type") in _ENDS_MESSAGE
            or block.get("type") == "text"
            and isinstance(block.get("text"), str)
            and block.get("id") not in drafts
        )
    ]
    # As the chat shows it, without a headline or the body of a skill.
    # A skill is appended to the first text block, so each is cleaned.
    texts = (
        "\n".join(clean_display_text(block["text"], role) for block in group)
        for shown, group in groupby(blocks, lambda b: b["type"] == "text")
        if shown
    )
    return [text.strip() for text in texts if text.strip()]


def _recent_text(agent: dict) -> Iterator[dict]:
    """Check complete task messages before clipping, newest first."""
    context = (agent.get("state") or {}).get("context") or []
    synthetic = (agent.get("scroll") or {}).get("synthetic_ids") or ()
    messages = (
        msg
        for group in reversed(context)
        for msg in (reversed(group) if isinstance(group, list) else [group])
        if isinstance(msg, dict) and msg.get("role") in ("assistant", "user")
        # Injected context and Scroll's eviction index are not dialogue.
        and msg.get("name") not in ("memory", "system")
        and msg.get("id") not in synthetic
        # Nor is what the runtime wrote in the user's place.
        and not is_synthetic_user(
            msg["role"],
            msg.get("name"),
            msg.get("metadata"),
        )
    )
    for msg in (row for m in messages for row in _authored_messages(m)):
        texts = _console_texts(msg)
        original = "\n".join(texts)
        if not original or contains_secret(original):
            continue
        yield {
            "id": msg.get("id") or "",
            "role": msg["role"],
            "phase": msg.get("phase") or "",
            "content": texts if msg["role"] == "assistant" else original,
        }
