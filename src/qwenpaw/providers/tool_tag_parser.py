# -*- coding: utf-8 -*-
"""Parse special tags from model-generated text.

Handles ``<think>...</think>`` (reasoning) and
``<tool_call>...</tool_call>`` (function calling) tags that local models
like Qwen3-Instruct embed in their raw text output.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from io import StringIO
from typing import Iterator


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


_OPEN = re.compile(r"<tool_call>\s*(?=[{\[]|<function=)")
_JSON_TOKEN = re.compile(r'\\.|"|</tool_call>|<tool_call>', re.DOTALL)
_ENVELOPE = re.compile(r"</?tool_call>")
_XML_END = re.compile(r"\s*</tool_call>")
_XML_TOKEN = re.compile(
    r"<tool_call>\s*<function=([^<>]*)>|<parameter=([^<>]*)>"
    r"|</parameter>|</function>|</tool_call>"
    r"|<tool_call>\s*(?=[{\[])",
)


@dataclass
class _Span:
    """An unfinished body has no end. A superseded opener is literal."""

    start: int
    end: int | None
    call: ParsedToolCall | None = None
    literal: bool = False


def _call(name: str, arguments: dict) -> ParsedToolCall:
    return ParsedToolCall(
        id=_generate_call_id(),
        name=name,
        arguments=arguments,
        raw_arguments=json.dumps(
            arguments,
            ensure_ascii=False,
            allow_nan=False,
        ),
    )


def _parse_json_tool_call(body: str) -> ParsedToolCall | None:
    """A malformed JSON body must never be reinterpreted as XML."""
    try:
        data = json.loads(body)
        if not isinstance(data, dict):
            return None
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            return None
        arguments = data.get("arguments", {})
        if isinstance(arguments, str):
            arguments = json.loads(arguments)
        if not isinstance(arguments, dict):
            return None
        return _call(name, arguments)
    except (ValueError, RecursionError):
        return None


@dataclass
class _XmlFunction:
    """Offsets of this function's own parameters and possible terminators."""

    name: str
    body: int
    params: list[tuple[re.Match[str], int | None]] = field(
        default_factory=list,
    )
    close: int | None = None
    shorthand: int | None = None

    @property
    def in_parameter(self) -> bool:
        return bool(self.params) and self.params[-1][1] is None

    def span(self, text: str, start: int) -> _Span:
        end = self.close
        if end is not None:
            tail = end + len("</function>")
            match = _ENVELOPE.search(text, tail)
            if not match:
                return _Span(start, None)
            if match.group() == TOOL_CALL_START:
                return _Span(start, match.start(), literal=True)
            stop = match.end()
            if text[tail : match.start()].strip():
                return _Span(start, stop)
        elif self.shorthand is not None:
            end = self.shorthand
            stop = end + len(TOOL_CALL_END)
        else:
            return _Span(start, None)

        params = self.params
        prefix = text[self.body : params[0][0].start() if params else end]
        if (
            not self.name
            or prefix.strip()
            or (not params and self.close is None)
        ):
            return _Span(start, stop)

        arguments = {}
        for i, (param, close) in enumerate(params):
            key = param[2].strip()
            if not key:
                return _Span(start, stop)
            until = params[i + 1][0].start() if i + 1 < len(params) else end
            if close is None:
                value = text[param.end() : until].strip()
            else:
                if text[close + len("</parameter>") : until].strip():
                    return _Span(start, stop)
                # Drop framing lines, preserving indentation in the value.
                value = re.sub(
                    r"\r?\n[ \t]*\Z|^\r?\n",
                    "",
                    text[param.end() : close],
                )
            arguments[key] = value
        return _Span(start, stop, _call(self.name, arguments))


def _xml_function(
    text: str,
    start: int,
    nested: dict[int, _XmlFunction] | None,
) -> _XmlFunction | None:
    """Match one function, skipping complete examples in its parameters.

    With shorthand XML a following function might be a sibling. Remember
    its boundaries during finalization so it won't need scanning again.
    """
    if nested is not None and start in nested:
        return nested.pop(start)
    opening = _XML_TOKEN.match(text, start)
    if not opening or opening[1] is None:
        return None
    outer = _XmlFunction(opening[1].strip(), opening.end())
    stack = [outer]
    cursor = opening.end()
    while stack and (token := _XML_TOKEN.search(text, cursor)):
        cursor = token.end()
        current = stack[-1]
        if token[1] is not None:
            child = _XmlFunction(token[1].strip(), cursor)
            if nested is not None:
                nested[token.start()] = child
            stack.append(child)
        elif token.group().startswith(TOOL_CALL_START):
            # Only a complete JSON example can own delimiters in a value.
            try:
                _, end = json.JSONDecoder().raw_decode(text, cursor)
                if close := _XML_END.match(text, end):
                    cursor = close.end()
            except (ValueError, RecursionError):
                pass
        elif token[2] is not None:
            # A new parameter also ends the previous shorthand value.
            current.params.append((token, None))
            current.shorthand = None
        elif token.group() == "</parameter>":
            if current.in_parameter:
                current.params[-1] = (current.params[-1][0], token.start())
            current.shorthand = None
        elif token.group() == "</function>":
            if not current.in_parameter or _XML_END.match(text, cursor):
                stack.pop().close = token.start()
        elif current.shorthand is None:
            if nested is None:
                break
            current.shorthand = token.start()
    return outer


def _parse_span(
    text: str,
    match: re.Match[str],
    nested: dict[int, _XmlFunction] | None = None,
) -> _Span:
    """Identify the boundary before independently validating the payload."""
    start, body = match.span()
    if text[body] == "<":
        func = _xml_function(text, start, nested)
        return func.span(text, start) if func else _Span(start, None)
    quoted = False
    for token in _JSON_TOKEN.finditer(text, body):
        value = token.group()
        if value == '"':
            quoted = not quoted
        elif not quoted and value == TOOL_CALL_END:
            call = _parse_json_tool_call(text[body : token.start()])
            return _Span(start, token.end(), call)
        elif not quoted and value == TOOL_CALL_START:
            return _Span(start, token.start(), literal=True)
    return _Span(start, None)


_FENCE = re.compile(
    r"^([ \t]*(?:(?:>|(?:[-+*]|\d+[.)])(?=[ \t]))[ \t]*)*)(`{3,}|~{3,})",
)
_INLINE = re.compile(r"(?<!\\)(\\*)(`+)")
_QUOTED_OR_INDENTED = re.compile(
    r"^(?: {0,3}(?:[-+*]|\d+[.)]) )*(?: {4}| {0,3}[>\t])",
)


def _fence_marker(line: str) -> re.Match[str] | None:
    """A backtick fence cannot contain backticks in its info string."""
    match = _FENCE.match(line)
    if match and match[2].startswith("`") and "`" in line[match.end() :]:
        return None
    return match


class _CodeContext:
    """Recognize common Markdown examples before interpreting a tag.

    Inspect only prose, once per line or possible opener. A delimiter run
    split across deltas is complete by the time a tag can start.
    """

    def __init__(self) -> None:
        self._line = StringIO()
        self._fence: tuple[int, str, int] | None = None
        self._ticks = 0

    def append(self, prose: str) -> None:
        if "\n" not in prose:
            self._line.write(prose)
            return
        lines = prose.split("\n")
        lines[0] = self._line.getvalue() + lines[0]
        for line in lines[:-1]:
            if marker := _fence_marker(line):
                self._scan_fence(marker)
            elif not self._fence:
                self._scan_inline(line)
        self._line = StringIO()
        self._line.write(lines[-1])

    def protects_tag(self) -> bool:
        """A tag counts as a non-whitespace character on this line."""
        if self._fence:
            return True
        prefix = self._line.getvalue()
        # A closing backtick run later on this line can make it inline code.
        # Protect the tag now, but only open fences on complete lines.
        if _fence_marker(prefix):
            return True
        self._scan_inline(prefix + "<")
        self._line = StringIO()
        protected = _QUOTED_OR_INDENTED.match(prefix)
        self._line.write("    x" if protected else "x")
        escaped = (len(prefix) - len(prefix.rstrip("\\"))) % 2
        return bool(protected or self._ticks or escaped)

    def _scan_fence(self, match: re.Match[str]) -> None:
        prefix, marker = match.groups()
        depth = prefix.count(">")
        margin = prefix.rsplit(">", 1)[-1]
        if depth:
            margin = margin.removeprefix(" ")
        indent = len(margin.expandtabs(4))
        if self._fence is None:
            # Lists continue under their marker. A normal fence permits
            # up to three spaces of indentation on either delimiter.
            base = indent if margin.strip() or indent >= 4 else 0
            self._fence = depth, marker, base
            self._ticks = 0
            return

        # A quoted, listed or indented example cannot close an outer fence.
        opening_depth, opening_marker, base = self._fence
        if (
            depth == opening_depth
            and not prefix.strip(" >\t")
            and base <= indent <= base + 3
            and marker.startswith(opening_marker)
            and not match.string[match.end() :].strip()
        ):
            self._fence = None

    def _scan_inline(self, line: str) -> None:
        if not line.strip():
            self._ticks = 0
        elif "`" in line:
            for slashes, ticks in _INLINE.findall(line):
                if not self._ticks:
                    # Backslashes can escape an opener, never a closer.
                    self._ticks = len(ticks) - len(slashes) % 2
                elif len(ticks) == self._ticks:
                    self._ticks = 0


def _spans(
    text: str,
    code: _CodeContext,
    final: bool,
) -> Iterator[_Span]:
    """Use the same boundaries for streaming, finalization and whole text."""
    nested: dict[int, _XmlFunction] | None = {} if final else None
    cursor = 0
    while match := _OPEN.search(text, cursor):
        start = match.start()
        code.append(text[cursor:start])
        if code.protects_tag():
            span = _Span(start, start + len(TOOL_CALL_START), literal=True)
        else:
            span = _parse_span(text, match, nested)
        if span.literal:
            code.append(text[start : span.end])
        yield span
        if span.end is None:
            return
        cursor = span.end


def parse_tool_calls_from_text(text: str) -> TextWithToolCalls:
    """Extract complete calls, preserving a trailing partial body for callers."""
    spans = [s for s in _spans(text, _CodeContext(), True) if not s.literal]
    result = TextWithToolCalls()
    cursor = 0
    for span in spans:
        if span.end is None:
            break
        if span.call:
            result.tool_calls.append(span.call)
        cursor = span.end
    partial = text.find(TOOL_CALL_START, cursor)
    if spans and spans[-1].end is None:
        partial = spans[-1].start
    elif partial >= 0:
        code = _CodeContext()
        code.append(text[cursor:partial])
        if TOOL_CALL_END in text[partial:] or code.protects_tag():
            partial = -1
    if partial >= 0:
        result.has_open_tag = True
        result.partial_tool_text = text[partial + len(TOOL_CALL_START) :]
        text = text[:partial]
    if cursor:
        result.text_before = text[: spans[0].start].rstrip()
        result.text_after = text[cursor:].strip()
    else:
        result.text_before = text.rstrip() if result.has_open_tag else text
    return result


def _partial_start(text: str, cursor: int = 0) -> int:
    """Keep a possible opener, including the start of an XML function."""
    start = text.rfind(TOOL_CALL_START, cursor)
    if start >= 0:
        body = text[start + len(TOOL_CALL_START) :].lstrip()
        if "<function=".startswith(body):
            return start
    start = text.rfind("<", cursor)
    if start >= 0 and TOOL_CALL_START.startswith(text[start:]):
        return start
    return len(text)


class StreamingToolCallParser:
    """Stream prose and validated calls in one text or thinking channel.

    Most calls finish at the first closing tag. Only ambiguous boundaries
    (quoted tags or shorthand XML) need the remainder of the turn.
    """

    def __init__(self) -> None:
        self._code = _CodeContext()
        self._tail = ""
        self._body = StringIO()
        self._deferred: list[tuple[int, str]] = []

    def feed(
        self,
        chunk: str,
        sequence: int,
    ) -> Iterator[str | tuple[int, ParsedToolCall]]:
        """Emit each call with the sequence number of its closing delta."""
        if self._deferred:
            self._deferred.append((sequence, chunk))
            return

        text = self._tail + chunk
        if self._body.tell():
            self._body.write(chunk)
            if TOOL_CALL_END not in text:
                self._tail = text[-(len(TOOL_CALL_END) - 1) :]
                return
            text = self._body.getvalue()
            self._body = StringIO()

        cursor = 0
        for span in _spans(text, self._code, False):
            start = span.start
            if start > cursor:
                yield text[cursor:start]
            if span.end is None:
                if TOOL_CALL_END in text[start:]:
                    self._deferred.append((sequence, text[start:]))
                else:
                    self._body.write(text[start:])
                    self._tail = text[-(len(TOOL_CALL_END) - 1) :]
                return
            cursor = span.end
            if span.literal:
                yield text[start:cursor]
            elif span.call:
                yield sequence, span.call

        stop = _partial_start(text, cursor)
        self._tail = text[stop:]
        if stop > cursor:
            self._code.append(text[cursor:stop])
            yield text[cursor:stop]

    def finalize(self) -> Iterator[str | tuple[int, ParsedToolCall]]:
        """Resolve ambiguous delimiters. Never emit an unfinished body."""
        if not self._deferred:
            if self._tail and not self._body.tell():
                yield self._tail
            return

        text = "".join(chunk for _, chunk in self._deferred)
        cursor = 0
        chunks = iter(self._deferred)
        sequence, chunk = next(chunks)
        end = len(chunk)
        for span in _spans(text, self._code, True):
            if span.literal:
                continue
            if cursor < span.start:
                yield text[cursor : span.start]
            if span.end is None:
                return
            cursor = span.end
            if span.call:
                while end < cursor:
                    sequence, chunk = next(chunks)
                    end += len(chunk)
                yield sequence, span.call
        if cursor < len(text):
            yield text[cursor:]
