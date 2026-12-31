# -*- coding: utf-8 -*-
"""Request-scoped ownership and streaming of configured workspace models."""

from contextlib import contextmanager
from dataclasses import replace

from ..config.context import current_workspace_id
from ..providers.adapters.request_transport import (
    ModelLease,
    current_model_lease,
)


@contextmanager
def model_context(workspace, session_id, workspace_id):
    from ..config.context import current_workspace_dir, current_session_id

    identity_token = current_workspace_id.set(workspace_id)
    workspace_token = current_workspace_dir.set(workspace)
    session_token = current_session_id.set(session_id)
    try:
        yield
    finally:
        current_session_id.reset(session_token)
        current_workspace_dir.reset(workspace_token)
        current_workspace_id.reset(identity_token)


async def stream_responses(
    model,
    workspace,
    session_id,
    messages,
    tools=(),
    tool_choice=None,
    options=None,
    *,
    workspace_id,
):
    """Yield deltas and one final summary, including terminal-only bodies."""
    from agentscope.model import ChatResponse

    with model_context(workspace, session_id, workspace_id):
        stream = await model(
            messages,
            tools=list(tools),
            tool_choice=tool_choice,
            **dict(options or {}),
        )
    if isinstance(stream, ChatResponse):
        if stream.content:
            yield replace(
                stream,
                is_last=False,
                usage=None,
            )
        yield stream
        return
    emitted = False
    terminal = False
    try:
        while True:
            with model_context(workspace, session_id, workspace_id):
                try:
                    chunk = await anext(stream)
                except StopAsyncIteration:
                    break
            if terminal:
                raise ValueError("Model yielded after its terminal response")
            terminal = chunk.is_last
            # A terminal summary repeats streamed content, except when the
            # provider sent only the summary.
            if terminal and not emitted and chunk.content:
                yield replace(chunk, is_last=False, usage=None)
            emitted = emitted or bool(chunk.content)
            yield chunk
        if not terminal:
            raise ValueError("Model stream ended without a terminal response")
    finally:
        with model_context(workspace, session_id, workspace_id):
            await stream.aclose()


def build_model(lease: ModelLease, workspace_id, session_id, override=None):
    """Construct a configured model in the requesting workspace."""
    from pathlib import Path

    from ..config.utils import load_config
    from .model_factory import create_model_and_formatter

    reference = load_config().agents.profiles.get(workspace_id)
    if reference is None or not reference.enabled:
        raise ValueError(
            "The calling workspace is not configured and enabled",
        )
    workspace = Path(reference.workspace_dir).expanduser()
    token = current_model_lease.set(lease)
    try:
        with model_context(workspace, session_id, workspace_id):
            model, _ = create_model_and_formatter(
                agent_id=workspace_id,
                model_slot_override=override,
            )
            return model, workspace
    finally:
        current_model_lease.reset(token)
