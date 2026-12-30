# -*- coding: utf-8 -*-
"""Keep the current desktop clip out of durable agent messages."""

import json
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock

from agentscope.message import (
    Base64Source,
    DataBlock,
    Msg,
    TextBlock,
    ToolResultBlock,
)

from ..exceptions import ModelFormatterError


@dataclass(frozen=True)
class ClipRef:
    tool: str
    target_id: str
    b64: str = field(repr=False)

    @property
    def size(self) -> int:
        return len(self.b64) * 3 // 4 - (
            len(self.b64) - len(self.b64.rstrip("="))
        )

    @property
    def block(self) -> DataBlock:
        return DataBlock(
            source=Base64Source(media_type="video/mp4", data=self.b64),
        )

    def verify(self, wire_messages: list[dict]) -> None:
        # DashScope documents both a MIME data URI and a bare Base64 URI.
        count = 0
        for message in wire_messages:
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for item in content:
                if (
                    not isinstance(item, dict)
                    or item.get("type") != "video_url"
                ):
                    continue
                url = item.get("video_url", {}).get("url", "")
                if (
                    isinstance(url, str)
                    and url.partition(";base64,")[2] == self.b64
                ):
                    count += 1
        if count != 1:
            raise ModelFormatterError(
                message="The current desktop video was not included exactly once.",
            )


_turn_id: ContextVar[str | None] = ContextVar("desktop_turn_id", default=None)


def set_turn_id(turn_id: str | None) -> None:
    _turn_id.set(turn_id)


def get_turn_id() -> str | None:
    return _turn_id.get()


_clips: dict[str, ClipRef] = {}
_lock = Lock()


def put_clip(turn_id: str, tool: str, target_id: str, b64: str) -> None:
    with _lock:
        _clips[turn_id] = ClipRef(tool, target_id, b64)


def get_clip(turn_id: str | None) -> ClipRef | None:
    if turn_id is None:
        return None
    with _lock:
        return _clips.get(turn_id)


def clear_clip(turn_id: str | None, tool: str) -> None:
    if turn_id is not None:
        with _lock:
            clip = _clips.get(turn_id)
            if clip is not None and clip.tool == tool:
                del _clips[turn_id]


def bind_clip(messages: list[Msg], clip: ClipRef) -> list[Msg]:
    """Append a clip to its result without changing any caller-owned message."""
    for msg_index in range(len(messages) - 1, -1, -1):
        msg = messages[msg_index]
        if not isinstance(msg.content, list):
            continue
        for index, result in enumerate(msg.content):
            if (
                not isinstance(result, ToolResultBlock)
                or result.name != clip.tool
            ):
                continue
            output = result.output
            if not isinstance(output, list) or not _matches(
                output,
                clip,
            ):
                continue
            content = list(msg.content)
            content[index] = result.model_copy(
                update={"output": [*output, clip.block]},
            )
            bound = list(messages)
            bound[msg_index] = msg.model_copy(update={"content": content})
            return bound
    raise ModelFormatterError(
        message="The current desktop video's observation is missing.",
    )


def _matches(output: list, clip: ClipRef) -> bool:
    for part in output:
        if not isinstance(part, TextBlock):
            continue
        try:
            payload = json.loads(part.text)
        except ValueError:
            continue
        visual = payload.get("visual") if isinstance(payload, dict) else None
        if (
            isinstance(visual, dict)
            and visual.get("kind") == "video"
            and visual.get("id", visual.get("screenshot_id")) == clip.target_id
        ):
            return True
    return False
