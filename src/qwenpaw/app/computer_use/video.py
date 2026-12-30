# -*- coding: utf-8 -*-
"""Computer Use compatibility for the shared desktop media store."""

from ..desktop_media import ClipRef, bind_clip, get_clip
from ..desktop_media import clear_clip as _clear_clip
from ..desktop_media import put_clip as _put_clip

__all__ = ["ClipRef", "bind_clip", "clear_clip", "get_clip", "put_clip"]


def put_clip(turn_id: str, target_id: str, b64: str) -> None:
    _put_clip(turn_id, "computer_use", target_id, b64)


def clear_clip(turn_id: str | None) -> None:
    _clear_clip(turn_id, "computer_use")
