# -*- coding: utf-8 -*-
"""The same public channels for live feedback and resumed conversation."""

# MessagePhase of Codex, or "" for a message without one.
PUBLIC_PHASES = ("", "commentary", "partial_answer", "final_answer")
PRIVATE_HEADER = "[ANALYSIS]"  # what begins with it is never sent
# The public channel headers, and the phase they stand for.
CHANNEL_HEADERS = {
    "[COMMENTARY]": "commentary",
    "[FINAL]": "final_answer",
}


def public_answer(text: str, phase: str) -> tuple[str, str] | None:
    """The text and phase that may go out. None is for the chat only.

    The privacy check comes first and holds for every phase. It is a boundary
    of this plugin, not of Codex: the host's input is untyped, so neither an
    unknown phase nor a private header may pass as public.

    Only then is the phase chosen. As in handoff_out of Codex, a channel
    header sets it, but a partial answer is taken as it is.
    """
    body = text.lstrip()
    if phase not in PUBLIC_PHASES or body.startswith(PRIVATE_HEADER):
        return None
    if phase != "partial_answer":
        for header, channel in CHANNEL_HEADERS.items():
            if body.startswith(header):
                text, phase = body.removeprefix(header).strip(), channel
                break
    return (text, phase) if text.strip() else None
