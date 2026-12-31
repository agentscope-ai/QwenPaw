# -*- coding: utf-8 -*-
"""A deterministic, offline provider. The demo supplies the decision function."""

from qwenpaw.plugins.providers import ModelChunk, ModelInfo, ProviderSpec


class OfflineModel:
    def register(self, ctx):
        async def generate(context, request):
            reply = await ctx.answer(context.workspace_id, request)
            blocks = reply if isinstance(reply, tuple) else (reply,)
            yield ModelChunk(blocks, is_last=True)

        ctx.register_provider(
            ProviderSpec(
                "demo",
                "Demo",
                generate,
                models=(
                    ModelInfo("large", "Main"),
                    ModelInfo("small", "Worker"),
                ),
                require_api_key=False,
            ),
        )


plugin = OfflineModel()
