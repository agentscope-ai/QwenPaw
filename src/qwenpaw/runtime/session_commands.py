# -*- coding: utf-8 -*-
"""Shared slash syntax for authored session inputs and queue controls."""

from __future__ import annotations

import re
from string import ascii_uppercase

SESSION_COMMAND_INTENTS = {
    "sendnow": "interrupt",
    "cancel": "cancel",
    "steer": "steer",
    "queue": "follow_up",
    "stop": "stop",
}


def split_slash_command(text: str) -> tuple[str, str] | None:
    """Return the normalized command name and the verbatim argument body."""
    text = text.lstrip()
    if not text.startswith("/"):
        return None
    parts = text.split(None, 1)
    name = parts[0][1:].lower()
    return (name, parts[1] if len(parts) > 1 else "") if name else None


_NUMERIC_LIMIT = 999
_GENERATION_SIZE = 99


def session_command(query: str) -> tuple[str, str] | None:
    command = split_slash_command(query)
    if command and command[0] in SESSION_COMMAND_INTENTS:
        return command
    return None


def queue_label(number: int) -> str:
    """Show 1…999, A1…A99, B1…Z99, AA1… without reusing a label."""
    if number <= _NUMERIC_LIMIT:
        return str(number)
    generation, index = divmod(number - _NUMERIC_LIMIT - 1, _GENERATION_SIZE)
    generation += 1
    prefix = ""
    while generation:
        generation, letter = divmod(generation - 1, len(ascii_uppercase))
        prefix = ascii_uppercase[letter] + prefix
    return f"{prefix}{index + 1}"


def _queue_number(arg: str) -> int | None:
    if not arg.startswith("#"):
        return None
    value = arg[1:]
    if len(value) > 18 or not value.isascii():
        return None
    if value.isdigit():
        number = int(value)
        return number if 1 <= number <= _NUMERIC_LIMIT else None
    match = re.fullmatch(r"([A-Z]+)([1-9][0-9]?)", value.upper())
    if not match:
        return None
    generation = 0
    for letter in match[1]:
        generation *= len(ascii_uppercase)
        generation += ascii_uppercase.index(letter) + 1
    return _NUMERIC_LIMIT + (generation - 1) * _GENERATION_SIZE + int(match[2])


def queue_control(
    command: tuple[str, str] | None,
    rich: bool = False,
) -> tuple[str, int | None] | None:
    """Distinguish operations on waiting work from content sent to the model."""
    if not command:
        return None
    name, body = command
    arg = body.strip()
    if name == "queue" and not arg and not rich:
        return "list", None
    if name in ("stop", "cancel") and arg == "all":
        if rich:
            return "invalid", None
        return ("stop_all" if name == "stop" else "cancel"), None
    if name == "cancel" or (name == "sendnow" and arg.startswith("#")):
        number = None if rich else _queue_number(arg)
        if number is not None:
            return ("cancel" if name == "cancel" else "promote"), number
        return "invalid", None
    return None


def parse_session_command(text: str, rich: bool = False) -> dict | None:
    """Parse a command for the current session, including non-text content.

    Return None for ordinary input and unrelated slash commands. A native
    channel resolves cross-session Stop targets against its own address book.
    """
    command = session_command(text.strip())
    if not command:
        return None
    control = queue_control(command, rich)
    if control:
        action, number = control
        if number is not None:
            return {"action": action, "label": queue_label(number)}
        return {"action": "cancel_all" if action == "cancel" else action}

    name, body = command
    if name == "stop":
        return {"action": "invalid" if body or rich else "stop"}
    if not body and not rich:
        return {"action": "invalid"}
    return {"action": SESSION_COMMAND_INTENTS[name], "text": body}
