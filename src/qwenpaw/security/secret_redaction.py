# -*- coding: utf-8 -*-
"""Mask likely credentials in user-visible text and tool data."""

from __future__ import annotations

import json
import re
from collections import Counter
from math import log2
from typing import Any, Callable

REDACTED = "[REDACTED]"

_TOKEN_CHARS = r"A-Za-z0-9_.~+/-"
_TOKEN = re.compile(rf"[{_TOKEN_CHARS}]{{4,}}")
_OPEN_TOKEN = re.compile(rf"(?<![{_TOKEN_CHARS}])[{_TOKEN_CHARS}]+\Z")
_CONTEXT_LENGTH = 96
_FIELD_NAME = (
    r"(?:[a-z0-9]+[_-])*"
    r"(?:api[ _-]?key|(?:access|refresh|auth|bot|session)[ _-]?token|"
    r"token|password|passwd|secret|authorization)"
)
_SECRET_FIELD = re.compile(_FIELD_NAME, re.IGNORECASE)
_VALUE_CONTEXT = re.compile(
    rf"(?:\b{_FIELD_NAME}[\"']?\s*[:=]\s*[\"'`]?"
    r"(?:\s*(?:Bearer|Basic)\s+)?|\bBearer\s+)\Z",
    re.IGNORECASE,
)
_KEY_PREFIX = r"(?:sk-|nvapi-|as_sk_|gh[pousr]_|github_pat_|xox[baprs]-|AIza)"
_KNOWN_SECRET = re.compile(
    rf"(?<![A-Za-z0-9_-])(?:{_KEY_PREFIX}[A-Za-z0-9_-]{{8,}}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9_-])"
    r"|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)",
)
_INCOMPLETE_KEY = re.compile(rf"(?<![A-Za-z0-9_-]){_KEY_PREFIX}[A-Za-z0-9_-]*")
_OPAQUE_TOKEN = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{32,}")
_HEX_ID = re.compile(r"[A-Fa-f0-9-]+")


def _mask_opaque_token(match: re.Match[str]) -> str:
    token = match.group()
    # Preserve hashes and UUIDs. Require mixed-case alphanumerics to avoid
    # masking long command names, paths, and ordinary numeric identifiers.
    if _HEX_ID.fullmatch(token) or not (
        re.search(r"[A-Z]", token)
        and re.search(r"[a-z]", token)
        and re.search(r"[0-9]", token)
    ):
        return token
    counts = Counter(token)
    entropy = log2(len(token)) - sum(
        count * log2(count) for count in counts.values()
    ) / len(token)
    return REDACTED if entropy >= 4.25 else token


def _redact_text(text: str, context: str = "") -> str:
    def mask(match: re.Match[str]) -> str:
        token = match.group()
        start = match.start()
        before = (context + text[max(0, start - _CONTEXT_LENGTH) : start])[
            -_CONTEXT_LENGTH:
        ]
        value = token.rstrip(".")
        if (
            value
            and value.lower() not in {"bearer", "basic"}
            and _VALUE_CONTEXT.search(before)
        ):
            return REDACTED + token[len(value) :]
        return _OPAQUE_TOKEN.sub(
            _mask_opaque_token,
            _KNOWN_SECRET.sub(REDACTED, token),
        )

    return _TOKEN.sub(mask, text)


def redact_text(text: str, *, partial: bool = False) -> str:
    """Mask text, withholding any unfinished token in a live snapshot."""
    if partial and (tail := _OPEN_TOKEN.search(text)):
        text = text[: tail.start()]
    return _redact_text(text)


class SecretTextStream:
    """Emit safe text deltas while retaining the current unfinished token."""

    def __init__(self) -> None:
        self._pending: list[str] = []
        self._context = ""

    def push(self, text: str) -> str:
        if not text:
            return ""
        tail = _OPEN_TOKEN.search(text)
        end = tail.start() if tail else len(text)
        if not end:
            self._pending.append(text)
            return ""
        complete = "".join(self._pending) + text[:end]
        result = _redact_text(complete, self._context)
        self._context = (self._context + complete)[-_CONTEXT_LENGTH:]
        self._pending = [text[end:]] if tail else []
        return result

    def finish(self) -> str:
        result = _redact_text("".join(self._pending), self._context)
        self._pending = []
        self._context = ""
        return result

    def pending_text(self) -> Callable[[], str] | None:
        """Capture the unfinished word for a channel that closes early."""
        if not self._pending:
            return None
        fragments, end, context = (
            self._pending,
            len(self._pending),
            self._context,
        )

        def render() -> str:
            partial = _INCOMPLETE_KEY.sub(REDACTED, "".join(fragments[:end]))
            return _redact_text(partial, context)

        return render


def redact_tool_data(value: Any, *, partial: bool = False) -> Any:
    """Mask structured tool text while preserving the media source."""
    if isinstance(value, str):
        return redact_text(value, partial=partial)
    if isinstance(value, list):
        return [redact_tool_data(item, partial=partial) for item in value]
    if not isinstance(value, dict):
        return value

    data = {}
    for key, item in value.items():
        if key == "source" and value.get("type") in (
            "data",
            "image",
            "audio",
            "video",
            "file",
        ):
            data[key] = item
        elif (
            isinstance(key, str)
            and _SECRET_FIELD.fullmatch(key)
            and isinstance(item, str)
            and item.strip("*")
        ):
            data[key] = REDACTED
        else:
            data[key] = redact_tool_data(
                item,
                partial=partial
                and (
                    not isinstance(item, str)
                    or key in {"text", "output", "stdout", "stderr"}
                ),
            )
    return data


def redact_tool_value(value: Any, *, partial: bool = False) -> Any:
    """Redact a tool value, including JSON carried inside a string."""
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            structured = json.loads(value)
            safe = redact_tool_data(structured, partial=partial)
            if safe == structured:
                return value
            return json.dumps(safe, ensure_ascii=False)
        except (ValueError, RecursionError):
            return redact_text(value, partial=partial)
    return redact_tool_data(value, partial=partial)
