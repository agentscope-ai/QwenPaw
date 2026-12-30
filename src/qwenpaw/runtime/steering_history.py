# -*- coding: utf-8 -*-
"""Project AgentScope steering hints back to their original authored messages."""

from ..constant import STEERING_HISTORY
from ..schemas import ImageContent, Message, TextContent
from .message_convert import ModelInput


def correction_record(message: Message) -> dict:
    """Preserve authored blocks if the model sees a different representation."""
    record = {"id": message.id, "metadata": message.metadata}
    # A prepared input can have plain text on both sides but different
    # content. Its model-only context must never become the authored text.
    if isinstance(message, ModelInput) or not all(
        isinstance(part, TextContent) and part == TextContent(text=part.text)
        for part in message.content
    ):
        record["content"] = [
            part.model_dump(mode="json", exclude_none=True)
            for part in message.content
        ]
    return record


def authored_corrections(metadata):
    """Read the host's history records keyed by the actual SDK hint ID."""
    records = (metadata or {}).get(STEERING_HISTORY)
    return records if isinstance(records, dict) else {}


def split_authored_blocks(blocks, records):
    """Split live SDK blocks or their serialized history at authored hints."""
    start = 0
    for index, block in enumerate(blocks):
        serialized = isinstance(block, dict)
        kind = (
            block.get("type") if serialized else getattr(block, "type", None)
        )
        if kind != "hint":
            continue
        ident = block.get("id") if serialized else block.id
        if (
            not isinstance(ident, str)
            or (record := records.get(ident)) is None
        ):
            continue
        if start < index:
            yield None, blocks[start:index]
        yield record, blocks[index : index + 1]
        start = index + 1
    if start < len(blocks):
        yield None, blocks[start:]


def authored_user_message(record, hint, created_at):
    """Restore an ordinary SDK user message with the model-visible hint content."""
    from agentscope.message import Msg

    from .message_convert import _request_message_metadata

    original = Message.model_validate(record)
    metadata = _request_message_metadata(
        "user",
        original.metadata,
        original.content,
    )
    metadata.pop(STEERING_HISTORY, None)
    return Msg(
        id=original.id,
        role="user",
        name=metadata.get("sender_id") or "user",
        content=hint.hint,
        created_at=metadata.get("received_at") or created_at,
        metadata=metadata,
    )


def restore_authored_correction(record, hint):
    """Restore the original message and reuse any image saved with its hint."""
    content = record.get("content")
    if content is None:
        content = [TextContent(text=block["text"]) for block in hint]
    message = Message(
        id=record["id"],
        role="user",
        metadata=record.get("metadata"),
        content=content,
    )
    frozen = record.get("frozen_image_blocks")
    if not frozen or not isinstance(hint, list):
        return message
    sources = {block.get("id"): block.get("source") for block in hint}
    for index, part in enumerate(message.content):
        source = sources.get(frozen.get(str(index), frozen.get(index)))
        if (
            isinstance(part, ImageContent)
            and source
            and source["type"] == "base64"
        ):
            part.image_url = (
                f"data:{source['media_type']};base64,{source['data']}"
            )
    return message
