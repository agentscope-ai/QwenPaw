# -*- coding: utf-8 -*-
"""Serialize AgentScope ``Msg`` blocks into ``conversation_history`` rows."""
from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from agentscope.message import HintBlock, Msg

from ....constant import (
    QWENPAW_MESSAGE_TAG_KEY,
    SESSION_NOTICE_SOURCE,
    STEERING_HISTORY,
)
from ....runtime.steering_history import (
    authored_corrections,
    authored_user_message,
    split_authored_blocks,
)
from ....utils.tool_call_extra import TOOL_CALL_EXTRAS_METADATA_KEY
from ..types import LogEntry
from ...utils.tool_message_utils import (
    dump_block as _dump,
    flatten_output,
    media_ref as _media_ref,
)

# The model echoes a milestone as a fenced single line: ``⟦ text ⟧`` (rare
# brackets U+27E6 / U+27E7, chosen to almost never collide with code, markdown,
# or diff hunks). Older prompts wrapped the fence in an HTML comment, so the
# parser keeps accepting that legacy form even though new prompts use only the
# plain fence.
#
# Qwen routinely substitutes the visually-identical white square brackets
# U+301A/U+301B (``〚 〛``) for the intended U+27E6/U+27E7 (``⟦ ⟧``). Accept both
# pairs on each side so a lookalike fence is still stripped from display and
# captured into the index. A headline may itself quote a bracketed example.
_HEADLINE_MAX = 2000
_HEADLINE_RE = re.compile(r"[⟦〚](.*)[⟧〛]")
_SEPARATE_EXPRESSIONS = re.compile(r"[^⟦〚⟧〛]*[⟧〛][^⟦〚⟧〛]+[⟦〚]")
_LEGACY_START = re.compile(r"<!--[ \t]*[⟦〚]")
_CODE_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
_LEGACY = re.compile(r"<!--[ \t]*[⟦〚].*?(?:[⟧〛][ \t]*-->|$)")
_LEGACY_PREFIX = re.compile(r"<(?:!(?:-(?:-[ \t]*)?)?)?$")


@dataclass
class HeadlineDeltaState:
    """One text block. Only ambiguous line prefixes need to wait for more input."""

    pending: str = ""
    at_line_start: bool = True
    fence: str = ""

    def line(self, text: str) -> tuple[str, str | None]:
        """Project a complete line and return its optional Scroll index entry."""
        if self.at_line_start:
            match = _CODE_FENCE.match(text)
            if match:
                run, tail = match.groups()
                if not self.fence and not (run[0] == "`" and "`" in tail):
                    self.fence = run
                elif run.startswith(self.fence) and not tail.strip():
                    self.fence = ""
                return text, None
            if not self.fence:
                candidate = (
                    text.strip(" \t\r")
                    .removeprefix("<!--")
                    .removesuffix("-->")
                )
                match = _HEADLINE_RE.fullmatch(candidate.strip(" \t"))
                if match:
                    # Two independent expressions, e.g. ⟦x⟧ = ⟦y⟧, are prose.
                    if _SEPARATE_EXPRESSIONS.match(match[1]):
                        return text, None
                    return "", match[1].strip()[:_HEADLINE_MAX] or None
                # A truncated protocol line (#6240) must not swallow the
                # next line or a closed expression such as "⟦x⟧ = 1".
                if text.lstrip(" \t").startswith(("⟦", "〚")) and not (
                    "⟧" in text or "〛" in text
                ):
                    return "", None
        if not self.fence and "<!--" in text:
            return _LEGACY.sub("", text), None
        return text, None


def has_headline_marker(text: str) -> bool:
    """Fast precheck for text blocks and canonical UTF-8 replay messages."""
    return "⟦" in text or "〚" in text


def extract_headline(text: str | None) -> str | None:
    """Only a standalone protocol line outside Markdown code is indexable."""
    if text and has_headline_marker(text):
        state = HeadlineDeltaState()
        for line in text.split("\n"):
            _, headline = state.line(line)
            if headline:
                return headline
    return None


def is_headline_only(text: str) -> bool:
    """Recognize one nonempty index line, including a missing end fence."""
    line = text.strip()
    if not has_headline_marker(line) or "\n" in line or strip_headline(line):
        return False
    body = re.fullmatch(
        r"(?:<!--\s*)?[⟦〚]([^⟦〚⟧〛]*)(?:[⟧〛](?:\s*-->)?)?",
        line,
    )
    return bool(body and body[1].strip())


def strip_headline(text: str | None) -> str | None:
    """Preserve the original Markdown around hidden Scroll protocol lines."""
    if not text or not has_headline_marker(text):
        return text
    state = HeadlineDeltaState()
    lines = []
    for line in text.split("\n"):
        visible, _ = state.line(line)
        if visible or not line:
            lines.append(visible)
    result = "\n".join(lines)
    return text if result == text else result.rstrip("\r\n")


def strip_headline_delta(
    text: str,
    *,
    state: HeadlineDeltaState | None = None,
) -> tuple[str, HeadlineDeltaState]:
    """Stream ordinary text immediately. Resolve ambiguous lines on LF or EOF."""
    state = state or HeadlineDeltaState()
    lines = (state.pending + text).split("\n")
    state.pending = ""
    tail = lines.pop()
    visible = []
    for line in lines:
        part, _ = state.line(line)
        if part or not line:
            visible.append(part + "\n")
        state.at_line_start = True

    start = tail.lstrip(" \t")
    if state.at_line_start and (
        start in ("`", "``", "~", "~~")
        or start.startswith(("```", "~~~"))
        or (not state.fence and start.startswith(("⟦", "〚")))
    ):
        state.pending = tail
    else:
        if not state.fence and "<" in tail:
            # An old HTML headline may follow prose on the same line.
            marker = _LEGACY_START.search(tail) or _LEGACY_PREFIX.search(tail)
            if marker:
                tail, state.pending = (
                    tail[: marker.start()],
                    tail[marker.start() :],
                )
        if tail.strip(" \t"):
            state.at_line_start = False
        visible.append(tail)
    return "".join(visible), state


def flush_headline_delta(state: HeadlineDeltaState) -> str:
    """Resolve a pending line when its block ends."""
    text, _ = state.line(state.pending)
    state.pending = state.fence = ""
    state.at_line_start = True
    return text


def _state_value(state: Any) -> str | None:
    if state is None:
        return None
    if isinstance(state, str):
        return state
    return getattr(state, "value", state)


def authored_segments(msg: Msg):
    """Yield assistant and authored user segments in their conversation order."""
    records = authored_corrections(msg.metadata)
    if msg.role != "assistant" or not records:
        yield msg
        return
    for original, blocks in split_authored_blocks(msg.content, records):
        if original is None:
            yield msg.model_copy(update={"content": blocks})
            continue
        yield authored_user_message(original, blocks[0], msg.created_at)


def msg_to_entries(msg: Msg) -> list[LogEntry]:
    """Map one ``Msg`` to one or more durable ``LogEntry`` rows.

    The assistant text/thinking/tool-call blocks become a single ``model_turn``
    (or ``context_msg`` for user) row; each ``tool_result`` block becomes its
    own ``tool_result`` row whose ``content`` is the flattened output (so it is
    recallable by ``tool_call_id``).
    """
    non_result = [
        b for b in msg.content if getattr(b, "type", None) != "tool_result"
    ]
    results = [
        b for b in msg.content if getattr(b, "type", None) == "tool_result"
    ]
    created_at = getattr(msg, "created_at", None)
    entries: list[LogEntry] = []

    if non_result or not results:
        name = tool_call_id = None
        tool_input = None
        for b in non_result:
            if getattr(b, "type", None) == "tool_call":
                # Scalar columns describe the turn's tool call (the last one,
                # if several); the full set is always in ``blocks``. ``input``
                # is the call's arguments (a dict or a raw JSON string) — kept
                # so ``recall_tool`` can show *what* was called, not just the
                # result. ``append()`` JSON-encodes a dict; a str passes thru.
                name = getattr(b, "name", None)
                tool_call_id = getattr(b, "id", None)
                tool_input = getattr(b, "input", None)
        dumped = [_dump(b) for b in non_result]
        text = msg.get_text_content() or ""
        # Only references explicitly admitted to saved session context are
        # recallable. Other SDK hints may contain private runtime instructions.
        if msg.role == "assistant" and msg.name == "external":
            text = (
                "\n".join(
                    block.hint
                    for block in non_result
                    if isinstance(block, HintBlock)
                    and block.source == SESSION_NOTICE_SOURCE
                    and isinstance(block.hint, str)
                )
                or text
            )
        # Headline only on the model's own turns; user/placeholder rows
        # need none. Computed from the model's own text, before media refs
        # are appended, so a placeholder line can't be mistaken for a fence.
        headline = (
            extract_headline(text)
            if msg.role == "assistant" and msg.name != "external"
            else None
        )
        # Append a text reference for any media/file block so a turn that
        # carried only an image isn't stored (and recalled) as empty content.
        media = [r for r in (_media_ref(b) for b in dumped) if r]
        if media:
            joined = "\n".join(media)
            text = f"{text}\n{joined}".strip() if text else joined
        # Persist only protocol metadata required to reconstruct the turn:
        # runtime tags distinguish synthetic stubs from real requests, while
        # provider tool-call extras preserve signatures for exact archives.
        persisted_metadata: dict[str, Any] = {}
        msg_meta = getattr(msg, "metadata", None)
        if isinstance(msg_meta, dict):
            tag = msg_meta.get(QWENPAW_MESSAGE_TAG_KEY)
            if tag:
                persisted_metadata[QWENPAW_MESSAGE_TAG_KEY] = str(tag)
            tool_call_extras = msg_meta.get(
                TOOL_CALL_EXTRAS_METADATA_KEY,
            )
            if isinstance(tool_call_extras, dict):
                persisted_metadata[TOOL_CALL_EXTRAS_METADATA_KEY] = deepcopy(
                    tool_call_extras,
                )
        records = authored_corrections(msg_meta)
        originals = (
            {
                block.id: records[block.id]
                for block in non_result
                if isinstance(block, HintBlock) and block.id in records
            }
            if msg.role == "assistant" and records
            else {}
        )
        if originals:
            # Keep one durable model-turn row as its SDK reply grows. Flatten
            # its authored segments in order for text-only recall and search.
            persisted_metadata[STEERING_HISTORY] = originals
            lines = []
            for segment in authored_segments(msg):
                body = flatten_output(
                    segment.get_content_blocks(["text", "data"]),
                )
                if body:
                    speaker = (
                        f"user {segment.name!r}"
                        if segment.role == "user"
                        else "assistant"
                    )
                    lines.append(f"[{speaker}] {body}")
            text = "\n".join(lines)
        entries.append(
            LogEntry(
                kind="model_turn"
                if msg.role == "assistant"
                else "context_msg",
                role=msg.role,
                name=name,
                content=text,
                tool_call_id=tool_call_id,
                tool_input=tool_input,
                headline=headline,
                blocks=dumped or None,
                metadata=persisted_metadata,
                created_at=created_at,
            ),
        )
    for b in results:
        block_metadata = (
            b.get("metadata")
            if isinstance(b, dict)
            else getattr(b, "metadata", None)
        )
        entries.append(
            LogEntry(
                kind="tool_result",
                role=msg.role,
                name=getattr(b, "name", None),
                content=flatten_output(getattr(b, "output", None)),
                tool_call_id=getattr(b, "id", None),
                tool_state=_state_value(getattr(b, "state", None)),
                blocks=[_dump(b)],
                metadata=(
                    dict(block_metadata)
                    if isinstance(block_metadata, dict)
                    else {}
                ),
                created_at=created_at,
            ),
        )
    return entries
