# -*- coding: utf-8 -*-
"""Select a configured Provider model. The host owns its credentials."""

from qwenpaw.plugins import PluginContext
from qwenpaw.plugins.voice import VOICE, VoiceSpec


class Plugin:
    def register(self, ctx: PluginContext) -> None:
        provider_id = ctx.config.get("provider_id", "")
        model = ctx.config.get("model", "")
        if not isinstance(provider_id, str) or not isinstance(model, str):
            raise ValueError("Expected provider and model identifiers")
        ctx.register_extension(
            VOICE,
            VoiceSpec(id="live", provider_id=provider_id, model=model),
        )


plugin = Plugin()
