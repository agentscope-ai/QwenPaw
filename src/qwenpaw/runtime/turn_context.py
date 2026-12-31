# -*- coding: utf-8 -*-
"""Request ownership inherited by model calls and their streams."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from contextvars import Context, ContextVar, copy_context
from typing import TYPE_CHECKING, Any, Iterator

if TYPE_CHECKING:
    from ..plugins.sdk import _RunStreams
    from .provider_turn import ProviderTurn

current_provider_turn: ContextVar["ProviderTurn | None"] = ContextVar(
    "provider_turn_usage",
    default=None,
)
current_run_streams: ContextVar["_RunStreams | None"] = ContextVar(
    "sdk_run_stream_tasks",
    default=None,
)


@contextmanager
def model_step(ctx) -> Iterator[None]:
    """Bind the executing model and host identity for one awaited step."""
    from ..plugins._identity import from_runtime, request_identity
    from ..providers.model_selection import runtime_model_context

    with runtime_model_context(getattr(ctx.agent, "model", None)):
        token = request_identity.set(from_runtime(ctx))
        try:
            yield
        finally:
            request_identity.reset(token)


@dataclass
class TurnUsage:
    """Staged usage shared by the producer and observers of one execution."""

    owner: object
    save_with_history: bool = False
    snapshots: dict[str, dict[str, Any]] = field(default_factory=dict)
    token_counts: dict[str, int] | None = None

    @contextmanager
    def bind(self) -> Iterator[None]:
        token = current_turn_usage.set(self)
        try:
            yield
        finally:
            current_turn_usage.reset(token)


current_turn_usage: ContextVar[TurnUsage | None] = ContextVar(
    "scoped_turn_usage",
    default=None,
)


def save_usage_with_history() -> bool:
    scope = current_turn_usage.get()
    return scope is not None and scope.save_with_history


@contextmanager
def turn_usage_for(
    owner: object,
    scheduled: bool = False,
) -> Iterator[TurnUsage]:
    """Reuse a producer's scope only when it belongs to this exact request."""
    scope = current_turn_usage.get()
    if scope is not None and scope.owner is owner:
        yield scope
    else:
        scope = TurnUsage(owner, scheduled)
        try:
            with scope.bind():
                yield scope
        finally:
            scope.snapshots.clear()


def detached_turn_context() -> Context:
    """Keep ambient context while releasing the submitting run and turn."""
    context = copy_context()
    context.run(current_provider_turn.set, None)
    context.run(current_run_streams.set, None)
    context.run(current_turn_usage.set, None)
    return context
