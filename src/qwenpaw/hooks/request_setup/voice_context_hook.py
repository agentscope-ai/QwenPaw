# -*- coding: utf-8 -*-
"""Tell the agent what was said in a live voice call since its last input."""

from __future__ import annotations

from ..base import LifecycleHook
from ...runtime.hooks import HookContext, HookResult
from ...runtime.message_convert import set_model_text
from ...runtime.phases import Phase


class VoiceContextHook(LifecycleHook):
    """Give the model a voice handoff, or speech that was not handed over."""

    # Just before the run, so that commands and modes see the user's words.
    phase = Phase.PRE_EXECUTE
    name = "voice_context"
    priority = 10

    async def run(self, ctx: HookContext) -> HookResult:
        # Imported here: the module needs the agent tools package.
        from ...app.voice_dialogue import VOICE_SOURCE, take_voice_context

        request = ctx.request
        if getattr(request, "channel", None) != "console":
            return HookResult()
        context = getattr(request, "request_context", None) or {}
        if context.get("source") == VOICE_SOURCE and "voice_input" in context:
            # The handoff was frozen with its background. Speech that came
            # in while this turn was starting belongs to the next one.
            set_model_text(ctx.input_msgs[-1], context["voice_input"])
            return HookResult()
        if getattr(ctx.workspace, "voice_context", None):
            text = await take_voice_context(
                ctx.workspace,
                {
                    "session_id": ctx.session_id,
                    "user_id": getattr(request, "user_id", None) or "",
                    "channel": "console",
                },
            )
            if text:
                ctx.inject_context(text, source=self.name)
        return HookResult()


__all__ = ["VoiceContextHook"]
