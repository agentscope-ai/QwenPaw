# -*- coding: utf-8 -*-
"""Parse special tags from model-generated text.

Handles ``<think>...</think>`` (reasoning) and
``<tool_call>...</tool_call>`` (function calling) tags that local models
like Qwen3-Instruct embed in their raw text output.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Literal

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

THINK_START = "<think>"
THINK_END = "</think>"

TOOL_CALL_START = "<tool_call>"
TOOL_CALL_END = "</tool_call>"

# Regex to find a complete <think>...</think> block (non-greedy).
_THINK_RE = re.compile(
    r"<think>(.*?)</think>",
    re.DOTALL,
)

# Regex to find complete <tool_call>...</tool_call> blocks (non-greedy).
_TOOL_CALL_RE = re.compile(
    r"<tool_call>\s*(.*?)\s*</tool_call>",
    re.DOTALL,
)

# Regex for XML-style tool call format:
#   <function=func_name>
#     <parameter=param_name>value</parameter>
#     ...
#   </function>
_XML_FUNC_RE = re.compile(
    r"<function=([^>]+)>(.*?)</function>",
    re.DOTALL,
)
_XML_PARAM_RE = re.compile(
    r"<parameter=([^>]+)>(.*?)</parameter>",
    re.DOTALL,
)

# Regex for lenient XML-style tool call format (no closing tags):
#   <function=func_name>
#     <parameter=param_name>value
#     <parameter=param_name2>value2
_XML_FUNC_LENIENT_RE = re.compile(
    r"<function=([^>]+)>(.*?)(?=<function=|</function>|\Z)",
    re.DOTALL,
)
# Each parameter value runs from after the tag to the next tag or end.
_XML_PARAM_LENIENT_RE = re.compile(
    r"<parameter=([^>]+)>(.*?)"
    r"(?=<parameter=|</parameter>|<function=|</function>|\Z)",
    re.DOTALL,
)

# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class TextWithThinking:
    """Result of extracting ``<think>`` tags from text."""

    # The thinking/reasoning content (between the tags).
    thinking: str = ""
    # The remaining text after removing the ``<think>...</think>`` block.
    remaining_text: str = ""
    # True when ``<think>`` has been opened but ``</think>`` not yet seen
    # (streaming scenario).
    has_open_tag: bool = False


@dataclass
class ParsedToolCall:
    """A single parsed tool call extracted from text."""

    id: str
    name: str
    arguments: dict
    raw_arguments: str


@dataclass
class TextWithToolCalls:
    """Result of parsing text that may contain tool-call tags."""

    # Text content before the first <tool_call> tag.
    text_before: str = ""
    # Text content after the last </tool_call> tag.
    text_after: str = ""
    # Successfully parsed tool calls.
    tool_calls: list[ParsedToolCall] = field(default_factory=list)
    # True when an opening <tool_call> has no matching </tool_call> yet
    # (streaming scenario).
    has_open_tag: bool = False
    # Raw text accumulated after the unclosed <tool_call> tag.
    partial_tool_text: str = ""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _generate_call_id() -> str:
    return f"call_{uuid.uuid4().hex[:12]}"


def _extract_params_lenient(body: str) -> dict:
    """Extract parameters from *body* using lenient regex (no closing tags)."""
    arguments: dict = {}
    for param_match in _XML_PARAM_LENIENT_RE.finditer(body):
        param_name = param_match.group(1).strip()
        param_value = param_match.group(2).strip()
        if param_name:
            arguments[param_name] = param_value
    return arguments


# pylint: disable=too-many-return-statements
def _parse_xml_tool_call(raw_text: str) -> ParsedToolCall | None:
    """Parse an XML-style tool call block.

    Tries the strict format first (all closing tags present)::

        <function=func_name>
          <parameter=param1>value1</parameter>
          <parameter=param2>value2</parameter>
        </function>

    Falls back to a lenient format when closing tags are absent::

        <function=func_name>
          <parameter=param1>value1
          <parameter=param2>value2
    """
    func_match = _XML_FUNC_RE.search(raw_text)
    if func_match:
        name = func_match.group(1).strip()
        if not name:
            return None
        body = func_match.group(2)
        arguments: dict = {}
        for param_match in _XML_PARAM_RE.finditer(body):
            arguments[param_match.group(1).strip()] = param_match.group(
                2,
            ).strip()
        lenient_args = _extract_params_lenient(body)
        if len(lenient_args) > len(arguments):
            arguments = lenient_args
        if not arguments and "<parameter=" in body:
            # Body contains <parameter= tags but neither strict nor lenient
            # parsing could extract them — treat as a parse failure.
            return None
        return ParsedToolCall(
            id=_generate_call_id(),
            name=name,
            arguments=arguments,
            raw_arguments=json.dumps(arguments, ensure_ascii=False),
        )

    # Strict format failed — try lenient format (no closing tags).
    func_match_lenient = _XML_FUNC_LENIENT_RE.search(raw_text)
    if not func_match_lenient:
        return None

    name = func_match_lenient.group(1).strip()
    if not name:
        return None

    body = func_match_lenient.group(2)
    arguments = _extract_params_lenient(body)

    if not arguments:
        logger.debug(
            "Lenient XML parse found function '%s' but no parameters; "
            "discarding.",
            name,
        )
        return None

    logger.debug(
        "Parsed tool call via lenient XML format: name=%s, params=%s",
        name,
        list(arguments.keys()),
    )
    return ParsedToolCall(
        id=_generate_call_id(),
        name=name,
        arguments=arguments,
        raw_arguments=json.dumps(arguments, ensure_ascii=False),
    )


def _parse_single_tool_call(raw_text: str) -> ParsedToolCall | None:
    """Parse the content between a ``<tool_call>`` / ``</tool_call>`` pair.

    Tries JSON format first::

        {"name": "func_name", "arguments": {"key": "value"}}

    Falls back to strict XML format if JSON parsing fails::

        <function=func_name>
          <parameter=param1>value1</parameter>
        </function>

    Falls back further to lenient XML format (no closing tags) if needed::

        <function=func_name>
          <parameter=param1>value1
          <parameter=param2>value2
    """
    stripped = raw_text.strip()

    try:
        data = json.loads(stripped)
    except (json.JSONDecodeError, TypeError):
        data = None

    if data is not None:
        if not isinstance(data, dict):
            logger.warning(
                "Tool call JSON must be an object: %s",
                stripped[:200],
            )
            return None

        name = data.get("name", "")
        if not isinstance(name, str) or not name:
            logger.warning(
                "Tool call 'name' must be a non-empty string: %s",
                stripped[:200],
            )
            return None

        arguments = data.get("arguments", {})
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except (json.JSONDecodeError, TypeError):
                # A malformed arguments string must not silently become an
                # empty argument set — reject the call instead.
                logger.warning(
                    "Tool call 'arguments' is not valid JSON: %s",
                    stripped[:200],
                )
                return None
        if not isinstance(arguments, dict):
            logger.warning(
                "Tool call 'arguments' must be an object: %s",
                stripped[:200],
            )
            return None

        return ParsedToolCall(
            id=_generate_call_id(),
            name=name,
            arguments=arguments,
            raw_arguments=json.dumps(arguments, ensure_ascii=False),
        )

    # JSON failed — try XML format.
    result = _parse_xml_tool_call(stripped)
    if result is None:
        logger.warning("Failed to parse tool call: %s", stripped[:200])
    return result


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def text_contains_think_tag(text: str) -> bool:
    """Fast substring check for a ``<think>`` tag."""
    return THINK_START in text


def extract_thinking_from_text(text: str) -> TextWithThinking:
    """Extract ``<think>...</think>`` content from *text*.

    Returns a :class:`TextWithThinking` with:

    * ``thinking``       – the reasoning content (empty if none found)
    * ``remaining_text`` – everything outside the think tags
    * ``has_open_tag``   – ``True`` if ``<think>`` opened but not closed yet
    """
    match = _THINK_RE.search(text)
    if match:
        thinking = match.group(1).strip()
        remaining = (text[: match.start()] + text[match.end() :]).strip()
        return TextWithThinking(
            thinking=thinking,
            remaining_text=remaining,
        )

    # No complete block — check for an unclosed <think>.
    open_idx = text.find(THINK_START)
    if open_idx != -1:
        remaining = text[:open_idx].strip()
        partial = text[open_idx + len(THINK_START) :]
        return TextWithThinking(
            thinking=partial.strip(),
            remaining_text=remaining,
            has_open_tag=True,
        )

    return TextWithThinking(remaining_text=text)


def text_contains_tool_call_tag(text: str) -> bool:
    """Fast substring check for a ``<tool_call>`` tag."""
    return TOOL_CALL_START in text


def parse_tool_calls_from_text(text: str) -> TextWithToolCalls:
    """Extract all ``<tool_call>...</tool_call>`` blocks from *text*.

    Returns a :class:`TextWithToolCalls` with:

    * ``text_before`` – all text before the first ``<tool_call>`` tag
    * ``text_after``  – all text after the last ``</tool_call>`` tag
    * ``tool_calls``  – successfully parsed tool calls
    * ``has_open_tag`` – whether there is an unclosed ``<tool_call>``
        (streaming)
    * ``partial_tool_text`` – content after the unclosed tag
    """
    matches = list(_TOOL_CALL_RE.finditer(text))

    if not matches:
        # No complete blocks.  Check for an unclosed opening tag.
        open_idx = text.rfind(TOOL_CALL_START)
        if open_idx != -1:
            return TextWithToolCalls(
                text_before=text[:open_idx].rstrip(),
                has_open_tag=True,
                partial_tool_text=text[open_idx + len(TOOL_CALL_START) :],
            )
        return TextWithToolCalls(text_before=text)

    # --- Text before the first match ---
    text_before = text[: matches[0].start()].rstrip()

    # --- Text after the last match ---
    remaining = text[matches[-1].end() :]
    open_idx = remaining.find(TOOL_CALL_START)
    if open_idx != -1:
        text_after = remaining[:open_idx].strip()
        has_open_tag = True
        partial_tool_text = remaining[open_idx + len(TOOL_CALL_START) :]
    else:
        text_after = remaining.strip()
        has_open_tag = False
        partial_tool_text = ""

    # --- Parse each complete block ---
    tool_calls: list[ParsedToolCall] = []
    for match in matches:
        parsed = _parse_single_tool_call(match.group(1))
        if parsed is not None:
            tool_calls.append(parsed)

    return TextWithToolCalls(
        text_before=text_before,
        text_after=text_after,
        tool_calls=tool_calls,
        has_open_tag=has_open_tag,
        partial_tool_text=partial_tool_text,
    )


# ---------------------------------------------------------------------------
# Streaming state machine
# ---------------------------------------------------------------------------


@dataclass
class StreamingToolCallEvent:
    """One item emitted by :class:`StreamingToolCallParser`.

    ``kind == "text"`` carries confirmed reply text in *text*; ``kind ==
    "tool_call"`` carries a *validated* :class:`ParsedToolCall` in
    ``call``. Every event carries *position* — the character offset where
    the fragment or the call's closing tag arrived in the response — so
    callers can decide text visibility from the original position of the
    text even when a buffered fragment resolves later.
    """

    kind: Literal["text", "tool_call"]
    text: str = ""
    position: int = 0
    call: ParsedToolCall | None = None


# Tokens the XML body scanner reacts to. ``<tool_call>`` is included so a
# nested structural open tag can be told apart from markup quoted inside
# a parameter value.
_XML_BODY_TOKEN_RE = re.compile(
    r"</tool_call>|<tool_call>|<parameter=|</parameter>|<function=|"
    r"</function>",
)

# Explicit inner closing tags: once one of these appears after an
# ambiguous ``</tool_call>`` inside a parameter value, that close tag is
# literal content and the lenient shorthand interpretation loses.
_XML_EXPLICIT_CLOSE_RE = re.compile(r"</parameter>|</function>")


def _longest_tool_call_prefix_suffix(text: str) -> str:
    """Longest suffix of *text* that is a proper prefix of ``<tool_call>``.

    Streaming deltas can split the opening tag anywhere (down to one
    character per delta); a suffix that starts the tag must be held back
    from the visible reply until the next delta resolves it.
    """
    best = ""
    for length in range(1, len(TOOL_CALL_START)):
        candidate = TOOL_CALL_START[:length]
        if text.endswith(candidate):
            best = candidate
    return best


class StreamingToolCallParser:
    """Incremental splitter for reply text interleaved with tool calls.

    The parser owns the grammar (#9052 review): ordinary text, literal
    examples and tool-call bodies are told apart structurally, and each
    supported body format carries its own scanning state.

    * Text state tracks Markdown fences; ``<tool_call>`` inside a fenced
      code example stays literal.
    * A body whose first non-whitespace character is ``{`` is scanned as
      JSON: a close tag terminates the block exactly when it lies outside
      a quoted string (backslash escapes respected).
    * A body starting with ``<`` is scanned as XML: parameter values are
      tracked, an explicit ``</parameter>`` / ``</function>`` takes
      precedence over the lenient shorthand, and a ``</tool_call>`` only
      ends the block when it is not part of a value — so XML values with
      quotes or embedded tag examples survive intact.
    * A body starting with anything else is ordinary prose that merely
      mentions the tag: the block is abandoned and the text is delivered
      literally. The same happens when a structural nested ``<tool_call>``
      shows up inside a body before its close tag.

    Every completed body is validated once by the parser; only validated
    calls are emitted, so an invalid block can neither execute nor
    suppress its neighbours. feed may emit several events while retaining
    incomplete tails internally (a trailing partial opening tag, or a
    trailing backtick run that may still grow into a fence marker);
    finalize runs once at stream end, flushing held ordinary text and
    dropping unterminated calls.
    """

    def __init__(self) -> None:
        self._buffer = ""
        # Offset of self._buffer[0] within this stream's content. Event
        # positions are stream-local on purpose: arrival interleaving
        # between the text and thinking streams depends on chunk
        # boundaries, so only same-stream offsets are chunk-invariant.
        self._buffer_pos = 0
        self._stream_pos = 0
        self._in_tool = False
        self._scan_from = 0
        # Body format: None until the first non-whitespace body character
        # arrives, then "json" or "xml".
        self._format: str | None = None
        # JSON string tracking over the buffered body.
        self._json_pos = 0
        self._json_in_string = False
        self._json_escaped = False
        # XML parameter-value tracking over the buffered body.
        self._xml_in_value = False
        # Buffer index of an undecided ``</tool_call>`` inside a
        # parameter value (lenient shorthand vs literal content), or None.
        self._xml_pending_close: int | None = None
        # Markdown fence tracking for the text state.
        self._fence_in = False
        self._fence_at_line_start = True
        self._fence_backticks = 0
        # Inline code spans (single-line backtick runs of length 1-2):
        # markup inside a span stays literal.
        self._inline_ticks = 0
        self._inline_run = 0

    # -- JSON body scanning ---------------------------------------------

    def _advance_json_state(self, upto: int) -> None:
        """Fold body characters in ``[self._json_pos, upto)`` into the
        JSON string state."""
        for ch in self._buffer[self._json_pos : upto]:
            if self._json_in_string:
                if self._json_escaped:
                    self._json_escaped = False
                elif ch == "\\":
                    self._json_escaped = True
                elif ch == '"':
                    self._json_in_string = False
            elif ch == '"':
                self._json_in_string = True
        self._json_pos = max(self._json_pos, upto)

    # -- Markdown fence / inline-code scanning ----------------------------

    def _text_step(self, ch: str) -> None:
        """Fold one text character into the fence and inline-code state.

        A backtick run of 3+ at a line start toggles a fence; a run of
        1-2 opens an inline code span (single-line) whose content stays
        literal. Inline spans never cross a newline."""
        if ch == "\n":
            self._inline_ticks = 0
            self._inline_run = 0
            self._fence_at_line_start = True
            self._fence_backticks = 0
            return
        if self._inline_ticks:
            # Inside an inline span: a backtick run of the opening length
            # closes it; everything else is literal content.
            if ch == "`":
                self._inline_run += 1
                if self._inline_run == self._inline_ticks:
                    self._inline_ticks = 0
                    self._inline_run = 0
                    self._fence_at_line_start = False
            else:
                self._inline_run = 0
            return
        if ch == "`":
            self._fence_backticks += 1
            if self._fence_at_line_start and self._fence_backticks == 3:
                self._fence_in = not self._fence_in
                self._fence_backticks = 0
                self._fence_at_line_start = False
            return
        if self._fence_backticks in (1, 2):
            # The run ended below fence length: it opened an inline span
            # instead, and the current character is span content.
            self._inline_ticks = self._fence_backticks
            self._inline_run = 0
            self._fence_backticks = 0
            self._fence_at_line_start = False
            return
        self._fence_backticks = 0
        if ch not in (" ", "\t"):
            self._fence_at_line_start = False

    def _backtick_hold_len(self, text: str) -> int:
        """Trailing backtick run length (≤2) held back from the visible
        text: the run may still grow into a fence marker or open an
        inline span whose content must stay literal. The run's characters
        are not yet folded into the fence state."""
        run = 0
        i = len(text)
        while i > 0 and text[i - 1] == "`" and run < 2:
            run += 1
            i -= 1
        return run

    # -- shared helpers ---------------------------------------------------

    def _reset_body_state(self) -> None:
        self._scan_from = 0
        self._format = None
        self._json_pos = 0
        self._json_in_string = False
        self._json_escaped = False
        self._xml_in_value = False
        self._xml_pending_close = None

    def _abandon_as_text(
        self,
        events: list[StreamingToolCallEvent],
        resync: int,
    ) -> None:
        """Give up on the current block: the opening tag and the body up
        to *resync* are ordinary text; scanning resumes from *resync* so
        a nested open tag can still start a real block."""
        events.append(
            StreamingToolCallEvent(
                kind="text",
                text=TOOL_CALL_START + self._buffer[:resync],
                position=self._buffer_pos - len(TOOL_CALL_START),
            ),
        )
        self._buffer = self._buffer[resync:]
        self._in_tool = False
        self._reset_body_state()

    def _complete_call(
        self,
        events: list[StreamingToolCallEvent],
        body: str,
    ) -> None:
        """Validate a completed body once and emit it when it parses."""
        try:
            call = _parse_single_tool_call(body)
        except (
            Exception
        ) as exc:  # noqa: BLE001 — garbage must not break streaming
            call = None
            logger.debug("Tool-call body validation raised: %s", exc)
        if call is None:
            logger.warning(
                "Streamed tool-call recovery dropped an invalid call body"
                " (%r)",
                body[:120],
            )
            return
        events.append(
            StreamingToolCallEvent(
                kind="tool_call",
                position=self._buffer_pos + len(body),
                call=call,
            ),
        )

    # -- state feeds -------------------------------------------------------

    def _feed_text_state(self, events: list[StreamingToolCallEvent]) -> None:
        """Consume the text-state buffer: fold characters into the fence
        state, emit literal text, and enter tool state on a structural
        open tag outside any fence."""
        start_pos = self._buffer_pos
        visible: list[str] = []
        i = 0
        n = len(self._buffer)
        while i < n:
            if (
                not self._fence_in
                and not self._inline_ticks
                and self._fence_backticks == 0
                and self._buffer.startswith(TOOL_CALL_START, i)
            ):
                if visible:
                    events.append(
                        StreamingToolCallEvent(
                            kind="text",
                            text="".join(visible),
                            position=start_pos,
                        ),
                    )
                self._buffer = self._buffer[i + len(TOOL_CALL_START) :]
                self._buffer_pos = start_pos + i + len(TOOL_CALL_START)
                self._in_tool = True
                self._reset_body_state()
                return
            self._text_step(self._buffer[i])
            visible.append(self._buffer[i])
            i += 1
        # No open tag: hold a trailing partial open tag (outside fences
        # and inline spans) or a trailing backtick run that may still
        # grow into a fence marker or open an inline span, and emit the
        # rest.
        hold_open = (
            len(_longest_tool_call_prefix_suffix(self._buffer))
            if not self._fence_in and not self._inline_ticks
            else 0
        )
        hold = max(hold_open, self._backtick_hold_len(self._buffer))
        emitted = "".join(visible)
        if hold:
            emitted = emitted[: len(emitted) - hold]
        if emitted:
            events.append(
                StreamingToolCallEvent(
                    kind="text",
                    text=emitted,
                    position=start_pos,
                ),
            )
        self._buffer = self._buffer[n - hold :] if hold else ""
        self._buffer_pos = start_pos + (n - hold)

    def _feed_tool_state(self, events: list[StreamingToolCallEvent]) -> None:
        """Consume the tool-state buffer: sniff the body format, then run
        the format's scanner. On a completed call the remainder returns to
        text state; undecided tails are retained."""
        if self._format is None:
            stripped = 0
            while stripped < len(self._buffer) and self._buffer[stripped] in (
                " ",
                "\t",
                "\r",
                "\n",
            ):
                stripped += 1
            if stripped == len(self._buffer):
                return  # wait for the first body character
            first = self._buffer[stripped]
            if first == "{":
                self._format = "json"
            elif first == "<":
                self._format = "xml"
            else:
                # Ordinary prose that merely mentions the tag.
                self._abandon_as_text(events, len(self._buffer))
                return
        if self._format == "json":
            self._scan_json(events)
        else:
            self._scan_xml(events)

    def _scan_json(self, events: list[StreamingToolCallEvent]) -> None:
        while True:
            end = self._buffer.find(TOOL_CALL_END, self._scan_from)
            open_pos = self._buffer.find(TOOL_CALL_START, self._scan_from)
            if open_pos != -1 and (end == -1 or open_pos < end):
                self._advance_json_state(open_pos)
                if self._json_in_string:
                    # Markup quoted inside the arguments: literal.
                    self._advance_json_state(open_pos + len(TOOL_CALL_START))
                    self._scan_from = open_pos + len(TOOL_CALL_START)
                    continue
                # A structural nested open tag: the outer block is prose
                # that merely mentions the tag.
                self._abandon_as_text(events, open_pos)
                return
            if end == -1:
                # No candidate: fold the tail into the JSON state (close-
                # tag and partial-tag characters cannot flip it) and
                # retain it — the real close tag may not have arrived.
                self._advance_json_state(len(self._buffer))
                return
            self._advance_json_state(end)
            if self._json_in_string:
                self._advance_json_state(end + len(TOOL_CALL_END))
                self._scan_from = end + len(TOOL_CALL_END)
                continue
            self._complete_call(events, self._buffer[:end])
            self._buffer = self._buffer[end + len(TOOL_CALL_END) :]
            self._buffer_pos += end + len(TOOL_CALL_END)
            self._in_tool = False
            self._reset_body_state()
            return

    def _scan_xml(self, events: list[StreamingToolCallEvent]) -> None:
        while True:
            match = _XML_BODY_TOKEN_RE.search(self._buffer, self._scan_from)
            if match is None:
                return  # retained — the body continues
            token = match.group(0)
            if token == "</tool_call>":
                if self._xml_in_value:
                    # Lenient shorthand vs literal content: if the very
                    # next structural token opens a new call, this close
                    # is the terminator; any other structural token means
                    # the value continues and the close is literal. The
                    # lookahead never crosses into the next call.
                    next_token = _XML_BODY_TOKEN_RE.search(
                        self._buffer,
                        match.end(),
                    )
                    if next_token is None:
                        # Undecided — hold; finalize resolves it as the
                        # lenient terminator.
                        self._xml_pending_close = match.start()
                        return
                    if next_token.group(0) != "<tool_call>":
                        self._xml_pending_close = None
                        self._scan_from = match.end()
                        continue
                self._xml_pending_close = None
                self._complete_call(events, self._buffer[: match.start()])
                self._buffer = self._buffer[match.end() :]
                self._buffer_pos += match.end()
                self._in_tool = False
                self._reset_body_state()
                return
            if token == "<tool_call>":
                if self._xml_in_value:
                    # Markup quoted inside a parameter value: literal.
                    self._scan_from = match.end()
                    continue
                self._abandon_as_text(events, match.start())
                return
            if token == "<parameter=":
                self._xml_in_value = True
            elif token in ("</parameter>", "</function>"):
                self._xml_in_value = False
            # ``<function=`` and any other token: structural progress
            # without state change.
            self._scan_from = match.end()
            continue

    def feed(self, chunk: str) -> list[StreamingToolCallEvent]:
        events: list[StreamingToolCallEvent] = []
        base = self._stream_pos
        self._stream_pos += len(chunk)
        if not self._buffer:
            self._buffer_pos = base
        self._buffer += chunk
        while self._buffer:
            if not self._in_tool:
                self._feed_text_state(events)
                if not self._in_tool:
                    break  # emitted everything or holds a resolved tail
            else:
                self._feed_tool_state(events)
                if self._in_tool:
                    break  # body retained, waiting for more
        return events

    def finalize(self) -> list[StreamingToolCallEvent]:
        """Flush held text and resolve pending state at stream end.

        Held ordinary text — including an open tag whose body never
        revealed a format — is delivered literally. An XML block held on
        an undecided close completes as lenient shorthand (the model did
        emit a terminator). A JSON body or an XML body whose terminator
        never arrived is dropped: incomplete calls must not execute.
        """
        events: list[StreamingToolCallEvent] = []
        if self._in_tool:
            if self._format is None:
                self._abandon_as_text(events, len(self._buffer))
            elif self._format == "xml" and self._xml_pending_close is not None:
                self._complete_call(
                    events,
                    self._buffer[: self._xml_pending_close],
                )
            # else: unterminated body — dropped.
        elif self._buffer:
            events.append(
                StreamingToolCallEvent(
                    kind="text",
                    text=self._buffer,
                    position=self._buffer_pos,
                ),
            )
        self._buffer = ""
        self._in_tool = False
        self._reset_body_state()
        return events
