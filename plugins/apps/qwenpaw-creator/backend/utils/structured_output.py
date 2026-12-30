# -*- coding: utf-8 -*-
"""Helpers for extracting structured JSON from model responses."""

from __future__ import annotations

import json
from typing import Any


def _strip_fenced_block(text: str) -> str | None:
    if "```json" in text:
        return text.split("```json", 1)[1].split("```", 1)[0].strip()
    if "```" in text:
        return text.split("```", 1)[1].split("```", 1)[0].strip()
    return None


def _depth_zero_starts(text: str) -> list[int]:
    """Return indices of "["/"{" that open at nesting depth zero.

    Only a top-level bracket can start the real payload. Scanning inner
    brackets too would turn a truncated response (an unterminated outer
    object) into a silently accepted inner fragment.
    """
    starts: list[int] = []
    depth = 0
    in_string = False
    escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            if depth == 0:
                starts.append(index)
            depth += 1
        elif char in "]}" and depth:
            depth -= 1
    return starts


def _find_balanced_json(text: str) -> str:
    pairs = {"{": "}", "[": "]"}
    best = ""
    best_rank = (-1, -1)
    for start in _depth_zero_starts(text):
        stack: list[str] = []
        in_string = False
        escaped = False

        for index in range(start, len(text)):
            char = text[index]

            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue

            if char == '"':
                in_string = True
            elif char in pairs:
                stack.append(pairs[char])
            elif char in "]}" and stack:
                if char != stack[-1]:
                    # A closer of the wrong type can never parse as JSON,
                    # so this start's candidate is dead. Stop here instead
                    # of rescanning to end-of-text for every depth-zero
                    # start, which is O(n^2) on prose like "[1} [1} ...".
                    break
                stack.pop()
                if not stack:
                    candidate = text[start : index + 1]
                    try:
                        parsed = json.loads(candidate)
                    except (json.JSONDecodeError, RecursionError):
                        # Balanced prose brackets such as "[note]" are not
                        # JSON; try the next opening bracket.
                        break
                    # Prefer objects over prose lists such as a "[1]"
                    # citation, then the longest candidate.
                    rank = (
                        1 if isinstance(parsed, dict) else 0,
                        len(candidate),
                    )
                    if rank > best_rank:
                        best_rank = rank
                        best = candidate
                    break

    if best:
        return best
    raise json.JSONDecodeError("No valid JSON object or array found", text, 0)


def extract_json_payload(response_text: str) -> Any:
    """Parse JSON from a plain, fenced, or lightly narrated model response.

    Robustness: when the fenced block is invalid, fall back to a balanced
    bracket scan for the first valid JSON in the whole text, so a slightly
    malformed code block does not fail the entire round (the model body
    often contains valid JSON anyway).
    """
    fenced = _strip_fenced_block(response_text)
    if fenced is not None:
        try:
            return json.loads(fenced)
        except json.JSONDecodeError:
            # Invalid inside the fence: balanced-scan the fenced fragment
            # first, then fall back to scanning the whole text.
            try:
                return json.loads(_find_balanced_json(fenced))
            except json.JSONDecodeError:
                pass

    try:
        return json.loads(response_text.strip())
    except json.JSONDecodeError:
        return json.loads(_find_balanced_json(response_text))
