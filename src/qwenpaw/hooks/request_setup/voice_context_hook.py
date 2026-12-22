# -*- coding: utf-8 -*-
"""Tell the agent what was said in a live voice call since its last input."""

from __future__ import annotations

from ..base import LifecycleHook
from ...runtime.hooks import HookContext, HookResult
from ...runtime.phases import Phase

_SPOKEN_HINT = (
    "This request was spoken in a live voice call. Your public messages are "
    "also read to the user, so keep them short and easy to follow by ear."
)


class VoiceContextHook(LifecycleHook):
    """Inject speech that Live did not hand to this chat."""

    phase = Phase.PRE_AGENT_BUILD
    name = "voice_context"

    async def run(self, ctx: HookContext) -> HookResult:
        # Imported here: the module needs the agent tools package.
        from ...app.voice_dialogue import VOICE_SOURCE, take_voice_context

        request = ctx.request
        if getattr(request, "channel", None) != "console":
            return HookResult()
        parts = []
        if getattr(ctx.workspace, "voice_context", None):
            parts.append(
                await take_voice_context(
                    ctx.workspace,
                    {
                        "session_id": ctx.session_id,
                        "user_id": getattr(request, "user_id", None) or "",
                        "channel": "console",
                    },
                ),
            )
        context = getattr(request, "request_context", None) or {}
        if context.get("source") == VOICE_SOURCE:
            parts.append(_SPOKEN_HINT)
        text = "\n\n".join(filter(None, parts))
        if text:
            ctx.inject_context(text, source=self.name)
        return HookResult()


__all__ = ["VoiceContextHook"]
