# -*- coding: utf-8 -*-
"""Select the public gap once, then deliver it in the reader's declared form."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ...app.chats.harness_history import HandoffDocument


@dataclass(frozen=True)
class Handoff:
    prefix: str = ""
    messages: tuple[tuple[str, str], ...] = ()
    document: HandoffDocument | None = None

    def dispatch_facts(self) -> dict:
        """Record intent before any native write, including an uncertain one."""
        doc = self.document
        if doc is not None:
            if doc.path is not None:
                assert doc.file_identity is not None
                return {
                    "handoff_delivery": "file",
                    "handoff_sha256": doc.sha256,
                    "handoff_file": [doc.path.name, *doc.file_identity],
                }
            return {"handoff_delivery": "document", "handoff_sha256": doc.sha256}
        content = self.prefix or "\n\n".join(text for _, text in self.messages)
        if not content:
            return {"handoff_delivery": None, "handoff_sha256": None}
        return {
            "handoff_delivery": "native" if self.messages else "inline",
            "handoff_sha256": hashlib.sha256(content.encode()).hexdigest(),
        }


def build_handoff(
    store, identity, *, after_turn, transport, budget=None,
    recall_tool=None, foreign_only=False,
) -> Handoff:
    """Shared by the built-in agent and plugins. A missing cursor means no gap."""
    from ...app.chats.harness_history import HANDOFF_BUDGET_BYTES

    if store is None or after_turn is None:
        return Handoff()
    limit = HANDOFF_BUDGET_BYTES if budget is None else budget
    if transport == "document":
        document = store.handoff_document(
            **identity, after_turn=after_turn, budget=limit,
        )
        return Handoff(document=document)
    # Keep room for a reference even at the native compact threshold.
    native = transport == "native"
    quoted = store.public_handoff(
        **identity,
        after_turn=after_turn,
        budget=max(2048, limit),
        foreign_only=foreign_only,
        native_messages=native,
        note_as_message=native and not foreign_only,
        recall_tool=recall_tool,
    )
    if native:
        return Handoff(messages=tuple(quoted or ()))
    return Handoff(prefix=quoted or "")
