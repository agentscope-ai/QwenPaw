# -*- coding: utf-8 -*-
"""Select the public gap once, then deliver it in the reader's declared form."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ...app.chats.harness_history import HandoffForm

# Error codes that chats store for a turn whose provider declined the request
# or would not bill it. Saved chats hold them, so they must not be renamed.
PROVIDER_REFUSAL = "harness_provider_refusal"
PROVIDER_QUOTA = "harness_provider_quota"
# A turn that failed with one of these is not handed to another Harness. A new
# code is handed over like any other failure, unless it is added here.
NOT_HANDED_OVER = (PROVIDER_REFUSAL, PROVIDER_QUOTA)


@dataclass(frozen=True)
class Handoff:
    prefix: str = ""
    messages: tuple[tuple[str, str], ...] = ()

    def dispatch_facts(self) -> dict:
        """Record intent before any native write, including an uncertain one."""
        inline = "inline" if self.prefix else None
        return {"handoff_delivery": "native" if self.messages else inline}


def build_handoff(
    store,
    identity,
    *,
    form: HandoffForm,
    after_turn,
    budget=None,
    recall_tool=None,
) -> Handoff:
    """Shared by the built-in agent and plugins. A missing cursor means no gap."""
    from ...app.chats.harness_history import HANDOFF_BUDGET_BYTES

    if store is None or after_turn is None:
        return Handoff()
    limit = HANDOFF_BUDGET_BYTES if budget is None else budget
    # Keep room for a reference even at the native compact threshold. A budget
    # of 0 is a full window, and does not mean that nothing is handed over.
    quoted = store.public_handoff(
        **identity,
        form=form,
        after_turn=after_turn,
        budget=max(2048, limit),
        recall_tool=recall_tool,
    )
    if form == "inline":
        return Handoff(prefix=quoted)
    return Handoff(messages=tuple(quoted))


@dataclass
class IncomingHistory:
    """What a turn of the built-in agent is handed of a user's Console chat.

    ``after_turn`` is where the gap starts. Zero hands over the whole chat,
    and None means that nothing is waiting. ``parts`` are the quoted messages,
    and None until a gap is prepared. It may turn out to hold nothing.
    """

    store: Any
    identity: dict
    has_external_history: bool
    after_turn: int | None
    parts: list[tuple[str, str]] | None = None

    @classmethod
    def read(cls, store, identity) -> IncomingHistory:
        resume = store.harness_resume_state(harness="qwenpaw", **identity)
        external = resume.has_external_history
        # A turn that nothing ties to a Harness leaves a gap of its own. The
        # built-in agent is only handed what another Harness ran.
        after_turn = resume.handoff_after if external else None
        parts = [] if after_turn is None else None
        return cls(store, identity, external, after_turn, parts)

    def prepare(self, window) -> None:
        """Quote the gap once, cut for a model with this ``window``."""
        if self.parts is not None:
            return
        from ...app.chats.harness_history import budget_for_window

        handoff = build_handoff(
            self.store,
            self.identity,
            form="built_in",
            after_turn=self.after_turn,
            budget=budget_for_window(window),
            recall_tool="recall_history",
        )
        self.parts = list(handoff.messages)
