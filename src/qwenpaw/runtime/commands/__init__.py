# -*- coding: utf-8 -*-
"""Shared slash syntax and built-in command implementations."""


def split_slash_command(text: str) -> tuple[str, str] | None:
    """Return the normalized command name and the verbatim argument body."""
    text = text.lstrip()
    if not text.startswith("/"):
        return None
    parts = text.split(None, 1)
    name = parts[0][1:].lower()
    return (name, parts[1] if len(parts) > 1 else "") if name else None
