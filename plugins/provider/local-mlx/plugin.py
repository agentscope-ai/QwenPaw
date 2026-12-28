# -*- coding: utf-8 -*-
"""Manage a standalone MLX runtime, models and provider endpoint."""

from qwenpaw.plugins import PluginContext
from qwenpaw.plugins.providers import ProviderSpec

from .app import create_app
from .provider import MlxProvider


class Plugin:
    def register(self, ctx: PluginContext):
        provider = MlxProvider(ctx)
        provider.handle = ctx.register_provider(
            ProviderSpec(
                id="qwenpaw-local-mlx",
                label="QwenPaw Local (MLX)",
                protocol="openai-chat",
                connect=provider.connect,
                require_api_key=False,
                is_local=True,
                after_restore=provider.after_restore,
            ),
        )
        ctx.on_activate(provider.activate)
        ctx.register_app(create_app(provider))


plugin = Plugin()
