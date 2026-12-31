# -*- coding: utf-8 -*-
"""Request policies shared by session readers and writers."""

from typing import Any

from .agents.acp.meta import ACP_EPHEMERAL_META_KEY


def is_review_request(request: Any) -> bool:
    """A host-authorized review reads the chat but commits only its answer."""
    return getattr(request, "_publish_answer", None) is not None


def is_ephemeral_request(request: Any) -> bool:
    """Use the same temporary-request policy before and inside Runtime."""
    context = getattr(request, "request_context", None)
    if not isinstance(context, dict):
        return False
    value = context.get(ACP_EPHEMERAL_META_KEY)
    return value is True or (
        isinstance(value, str) and value.lower() in {"1", "true", "yes"}
    )


def session_storage_identity(
    session_id: str,
    user_id: str,
    channel: str,
) -> tuple[str, str, str]:
    """Match the empty/self user equivalence of legacy session filenames."""
    return session_id, user_id or session_id, channel
