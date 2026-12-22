# -*- coding: utf-8 -*-
"""Registration contract for realtime voice workers."""

from dataclasses import dataclass

from .extensions import ExtensionPoint


@dataclass(frozen=True)
class VoiceSpec:
    """The Provider model that a voice plugin was configured to use."""

    id: str
    provider_id: str = ""
    model: str = ""


VOICE = ExtensionPoint("qwenpaw.voice", VoiceSpec)
