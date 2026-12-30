# -*- coding: utf-8 -*-
"""Session-local transcription and explicit quantities in spoken commands."""

import re

from .scheduler import Speech

_DIGITS = {char: n for n, char in enumerate("一二三四五六七八九", 1)} | {
    "零": 0,
    "〇": 0,
    "两": 2,
}
_TENS = r"[二三四五六七八九]?十[一二三四五六七八九]?"


def count_value(text):
    if text.isdecimal():
        return int(text)
    tens, sep, ones = text.partition("十")
    if sep:
        return _DIGITS.get(tens, 1) * 10 + _DIGITS.get(ones, 0)
    return _DIGITS[text]


def quantity(text, units):
    """Require a single explicit count, without changing the user's words."""
    matches = re.findall(
        r"(?<![\d.零〇一二两三四五六七八九十百千万点第])"
        rf"([1-9]\d{{0,3}}|{_TENS}|[一二两三四五六七八九])"
        rf"\s*({units})",
        text,
        re.I,
    )
    if len(matches) != 1:
        return 0, ""
    value, unit = matches[0]
    return count_value(value), unit


def keypad_groups(text):
    """Keep literal digits and normalize supported spoken number groups."""
    groups = []
    for token in re.findall(r"[0-9]+|[零〇一二两三四五六七八九十百千万亿点]+", text):
        if token.isascii():
            groups.append(token)
        elif all(char in _DIGITS for char in token):
            groups.append("".join(str(_DIGITS[char]) for char in token))
        elif re.fullmatch(_TENS, token):
            groups.append(str(count_value(token)))
    return groups


class ManualTranscript:
    def __init__(self):
        self._snapshot = Speech()

    def update(self, text: str, *, pending=False) -> None:
        if not text.startswith(self._snapshot.text):
            raise ValueError("transcript_is_append_only")
        self._snapshot = Speech(
            text=text,
            stable_end=0 if pending else len(text),
            pending=pending,
        )

    def snapshot(self) -> Speech:
        return self._snapshot

    def clear(self) -> None:
        self._snapshot = Speech()
