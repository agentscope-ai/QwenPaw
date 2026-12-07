# -*- coding: utf-8 -*-
"""Check a proposed read-only continuation against this turn's tool receipts."""

import json
import re

from agentscope.message import TextBlock

from ..app.chats.harness_history import is_continuation
from ..constant import (
    LOOP_CONTINUATION_MESSAGE_TAG,
    QWENPAW_MESSAGE_TAG_KEY,
)
from .context.scroll.serialize import strip_headline


_FILENAME = re.compile(
    r"(?<![\w./:@-])(?:[\w-]+/)*[\w-]+(?:\.[\w-]+)+(?![\w/-])",
    re.ASCII,
)


def _text(blocks):
    if isinstance(blocks, str):
        return blocks
    return "\n".join(block.text for block in blocks if block.type == "text")


def _object(text):
    try:
        obj = json.loads(text)
    except (ValueError, TypeError):
        return {}
    return obj if isinstance(obj, dict) else {}


def include_file_read_status(messages, user_id):
    """Keep file read status on the wire when formatters emit only the output."""
    active = False
    for index, message in enumerate(messages):
        if message.role == "user":
            tag = (message.metadata or {}).get(QWENPAW_MESSAGE_TAG_KEY)
            if tag != LOOP_CONTINUATION_MESSAGE_TAG:
                active = message.id == user_id
            continue
        if not active or message.role != "assistant":
            continue
        content = list(message.content)
        changed = False
        for i, block in enumerate(content):
            if (
                block.type != "tool_result"
                or block.name != "read_file"
                or block.state not in ("success", "error")
            ):
                continue
            header = f"QwenPaw read_file status: {block.state}\nOutput:\n"
            if isinstance(block.output, str):
                output = header + block.output
            elif block.output and block.output[0].type == "text":
                first, *rest = block.output
                output = [
                    first.model_copy(update={"text": header + first.text}),
                    *rest,
                ]
            else:
                output = [TextBlock(text=header), *block.output]
            content[i] = block.model_copy(update={"output": output})
            changed = True
        if changed:
            messages[index] = message.model_copy(update={"content": content})


def _paired_results(messages):
    calls = {}
    results = []
    for message in messages:
        if message.role == "user":
            # Another instruction or gate supersedes this decision.
            return None
        if message.role != "assistant":
            continue
        for block in message.content:
            if block.type == "tool_call":
                calls[(block.id, block.name)] = _object(block.input)
            elif block.type == "tool_result":
                if block.state not in ("success", "error"):
                    return None
                args = calls.pop((block.id, block.name), None)
                if args is not None:
                    results.append((args, block))
    return None if calls else results


def _search_in_progress(current, answer, pairs):
    # For a scoped, non-resume request a filename lookup may be the entire
    # task. Only reconcile an announced, still-pending search for that name.
    last = max(
        (
            i
            for i, b in enumerate(answer.content)
            if b.type in ("tool_call", "tool_result")
        ),
        default=-1,
    )
    proposed = strip_headline(_text(answer.content[last + 1 :])) or ""
    if not re.search(
        r"(?:正在|马上|现在开始|接下来将)(?:查找|寻找|查阅|检查|读取|搜索)|"
        r"\b(?:searching|looking for|about to (?:check|read))\b",
        proposed,
        re.I,
    ):
        return None
    names = set(_FILENAME.findall(current)).intersection(
        _FILENAME.findall(proposed)
    )
    already_read = {
        args.get("file_path")
        for args, block in pairs
        if block.name == "read_file" and isinstance(args.get("file_path"), str)
    }
    found = []
    for _, block in pairs:
        if block.name == "glob_search" and block.state == "success":
            for path in _text(block.output).splitlines():
                name = path.removeprefix("./")
                if name in names and name not in already_read:
                    found.append((name, block.id[:100]))
    if found:
        return (
            "These paths were already located. Report the location if that was "
            "all the user requested, or perform the requested content check "
            "before pausing. Defer everything else as agreed.\n"
            + json.dumps(found[:4])
        )
    return None


def scoped_search_reminder(context, user_id, answer):
    """Reconcile a pending named search on a scoped substep before pausing."""
    start = next(
        (
            i
            for i, msg in enumerate(context)
            if msg.role == "user" and msg.id == user_id
        ),
        None,
    )
    if start is None:
        return None
    current = _text(context[start].content)
    if is_continuation(current):
        # A free-standing receipt review at natural completion produces a
        # second visible answer, with a synthetic user message as its prompt.
        return None
    pairs = _paired_results(context[start + 1 :])
    if pairs is not None:
        return _search_in_progress(current, answer, pairs)
    return None
