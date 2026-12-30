# -*- coding: utf-8 -*-
"""JSON extraction from LLM responses.

Vendored from Qwen-MM-Plugins commit 077aea6
(src/capabilities/video-memory/skill/script/build_memory/llm_client.py,
``extract_json`` only). License: Apache-2.0; see backend/vendor/NOTICE.md.
Modifications: the surrounding HTTP client is not vendored; the parse
failure is logged instead of printed. ``extract_json`` no longer slices
with ``rfind``; it scans depth-zero starts with ``raw_decode`` and keeps
the longest valid value, so stray prose brackets such as ``[1]`` neither
win the parse nor abort the round, while inner starts stay ignored so a
truncated outer object still raises.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

logger = logging.getLogger("creator.vendor.video_memory")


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


def extract_json(text: str) -> Any:
    """Parse JSON from a model response, tolerating ```json fences and
    surrounding prose."""
    text = text.strip()
    think_end = text.find("</think>")
    if think_end != -1:
        text = text[think_end + len("</think>") :].strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if m:
        text = m.group(1).strip()
    # Surrounding prose may contain stray brackets (e.g. "[1]" or a stray
    # "}" / "]"). Scan with raw_decode from every top-level '{'/'[' start and
    # keep the longest valid JSON value rather than slicing with rfind. Inner
    # starts are ignored so a truncated outer object still raises instead of
    # silently yielding a complete nested fragment.
    decoder = json.JSONDecoder()
    best = None
    best_rank = (-1, -1)
    for i in _depth_zero_starts(text):
        try:
            value, end = decoder.raw_decode(text[i:])
        except (json.JSONDecodeError, RecursionError):
            continue
        rank = (1 if isinstance(value, dict) else 0, end)
        if rank > best_rank:
            best_rank = rank
            best = value
    if best is not None:
        return best
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        logger.warning("JSON parse failed: %s", text[:500])
        raise
