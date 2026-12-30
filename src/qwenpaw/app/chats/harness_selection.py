# -*- coding: utf-8 -*-
"""Compare what a request expects of its chat with what the chat is set to.

A Console input is judged when it is sent, when its run is registered and
when the run starts. Each reads the chat as it is by then, and applies the
same rule here.
"""

from __future__ import annotations

from ...runtime.backends.approval import (
    Approval,
    ApprovalChanged,
    chat_approval,
)
from ...runtime.backends.session import own_console_chat, session_harness


class SelectionError(ValueError):
    """The Harness or permission of a chat stops this request.

    ``code`` and ``facts`` tell a client what to show, where the message
    alone does not.
    """

    def __init__(self, message, *, code=None, **facts):
        self.code, self.facts = code, facts
        super().__init__(message)

    def detail(self):
        if self.code is None:
            return str(self)
        return {"code": self.code, "message": str(self), **self.facts}


def harness_changed() -> SelectionError:
    return SelectionError(
        "The chat Harness changed. Review its current selection.",
    )


def approval_changed(exc: ApprovalChanged) -> SelectionError:
    return SelectionError(
        str(exc),
        code="harness_approval_changed",
        effective_approval=exc.current,
    )


async def resolve_selection(
    workspace,
    chat,
    *,
    config=None,
    expected=None,
    expected_approval=None,
) -> tuple[str, Approval | None]:
    """The Harness and permission of a chat, held to what is expected.

    The permission may be one that its Harness no longer offers: see
    ``require_usable``. A chat that no user opened in the Console keeps
    neither. Its messages run with what is sent along, or as the Agent says.
    """
    config = config or workspace.config
    harness = await workspace.chat_harness(config, chat)
    if not own_console_chat(chat):
        return harness, None
    if expected is not None and expected != harness:
        raise harness_changed()
    try:
        approval = chat_approval(
            config,
            harness,
            (chat.meta or {}).get("runtime_context"),
            workspace.backend_runtime.approval_capabilities(harness),
            expected_approval,
        )
    except ApprovalChanged as exc:
        raise approval_changed(exc) from exc
    return harness, approval


def require_usable(approval: Approval | None) -> None:
    """Refuse a saved permission that its Harness no longer offers."""
    if approval and approval.key == "unavailable":
        raise SelectionError(
            "This Harness cannot apply the chat permissions.",
            code="harness_approval_unavailable",
        )


async def registered_harness(workspace, chat_id, expected=None):
    """The Harness that a Console run registers with, or why it may not.

    ``expected`` names what the chat was when it admitted the input, for an
    input that is held to it. The guard orders this check, and the
    registration that follows it, against a save of the chat's settings.
    """
    chat = await workspace.chat_manager.get_chat(chat_id)
    if not own_console_chat(chat):
        return await session_harness(workspace, chat_id), None
    async with workspace.sessions.edit_idle_chat(chat):
        if expected is not None:
            chat = await workspace.chat_manager.get_chat(chat_id)
            if chat is not None:
                try:
                    harness, approval = await resolve_selection(
                        workspace,
                        chat,
                        expected=expected.get("expected_session_backend"),
                        expected_approval=expected.get("expected_approval"),
                    )
                    require_usable(approval)
                except SelectionError:
                    return None, "chat_settings_changed"
                return harness, None
        return await session_harness(workspace, chat_id), None
