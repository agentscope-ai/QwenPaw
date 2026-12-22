# -*- coding: utf-8 -*-
"""Request ownership inherited by workspace and model operations."""

from contextvars import Context, ContextVar, copy_context
from typing import TYPE_CHECKING

from ..config.context import current_runtime_parameters

if TYPE_CHECKING:
    from ..plugins.sdk import _RunStreams
    from .hooks import HookContext
    from .provider_turn import ProviderTurn

current_request_runtime: ContextVar["HookContext | None"] = ContextVar(
    "sdk_request_runtime",
    default=None,
)

current_provider_turn: ContextVar["ProviderTurn | None"] = ContextVar(
    "provider_turn_usage",
    default=None,
)
current_run_streams: ContextVar["_RunStreams | None"] = ContextVar(
    "sdk_run_stream_tasks",
    default=None,
)
current_acp_turn_token_counts: ContextVar[dict[str, int] | None] = ContextVar(
    "acp_turn_token_counts",
    default=None,
)


def detached_turn_context() -> Context:
    """Keep ambient context while releasing the submitting run and turn."""
    context = copy_context()
    context.run(current_request_runtime.set, None)
    context.run(current_runtime_parameters.set, None)
    context.run(current_provider_turn.set, None)
    context.run(current_run_streams.set, None)
    context.run(current_acp_turn_token_counts.set, None)
    return context
