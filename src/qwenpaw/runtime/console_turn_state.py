# -*- coding: utf-8 -*-
"""Durable Console answers, turn status and last-turn regeneration."""

from __future__ import annotations

from typing import Any
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

from ..constant import (
    QWENPAW_MESSAGE_TAG_KEY,
    STEERING_HISTORY,
    TASK_NOTIFICATION_MESSAGE_TAG,
)
from .steering_history import authored_corrections

CLIENT_ID = "qwenpaw_client_message_id"
TURN_STATE = "qwenpaw_turn_state"
REGENERATE_FROM = "qwenpaw_regenerate_from"


def remember_review_answer(data: dict, text: str) -> None:
    """Append one independently published assistant turn."""
    from agentscope.message import Msg, TextBlock

    context = data.setdefault("state", {}).setdefault("context", [])
    reply = Msg(
        name="assistant",
        role="assistant",
        content=[TextBlock(text=text)],
        metadata={QWENPAW_MESSAGE_TAG_KEY: TASK_NOTIFICATION_MESSAGE_TAG},
    )
    context.append(reply.model_dump(mode="json"))


def repair_invalid_history_images(data: dict) -> None:
    """Quarantine undecodable local image blocks, without deleting files.

    Old failed turns may already contain damaged uploads. Keeping such blocks
    in model context makes every later request fail before it can respond.
    Preserve their source metadata and replace only the unusable model block
    with an explicit notice. Remote images are never fetched here.
    """
    from PIL import Image

    for message in (data.get("state") or {}).get("context") or []:
        content = message.get("content")
        if message.get("role") != "user" or not isinstance(content, list):
            continue
        for index, block in enumerate(content):
            source = block.get("source") or {}
            if not str(source.get("media_type", "")).startswith("image/"):
                continue
            parsed = urlparse(str(source.get("url", "")))
            if parsed.scheme != "file":
                continue
            # Preserve UNC authorities and let the host platform handle drive
            # letters and percent escapes (decode exactly once).
            uri_path = parsed.path
            if parsed.netloc and parsed.netloc.lower() != "localhost":
                uri_path = f"//{parsed.netloc}{uri_path}"
            path = Path(url2pathname(uri_path))
            if not path.is_file():
                continue
            try:
                with Image.open(path) as image:
                    image.verify()
            except (OSError, SyntaxError, ValueError):
                metadata = message.get("metadata") or {}
                message["metadata"] = metadata
                metadata.setdefault("qwenpaw_invalid_images", []).append(block)
                content[index] = {
                    "type": "text",
                    "text": (
                        "[An earlier image attachment is damaged. "
                        "Ask the user to upload it again.]"
                    ),
                }


def stamp_console_turn(
    data: dict,
    request: Any,
    status: str,
    error: BaseException | None = None,
) -> None:
    """Keep terminal status with its user turn, including empty responses."""
    if getattr(request, "channel", None) != "console":
        return
    inputs = getattr(request, "input", None) or []
    metadata = getattr(inputs[0], "metadata", None) if inputs else None
    client_id = (metadata or {}).get(CLIENT_ID)
    if not client_id:
        return
    context = (data.get("state") or {}).get("context") or []
    for message in reversed(context):
        meta = message.get("metadata") or {}
        if message.get("role") == "user" and meta.get(CLIENT_ID) == client_id:
            terminal = {"status": status}
            if status == "failed" and error is not None:
                terminal["error"] = {
                    "code": type(error).__name__,
                    "message": str(error),
                }
            message["metadata"] = {**meta, TURN_STATE: terminal}
            return


def _handoff(message: dict) -> str | None:
    """The hand-off that a saved message was written with, if any."""
    from ..agents.react_agent import HARNESS_HANDOFF_KEY

    return (message.get("metadata") or {}).get(HARNESS_HANDOFF_KEY)


def _remove_handoff(context: list[dict]) -> None:
    """Remove the hand-off written for the turn just cut off the end."""
    # The turn was handed what other Harnesses had done before it. The
    # built-in agent is handed that again with the replacement, so the copy
    # written for this turn goes with the turn. What a plugin put in front of
    # the turn's input was saved after that copy. It stays.
    end = len(context)
    while end and (
        context[end - 1].get("name") == "system"
        and context[end - 1].get("role") == "user"
    ):
        end -= 1
    batch = _handoff(context[end - 1]) if end else None
    start = end
    while batch and start and _handoff(context[start - 1]) == batch:
        start -= 1
    del context[start:end]


def drop_handoff(data: dict, batch: str) -> None:
    """Take the hand-off a turn was written with out of the state it saved.

    A turn that did not complete has passed nothing on: the built-in agent
    is handed the same turns again with its next one.
    """
    state = data.get("state") or {}
    context = state.get("context") or []
    kept = [message for message in context if _handoff(message) != batch]
    if len(kept) < len(context):
        state["context"] = kept
        # The scroll is rebuilt, as it is when a turn is regenerated.
        data.pop("scroll", None)


def prepare_console_regeneration(
    data: dict,
    request: Any,
    whole_turn: bool = False,
) -> None:
    """Rewind only the explicitly requested last user turn, in memory.

    Nothing is written until the replacement succeeds. Never infer a target
    from matching text: identical consecutive user messages are legitimate.
    With ``whole_turn`` the target is the turn's question, also where a
    correction followed it: a Harness answers the turn again from there.
    """
    target = (getattr(request, "request_context", None) or {}).get(
        REGENERATE_FROM,
    )
    if not target:
        return
    if getattr(request, "channel", None) != "console":
        raise ValueError("Regeneration is only supported for console chats")
    state = data.get("state") or {}
    context = state.get("context") or []
    for index in range(len(context) - 1, -1, -1):
        message = context[index]
        metadata = message.get("metadata") or {}
        authored = authored_corrections(metadata)
        content = message.get("content") or []
        if message.get("role") == "assistant" and authored and not whole_turn:
            for offset in range(len(content) - 1, -1, -1):
                block = content[offset]
                original = (
                    authored.get(block.get("id"))
                    if block.get("type") == "hint"
                    else None
                )
                if original is None:
                    continue
                if not _matches_regeneration_target(original, target):
                    raise ValueError(
                        "The regeneration target is no longer the last turn",
                    )
                # Keep prior tools and corrections. The incoming request supplies
                # this user input once, after the retained assistant prefix.
                prefix = content[:offset]
                prefix_ids = {part.get("id") for part in prefix}
                retained = {
                    key: value
                    for key, value in authored.items()
                    if key in prefix_ids
                }
                state["context"] = context[:index]
                if prefix:
                    state["context"].append(
                        {
                            **message,
                            "content": prefix,
                            "metadata": {
                                **metadata,
                                STEERING_HISTORY: retained,
                            },
                        },
                    )
                data.pop("scroll", None)
                return
        if message.get("role") != "user":
            continue
        if not _matches_regeneration_target(message, target):
            raise ValueError(
                "The regeneration target is no longer the last turn",
            )
        state["context"] = context[:index]
        # Only a turn the built-in agent saved itself was handed history.
        if not metadata.get("third_party_backend"):
            _remove_handoff(state["context"])
        # Scroll bookkeeping is derived from the context. Rebuild it rather
        # than retaining removed response IDs or a summary of that response.
        data.pop("scroll", None)
        return
    raise ValueError("The regeneration target was not found")


def rewind_legacy_harness_turn(data: dict, turn: list[dict] | None) -> bool:
    """Take a Harness turn saved before questions kept their ids off the end.

    ``turn`` is what that turn added to the context when it ended. False, with
    the context unchanged, when it is no such turn or no longer ends it.
    """
    if not turn:
        return False

    def backend(message):
        return (message.get("metadata") or {}).get("third_party_backend")

    # Such a turn is the question, then only what its Harness answered.
    asked, *replies = turn
    legacy = (
        asked.get("role") == "user"
        and backend(asked)
        and not asked["metadata"].get(CLIENT_ID)
        and all(
            reply.get("role") != "user" and backend(reply) == backend(asked)
            for reply in replies
        )
    )
    context = (data.get("state") or {}).get("context") or []
    if not legacy or context[-len(turn) :] != turn:
        return False
    del context[-len(turn) :]
    # The scroll is rebuilt, as it is when ids find the turn.
    data.pop("scroll", None)
    return True


def _matches_regeneration_target(message, target):
    if isinstance(target, dict):
        return message.get("id") == target.get("message_id")
    return (message.get("metadata") or {}).get(CLIENT_ID) == target
