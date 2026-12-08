# -*- coding: utf-8 -*-
"""Normalize understood source entities into a fixed kind vocabulary.

Downstream consumers (replica background candidates, subject pools) need a
deterministic answer to "is this image a scene or a character reference?".
The source-understanding model writes free-form kinds, so both ingestion
paths (provider output and agent commit) fold them into:

- ``character``: a person / animal / role that is the visual subject
- ``scene``: environment / stage / background / room
- ``text``: on-screen text, captions, logos
- ``object``: everything else

Legacy intelligence files are never rewritten; they are read as-is and
normalized here when classification runs.
"""
from __future__ import annotations

ENTITY_KINDS = ("character", "scene", "object", "text")

_CHARACTER_HINTS = (
    "character",
    "person",
    "people",
    "human",
    "animal",
    "creature",
    "protagonist",
    "role",
    "cat",
    "dog",
    "bird",
    "fish",
    "capybara",
    "角色",
    "人物",
    "主角",
    "动物",
    "猫",
    "狗",
    "水豚",
    "人",
)
_SCENE_HINTS = (
    "scene",
    "background",
    "environment",
    "stage",
    "room",
    "interior",
    "exterior",
    "landscape",
    "location",
    "setting",
    "backdrop",
    "场景",
    "背景",
    "环境",
    "舞台",
    "室内",
    "室外",
    "房间",
    "地点",
)
_TEXT_HINTS = ("text", "caption", "subtitle", "logo", "title", "文字", "字幕")


def normalize_entity_kind(
    kind: str,
    label: str = "",
    description: str = "",
) -> str:
    """Fold a free-form entity kind into ``ENTITY_KINDS``."""
    haystack = f"{kind} {label}".casefold()
    if any(hint in haystack for hint in _SCENE_HINTS):
        return "scene"
    if any(hint in haystack for hint in _CHARACTER_HINTS):
        return "character"
    if any(hint in haystack for hint in _TEXT_HINTS):
        return "text"
    # Description only breaks ties for otherwise unknown kinds.
    folded = f"{haystack} {description}".casefold()
    if any(hint in folded for hint in _SCENE_HINTS):
        return "scene"
    if any(hint in folded for hint in _CHARACTER_HINTS):
        return "character"
    return "object"


__all__ = ["ENTITY_KINDS", "normalize_entity_kind"]
