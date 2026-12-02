# -*- coding: utf-8 -*-
"""Read historical messages created with AgentScope hint-based steering."""

from ..constant import STEERING_HISTORY
from ..schemas import ImageContent, Message


def authored_corrections(metadata):
    """Read the host's history records keyed by the actual SDK hint ID."""
    records = (metadata or {}).get(STEERING_HISTORY)
    return records if isinstance(records, dict) else {}


def restore_authored_correction(record, hint):
    """Restore the original message and reuse any image saved with its hint."""
    message = Message.model_validate(record)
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
