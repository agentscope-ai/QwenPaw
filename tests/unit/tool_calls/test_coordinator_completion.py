# -*- coding: utf-8 -*-
"""Tests for ToolCoordinator completion and offload lifecycle."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, AsyncGenerator

import pytest
from agentscope.message import TextBlock, ToolResultBlock, ToolResultState
from agentscope.tool import ToolChunk, ToolResponse

from qwenpaw.agents.react_agent import QwenPawAgent
from qwenpaw.tool_calls import ToolCoordinator, ToolCoordinatorMiddleware
from qwenpaw.tool_calls._context import (
    CancelReason,
    ForegroundChat,
    ToolCallContext,
)
from qwenpaw.tool_calls._entry import ToolCallEntry, ToolCallStatus
from qwenpaw.tool_calls._hint import BackgroundToolResults
from qwenpaw.tool_calls._stream import ToolStream


@dataclass
class _ToolCall:
    id: str = "call-1"
    name: str = "test_tool"
    input: dict[str, Any] = field(default_factory=dict)


def _text_response(tool_call_id: str, text: str) -> ToolResponse:
    return ToolResponse(
        content=[TextBlock(type="text", text=text)],
        id=tool_call_id,
    )


def _tool_response_text_bytes(response: ToolResponse) -> int:
    return sum(
        len(block.text.encode("utf-8"))
        for block in response.content
        if getattr(block, "type", None) == "text"
    )


def _tool_result_output_text_bytes(block: ToolResultBlock) -> int:
    if isinstance(block.output, str):
        return len(block.output.encode("utf-8"))
    return sum(
        len(output.text.encode("utf-8"))
        for output in block.output
        if getattr(output, "type", None) == "text"
    )


async def _collect(
    iterator: AsyncGenerator[Any, None],
) -> list[Any]:
    events: list[Any] = []
    async for item in iterator:
        events.append(item)
    return events


async def _wait_for_hint(
    coordinator: ToolCoordinator,
    session_id: str,
) -> Any:
    while True:
        hints = await coordinator.pop_pending_hints(
            session_id,
            agent_id="agent-1",
        )
        if hints:
            return hints[0]
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_parent_cancel_cooperatively_stops_background_tool():
    coordinator = ToolCoordinator(cancel_grace_period_secs=0.2)
    tool_call = _ToolCall(id="call-parent-stop", name="chat_with_agent")
    started = asyncio.Event()
    cleanup_called = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait

        async def wait_for_peer() -> None:
            started.set()
            await asyncio.Event().wait()

        try:
            await cancellable_wait(wait_for_peer())
        except asyncio.CancelledError:
            cleanup_called.set()
            raise
        yield _text_response(tool_call.id, "should not reach")

    execute_task = asyncio.create_task(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-parent-stop",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
    )

    await asyncio.wait_for(started.wait(), timeout=1)
    execute_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await execute_task

    entry = coordinator.get(tool_call.id)
    assert entry is not None
    assert cleanup_called.is_set()
    assert entry.ctx.cancel_event.is_set()
    assert entry.ctx.cancel_reason == CancelReason.USER
    assert entry.background_task is not None
    assert entry.background_task.done()
    assert entry.status.value == "completed"
    assert entry.end_state == "interrupted"
    assert entry.final_response.state == ToolResultState.INTERRUPTED
    assert "cancelled by the user" in entry.final_response.content[0].text


@pytest.mark.asyncio
async def test_parent_cancel_after_stream_close_finalizes_interrupted():
    coordinator = ToolCoordinator(cancel_grace_period_secs=0.2)
    tool_call = _ToolCall(id="call-post-loop", name="post_loop_tool")
    after_started = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        yield _text_response(tool_call.id, "done")

    async def after_hook(
        response: ToolResponse,
        ctx: ToolCallContext,
    ) -> ToolResponse:
        after_started.set()
        await ctx.cancel_event.wait()
        return response

    coordinator.hooks.register("post_loop_tool", after=after_hook)
    execute_task = asyncio.create_task(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-post-loop",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
    )

    await asyncio.wait_for(after_started.wait(), timeout=1)
    execute_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await execute_task

    entry = coordinator.get(tool_call.id)
    assert entry is not None
    assert entry.status == ToolCallStatus.COMPLETED
    assert entry.end_state == "interrupted"
    assert entry.final_response.state == ToolResultState.INTERRUPTED


@pytest.mark.asyncio
async def test_generator_close_cancels_running_tool():
    coordinator = ToolCoordinator(cancel_grace_period_secs=0.2)
    tool_call = _ToolCall(id="call-close-running", name="streaming_tool")
    waiting = asyncio.Event()
    cleanup_called = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait

        yield ToolChunk(
            is_last=False,
            state=ToolResultState.SUCCESS,
            content=[TextBlock(type="text", text="partial")],
        )
        waiting.set()
        try:
            await cancellable_wait(asyncio.Event().wait())
        except asyncio.CancelledError:
            cleanup_called.set()
            raise
        yield _text_response(tool_call.id, "should not reach")

    iterator = coordinator.execute(
        tool_call=tool_call,
        next_handler=next_handler,
        session_id="session-close-running",
        agent_id="agent-1",
        root_session_id="root-1",
    )
    chunk = await asyncio.wait_for(iterator.__anext__(), timeout=1)
    assert isinstance(chunk, ToolChunk)
    await asyncio.wait_for(waiting.wait(), timeout=1)

    await iterator.aclose()

    entry = coordinator.get(tool_call.id)
    assert entry is not None
    assert cleanup_called.is_set()
    assert entry.status == ToolCallStatus.COMPLETED
    assert entry.final_response.state == ToolResultState.INTERRUPTED


@pytest.mark.asyncio
async def test_generator_close_preserves_offloaded_tool_ownership():
    coordinator = ToolCoordinator(
        default_timeout_secs=0.01,
        offload_on_deadline=True,
        cancel_grace_period_secs=0.2,
    )
    tool_call = _ToolCall(id="call-close-offloaded", name="slow_tool")
    release = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait

        await cancellable_wait(
            release.wait(),
            fallback_secs=5.0,
            as_kill_deadline=True,
        )
        yield _text_response(tool_call.id, "done")

    iterator = coordinator.execute(
        tool_call=tool_call,
        next_handler=next_handler,
        session_id="session-close-offloaded",
        agent_id="agent-1",
        root_session_id="root-1",
    )
    response = await asyncio.wait_for(iterator.__anext__(), timeout=1)
    assert response.metadata.get("offloaded") is True

    entry = coordinator.get(tool_call.id)
    assert entry is not None
    assert entry.status == ToolCallStatus.OFFLOADED
    await iterator.aclose()
    assert not entry.ctx.cancel_event.is_set()
    assert entry.background_task is not None
    assert not entry.background_task.done()

    assert await coordinator.cancel(tool_call.id) is True
    await asyncio.wait_for(
        _wait_for_hint(coordinator, "session-close-offloaded"),
        timeout=2,
    )


@pytest.mark.asyncio
async def test_after_hook_transforms_final_response_and_blocks_caller():
    coordinator = ToolCoordinator()
    tool_call = _ToolCall(name="expanding_tool")
    after_started = asyncio.Event()
    release_after = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        yield _text_response(tool_call.id, "small")

    async def after_hook(
        response: ToolResponse,
        ctx: ToolCallContext,
    ) -> ToolResponse:
        assert response.content[0].text == "small"
        after_started.set()
        await release_after.wait()
        return _text_response(ctx.tool_call_id, "x" * 2000)

    coordinator.hooks.register("expanding_tool", after=after_hook)
    task = asyncio.create_task(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-1",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
    )

    await asyncio.wait_for(after_started.wait(), timeout=1)
    await asyncio.sleep(0)
    assert not task.done()

    release_after.set()
    events = await asyncio.wait_for(task, timeout=1)
    final = events[-1]

    assert isinstance(final, ToolResponse)
    assert _tool_response_text_bytes(final) == 2000


@pytest.mark.asyncio
async def test_middleware_caller_observes_coordinator_response():
    coordinator = ToolCoordinator()
    middleware = ToolCoordinatorMiddleware(
        coordinator=coordinator,
    )
    agent = type(
        "AgentStub",
        (),
        {
            "_request_context": {
                "session_id": "session-1",
                "agent_id": "agent-1",
                "root_session_id": "root-1",
                "root_agent_id": "parent-agent",
                "tool_chat_id": "child",
                "tool_root_chat": ("root-agent", "root"),
            },
        },
    )()
    tool_call = _ToolCall()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        yield _text_response(tool_call.id, "x" * 2000)

    events = await _collect(
        middleware.on_acting(
            agent,
            {"tool_call": tool_call},
            next_handler,
        ),
    )

    assert _tool_response_text_bytes(events[-1]) == 2000
    entry = coordinator.get(tool_call.id)
    assert entry is not None
    assert entry.ctx.root_agent_id == "parent-agent"
    assert entry.ctx.chat_id == "child"
    assert entry.ctx.root_chat == ("root-agent", "root")


@pytest.mark.asyncio
async def test_background_completion_emits_hint():
    coordinator = ToolCoordinator(
        default_timeout_secs=0.001,
        offload_on_deadline=True,
    )
    tool_call = _ToolCall(id="call-bg", name="slow_tool")

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        await asyncio.sleep(0.05)
        yield _text_response(tool_call.id, "x" * 2000)

    events = await _collect(
        coordinator.execute(
            tool_call=tool_call,
            next_handler=next_handler,
            session_id="session-bg",
            agent_id="agent-1",
            root_session_id="root-1",
        ),
    )
    hint = await asyncio.wait_for(
        _wait_for_hint(coordinator, "session-bg"),
        timeout=2,
    )

    assert events[-1].metadata["offloaded"] is True
    assert hint.role == "assistant"
    text_block = next(
        block
        for block in hint.content
        if getattr(block, "type", None) == "text"
    )
    assert "slow_tool" in text_block.text


@pytest.mark.asyncio
async def test_caller_cancellation_does_not_cancel_background_task():
    # pylint: disable=protected-access
    bg_started = asyncio.Event()
    bg_can_finish = asyncio.Event()
    tool_call = _ToolCall(id="call-cancel", name="slow_tool")

    async def background() -> None:
        bg_started.set()
        await bg_can_finish.wait()

    bg_task = asyncio.create_task(background())
    entry = ToolCallEntry(
        ctx=ToolCallContext(
            tool_call_id=tool_call.id,
            tool_name=tool_call.name,
            session_id="session-cancel",
            agent_id="agent-1",
            root_session_id="root-1",
            started_at=0.0,
            offload_deadline=None,
            cancel_event=asyncio.Event(),
        ),
        stream=ToolStream(
            tool_call_id=tool_call.id,
            session_id="session-cancel",
        ),
        final_response=ToolResponse(id=tool_call.id),
        background_task=bg_task,
    )

    waiter = asyncio.create_task(
        ToolCoordinator._await_background_task(entry),
    )
    await asyncio.wait_for(bg_started.wait(), timeout=1)
    await asyncio.sleep(0)

    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    assert not bg_task.cancelled()
    assert not bg_task.done()

    bg_can_finish.set()
    await asyncio.wait_for(bg_task, timeout=1)


@pytest.mark.asyncio
async def test_offload_disabled_clears_offload_deadline():
    """When offload_on_deadline=False, reaching offload_deadline should
    clear it and continue foreground execution instead of offloading."""
    coordinator = ToolCoordinator(
        default_timeout_secs=0.01,
        offload_on_deadline=False,
    )
    tool_call = _ToolCall(id="call-noop", name="fast_tool")

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        await asyncio.sleep(0.05)
        yield _text_response(tool_call.id, "done")

    events = await _collect(
        coordinator.execute(
            tool_call=tool_call,
            next_handler=next_handler,
            session_id="session-noop",
            agent_id="agent-1",
            root_session_id="root-1",
        ),
    )

    final = events[-1]
    assert isinstance(final, ToolResponse)
    assert final.content[0].text == "done"
    assert final.metadata.get("offloaded") is not True


@pytest.mark.asyncio
async def test_kill_deadline_terminates_execution():
    """When kill_deadline is reached, the tool should be terminated."""
    coordinator = ToolCoordinator(offload_on_deadline=False)
    tool_call = _ToolCall(id="call-kill", name="kill_tool")

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait

        await cancellable_wait(
            asyncio.sleep(10),
            fallback_secs=0.05,
            as_kill_deadline=True,
        )
        yield _text_response(tool_call.id, "should not reach")

    events = await asyncio.wait_for(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-kill",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
        timeout=5,
    )

    final = events[-1]
    assert isinstance(final, ToolResponse)
    assert "should not reach" not in final.content[0].text
    assert final.state == ToolResultState.ERROR
    assert final.metadata["cancel_reason"] == "timeout"
    assert "cancelled due to timeout" in final.content[0].text
    assert "by the user" not in final.content[0].text

    entry = coordinator.get("call-kill")
    if entry is not None:
        assert entry.ctx.cancel_event.is_set()
        assert entry.ctx.cancel_reason == CancelReason.TIMEOUT


@pytest.mark.asyncio
async def test_timeout_persists_reason_without_streaming_cancel_text():
    """Timeout reason is persisted without adding a live output chunk."""
    coordinator = ToolCoordinator(
        default_timeout_secs=0.01,
        offload_on_deadline=False,
        cancel_grace_period_secs=0.2,
    )
    tool_call = _ToolCall(id="call-wrapper-timeout", name="chat_with_agent")

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait

        tool_response = ToolResponse(id=tool_call.id)
        try:
            await cancellable_wait(
                asyncio.sleep(10),
                fallback_secs=0.04,
                as_kill_deadline=True,
            )
        except asyncio.CancelledError:
            chunk = ToolChunk(
                content=[
                    TextBlock(
                        type="text",
                        text=(
                            "<system-reminder>The tool call has been "
                            "interrupted by the user.</system-reminder>"
                        ),
                    ),
                ],
                state=ToolResultState.INTERRUPTED,
                id=tool_call.id,
            )
            tool_response.append_chunk(chunk)
            yield chunk
        finally:
            yield tool_response

    events = await asyncio.wait_for(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-wrapper-timeout",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
        timeout=2,
    )

    final = events[-1]
    assert isinstance(final, ToolResponse)
    assert final.state == ToolResultState.ERROR
    assert final.metadata["cancel_reason"] == "timeout"
    assert "cancelled due to timeout" in final.content[-1].text
    assert all("by the user" not in block.text for block in final.content)
    assert not any(isinstance(item, ToolChunk) for item in events)


@pytest.mark.asyncio
async def test_task_timeout_cancel_interrupts_without_duplicate_text():
    """Outer task timeout must interrupt the parent reply exactly once."""
    coordinator = ToolCoordinator(
        default_timeout_secs=30.0,
        offload_on_deadline=False,
        cancel_grace_period_secs=0.05,
    )
    tool_call = _ToolCall(id="call-task-timeout", name="ignore_task_cancel")
    started = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        started.set()
        await asyncio.sleep(10)
        yield _text_response(tool_call.id, "should not reach")

    task = asyncio.create_task(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-task-timeout",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    assert (
        await coordinator.cancel_running_for_session(
            "session-task-timeout",
            agent_id="agent-1",
            reason=CancelReason.TASK_TIMEOUT,
        )
        == 1
    )

    events = await asyncio.wait_for(task, timeout=2)
    final = events[-1]
    assert isinstance(final, ToolResponse)
    assert final.state == ToolResultState.INTERRUPTED
    assert final.metadata["cancel_reason"] == "task_timeout"
    texts = [
        block.text for block in final.content if isinstance(block, TextBlock)
    ]
    assert len(texts) == 1
    assert "task timed out" in texts[0]
    assert "consider a longer timeout" not in texts[0]
    entry = coordinator.get(tool_call.id)
    assert entry is not None
    assert entry.ctx.cancel_reason == CancelReason.TASK_TIMEOUT
    assert entry.end_state == "interrupted"


@pytest.mark.asyncio
async def test_normalize_task_timeout_rewrites_wrapper_result_once():
    coordinator = ToolCoordinator()
    ctx = ToolCallContext(
        tool_call_id="call-normalize-task-timeout",
        tool_name="wrapper_tool",
        session_id="session-normalize",
        agent_id="agent-1",
        root_session_id="root-1",
        started_at=0.0,
        offload_deadline=None,
        cancel_event=asyncio.Event(),
        cancel_reason=CancelReason.TASK_TIMEOUT,
    )
    wrapped = ToolResponse(
        content=[
            TextBlock(
                type="text",
                text=(
                    "<system-reminder>The tool call has been "
                    "interrupted by the user.</system-reminder>"
                ),
            ),
        ],
        id=ctx.tool_call_id,
        state=ToolResultState.INTERRUPTED,
    )

    normalized = coordinator._normalize_interrupted_result(wrapped, ctx)
    assert isinstance(normalized, ToolResponse)
    assert normalized.state == ToolResultState.INTERRUPTED
    assert normalized.metadata["cancel_reason"] == "task_timeout"
    assert "task timed out" in normalized.content[-1].text
    assert all("by the user" not in block.text for block in normalized.content)

    once = coordinator._normalize_interrupted_result(normalized, ctx)
    assert once is normalized
    cancel_response = coordinator._cancel_response(ctx)
    assert (
        coordinator._normalize_interrupted_result(cancel_response, ctx)
        is cancel_response
    )
    assert len(cancel_response.content) == 1


@pytest.mark.asyncio
async def test_error_chunk_drains_final_response_without_generator_exit():
    coordinator = ToolCoordinator(offload_on_deadline=False)
    tool_call = _ToolCall(id="call-error-final", name="error_tool")
    closed_at_error_chunk = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        tool_response = ToolResponse(id=tool_call.id)
        chunk = ToolChunk(
            content=[TextBlock(type="text", text="expected error")],
            state=ToolResultState.ERROR,
            is_last=True,
            id=tool_call.id,
        )
        tool_response.append_chunk(chunk)
        try:
            try:
                yield chunk
            except GeneratorExit:
                closed_at_error_chunk.set()
                raise
        finally:
            yield tool_response

    events = await _collect(
        coordinator.execute(
            tool_call=tool_call,
            next_handler=next_handler,
            session_id="session-error-final",
            agent_id="agent-1",
            root_session_id="root-1",
        ),
    )

    assert not closed_at_error_chunk.is_set()
    assert isinstance(events[-1], ToolResponse)
    assert events[-1].state == ToolResultState.ERROR
    assert events[-1].content[0].text == "expected error"


@pytest.mark.asyncio
async def test_completed_cache_keeps_final_response():
    """Finalize still allows get() via the short TTL completed cache."""
    coordinator = ToolCoordinator(offload_on_deadline=False)
    tool_call = _ToolCall(id="call-cache", name="fast_tool")

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        yield _text_response(tool_call.id, "cached-result")

    await _collect(
        coordinator.execute(
            tool_call=tool_call,
            next_handler=next_handler,
            session_id="session-cache",
            agent_id="agent-1",
            root_session_id="root-1",
        ),
    )

    # Hot table should not list it as in-flight
    assert all(
        e.ctx.tool_call_id != "call-cache" for e in coordinator.list_entries()
    )

    entry = coordinator.get("call-cache")
    assert entry is not None
    assert entry.final_response is not None
    assert entry.final_response.content[0].text == "cached-result"


@pytest.mark.asyncio
async def test_offload_policy_runtime_toggle():
    """offload_on_deadline can be toggled at runtime via the property."""
    coordinator = ToolCoordinator(offload_on_deadline=False)
    assert not coordinator.offload_on_deadline

    coordinator.offload_on_deadline = True
    assert coordinator.offload_on_deadline

    coordinator.offload_on_deadline = False
    assert not coordinator.offload_on_deadline


@pytest.mark.asyncio
async def test_extend_offload_deadline():
    """extend_offload_deadline should extend the offload wait time."""
    coordinator = ToolCoordinator(default_timeout_secs=0.5)
    tool_call = _ToolCall(id="call-extend", name="extend_tool")

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        await asyncio.sleep(0.1)
        yield _text_response(tool_call.id, "ok")

    task = asyncio.create_task(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-ext",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
    )

    await asyncio.sleep(0.01)
    ok = await coordinator.extend_offload_deadline(
        "call-extend",
        seconds=30,
    )
    assert ok is True

    events = await asyncio.wait_for(task, timeout=2)
    final = events[-1]
    assert isinstance(final, ToolResponse)
    assert final.content[0].text == "ok"


@pytest.mark.asyncio
async def test_extend_offload_deadline_rejects_after_offload():
    """extend_offload_deadline should return False for offloaded entries."""
    coordinator = ToolCoordinator(
        default_timeout_secs=0.001,
        offload_on_deadline=True,
    )
    tool_call = _ToolCall(id="call-ext-rej", name="slow_ext_tool")

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait

        await cancellable_wait(
            asyncio.sleep(1),
            fallback_secs=5.0,
            as_kill_deadline=True,
        )
        yield _text_response(tool_call.id, "done")

    events = await asyncio.wait_for(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-ext-rej",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
        timeout=2,
    )

    assert events[-1].metadata["offloaded"] is True

    ok = await coordinator.extend_offload_deadline(
        "call-ext-rej",
        seconds=10,
    )
    assert ok is False


@pytest.mark.asyncio
async def test_offload_does_not_set_cancel_event_background_keeps_running():
    """Regression #6056: auto-offload must not signal cancel_event.

    The background task must keep running after the foreground yields the
    offloaded ToolResponse.
    """
    coordinator = ToolCoordinator(
        default_timeout_secs=0.001,
        offload_on_deadline=True,
    )
    tool_call = _ToolCall(id="call-offload-alive", name="slow_tool")
    release = asyncio.Event()
    still_running = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait, get_call_context

        # Arm a long kill so seeded post-offload kill does not race this test.
        await cancellable_wait(
            asyncio.sleep(0.05),
            fallback_secs=5.0,
            as_kill_deadline=True,
        )
        ctx = get_call_context()
        assert ctx is not None
        assert not ctx.cancel_event.is_set()
        still_running.set()
        await release.wait()
        yield _text_response(tool_call.id, "bg-done")

    events = await asyncio.wait_for(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-offload-alive",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
        timeout=2,
    )

    assert events[-1].metadata.get("offloaded") is True
    entry = coordinator.get("call-offload-alive")
    assert entry is not None
    assert entry.status.value == "offloaded"
    assert not entry.ctx.cancel_event.is_set()
    assert entry.background_task is not None
    assert not entry.background_task.done()
    assert entry.ctx.kill_deadline is not None

    await asyncio.wait_for(still_running.wait(), timeout=1)
    release.set()
    await asyncio.wait_for(
        _wait_for_hint(coordinator, "session-offload-alive"),
        timeout=2,
    )
    assert (
        events[-1].metadata.get("qwenpaw_offload_instance_id")
        == entry.instance_id
    )


@pytest.mark.asyncio
async def test_keep_foreground_survives_offload_deadline_then_kill():
    """Regression #6245: with offload_on_deadline=False, clearing the
    offload deadline must not strand the session — kill_deadline still
    terminates and execute() returns.
    """
    coordinator = ToolCoordinator(
        default_timeout_secs=0.02,
        offload_on_deadline=False,
    )
    tool_call = _ToolCall(id="call-keep-kill", name="keep_kill_tool")

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait

        # Offload window (~0.02s) clears first; kill (~0.08s) must still fire.
        await cancellable_wait(
            asyncio.sleep(10),
            fallback_secs=0.08,
            as_kill_deadline=True,
        )
        yield _text_response(tool_call.id, "should not reach")

    events = await asyncio.wait_for(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-keep-kill",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
        timeout=5,
    )

    final = events[-1]
    assert isinstance(final, ToolResponse)
    assert "should not reach" not in final.content[0].text
    entry = coordinator.get("call-keep-kill")
    if entry is not None:
        assert entry.ctx.cancel_event.is_set()
        assert entry.ctx.cancel_reason == CancelReason.TIMEOUT


@pytest.mark.asyncio
async def test_keep_foreground_timeout_gt_hook_survives_offload_window():
    """Regression: tool timeout > hook offload must not be killed at offload.

    Mirrors chat_with_agent(timeout=600) under hook default_timeout=300 with
    keep_foreground: after offload clears, kill_deadline still bounds
    execution.
    """
    coordinator = ToolCoordinator(
        default_timeout_secs=0.05,
        offload_on_deadline=False,
    )
    tool_call = _ToolCall(id="call-long-timeout", name="chat_with_agent")

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait

        # Offload ~0.05s; tool timeout / kill ~0.2s.
        await cancellable_wait(
            asyncio.sleep(0.12),
            fallback_secs=0.25,
            as_kill_deadline=True,
        )
        yield _text_response(tool_call.id, "peer-reply")

    events = await asyncio.wait_for(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-long-timeout",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
        timeout=2,
    )

    final = events[-1]
    assert isinstance(final, ToolResponse)
    assert final.content[0].text == "peer-reply"
    assert final.metadata.get("offloaded") is not True


@pytest.mark.asyncio
async def test_keep_foreground_without_kill_cancels_on_offload_expiry():
    """#6245 without as_kill_deadline: keep_foreground must not hang forever.

    When offload expires and kill_deadline was never armed, fall back to
    cancel + grace/force so execute() returns.
    """
    coordinator = ToolCoordinator(
        default_timeout_secs=0.03,
        offload_on_deadline=False,
        cancel_grace_period_secs=0.05,
    )
    tool_call = _ToolCall(id="call-no-kill", name="sleep_only_tool")

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        # Non-cooperative: ignores cancel_event, never arms kill_deadline.
        await asyncio.sleep(10)
        yield _text_response(tool_call.id, "should not reach")

    events = await asyncio.wait_for(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-no-kill",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
        timeout=2,
    )

    final = events[-1]
    assert isinstance(final, ToolResponse)
    assert "should not reach" not in final.content[0].text
    entry = coordinator.get("call-no-kill")
    assert entry is not None
    assert entry.ctx.cancel_reason == CancelReason.TIMEOUT
    assert entry.force_cancelled is True


@pytest.mark.asyncio
async def test_foreground_cancel_force_cancels_non_cooperative_tool():
    """Foreground Cancel must grace then force_cancel non-cooperative tools."""
    coordinator = ToolCoordinator(
        offload_on_deadline=False,
        cancel_grace_period_secs=0.05,
    )
    tool_call = _ToolCall(id="call-fg-cancel", name="ignore_cancel_tool")

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        await asyncio.sleep(10)
        yield _text_response(tool_call.id, "should not reach")

    task = asyncio.create_task(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-fg-cancel",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
    )

    await asyncio.sleep(0.02)
    ok = await coordinator.cancel(
        "call-fg-cancel",
        reason=CancelReason.USER,
    )
    assert ok is True

    events = await asyncio.wait_for(task, timeout=2)
    final = events[-1]
    assert isinstance(final, ToolResponse)
    assert "should not reach" not in final.content[0].text
    entry = coordinator.get("call-fg-cancel")
    assert entry is not None
    assert entry.ctx.cancel_reason == CancelReason.USER
    assert entry.force_cancelled is True


@pytest.mark.asyncio
async def test_background_cancel_force_cancels_non_cooperative_tool():
    """Background Cancel must not busy-continue; grace + force instead."""
    coordinator = ToolCoordinator(
        default_timeout_secs=30.0,
        offload_on_deadline=False,
        cancel_grace_period_secs=0.05,
    )
    tool_call = _ToolCall(id="call-bg-cancel", name="bg_ignore_cancel")
    started = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        started.set()
        await asyncio.sleep(10)
        yield _text_response(tool_call.id, "should not reach")

    task = asyncio.create_task(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-bg-cancel",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    assert await coordinator.request_offload("call-bg-cancel") is True
    events = await asyncio.wait_for(task, timeout=2)
    assert events[-1].metadata.get("offloaded") is True

    entry = coordinator.get("call-bg-cancel")
    assert entry is not None
    assert entry.background_task is not None
    assert not entry.background_task.done()

    ok = await coordinator.cancel(
        "call-bg-cancel",
        reason=CancelReason.USER,
    )
    assert ok is True

    await asyncio.wait_for(entry.background_task, timeout=2)
    assert entry.force_cancelled is True
    assert entry.ctx.cancel_reason == CancelReason.USER


@pytest.mark.asyncio
async def test_offload_without_kill_seeds_kill_deadline():
    """Offload of unbound tools must seed kill_deadline (no forever bg)."""
    coordinator = ToolCoordinator(
        default_timeout_secs=0.02,
        offload_on_deadline=True,
    )
    tool_call = _ToolCall(id="call-seed-kill", name="unbound_tool")
    release = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        await release.wait()
        yield _text_response(tool_call.id, "bg-done")

    events = await asyncio.wait_for(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-seed-kill",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
        timeout=2,
    )
    assert events[-1].metadata.get("offloaded") is True
    entry = coordinator.get("call-seed-kill")
    assert entry is not None
    assert entry.ctx.kill_deadline is not None
    assert not entry.ctx.cancel_event.is_set()
    release.set()
    await asyncio.wait_for(
        _wait_for_hint(coordinator, "session-seed-kill"),
        timeout=2,
    )


@pytest.mark.asyncio
async def test_request_offload_rejects_when_no_kill_bound_available():
    """Manual offload without kill and without seedable timeout must fail."""
    coordinator = ToolCoordinator(
        default_timeout_secs=None,
        offload_on_deadline=False,
    )
    tool_call = _ToolCall(id="call-no-bound", name="no_timeout_tool")
    started = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        started.set()
        await asyncio.sleep(10)
        yield _text_response(tool_call.id, "done")

    task = asyncio.create_task(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-no-bound",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    entry = coordinator.get("call-no-bound")
    assert entry is not None
    assert entry.ctx.kill_deadline is None
    assert entry.ctx.offload_deadline is None

    ok = await coordinator.request_offload("call-no-bound")
    assert ok is False

    await coordinator.cancel(
        "call-no-bound",
        reason=CancelReason.USER,
        force=True,
    )
    await asyncio.wait_for(task, timeout=2)


@pytest.mark.asyncio
async def test_user_offload_message_tells_agent_not_to_rerun():
    """Manual offload ToolResponse must attribute the user and forbid rerun."""
    from qwenpaw.tool_calls._context import OffloadReason

    coordinator = ToolCoordinator(
        default_timeout_secs=30.0,
        offload_on_deadline=False,
    )
    tool_call = _ToolCall(id="call-user-offload", name="shell_tool")
    started = asyncio.Event()
    release = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait

        started.set()
        await cancellable_wait(
            release.wait(),
            fallback_secs=30.0,
            as_kill_deadline=True,
        )
        yield _text_response(tool_call.id, "done")

    task = asyncio.create_task(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-user-offload",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    assert await coordinator.request_offload(
        "call-user-offload",
        reason=OffloadReason.USER,
    )
    events = await asyncio.wait_for(task, timeout=2)
    text = events[-1].content[0].text
    assert "user moved tool" in text.lower() or "reason=user" in text
    assert "do not re-run" in text.lower()
    release.set()


@pytest.mark.asyncio
async def test_user_cancel_message_tells_agent_not_to_retry():
    """User cancel ToolResponse must say cancelled by user and not to retry."""
    coordinator = ToolCoordinator(
        offload_on_deadline=False,
        cancel_grace_period_secs=0.05,
    )
    tool_call = _ToolCall(id="call-user-msg", name="slow_tool")
    started = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        started.set()
        await asyncio.sleep(10)
        yield _text_response(tool_call.id, "should not reach")

    task = asyncio.create_task(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-user-msg",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    await coordinator.cancel(
        "call-user-msg",
        reason=CancelReason.USER,
        force=True,
    )
    events = await asyncio.wait_for(task, timeout=2)
    text = events[-1].content[0].text
    assert "cancelled by the user" in text.lower()
    assert "do not retry" in text.lower()


@pytest.mark.asyncio
async def test_force_cancel_sets_cancel_event_before_task_cancel():
    """force=True must set cancel_event so process bridges can stop workers."""
    coordinator = ToolCoordinator(
        offload_on_deadline=False,
        cancel_grace_period_secs=0.05,
    )
    tool_call = _ToolCall(id="call-force", name="force_tool")
    started = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        started.set()
        await asyncio.sleep(10)
        yield _text_response(tool_call.id, "should not reach")

    task = asyncio.create_task(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-force",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
    )

    await asyncio.wait_for(started.wait(), timeout=1)
    entry = coordinator.get("call-force")
    assert entry is not None
    assert not entry.ctx.cancel_event.is_set()

    ok = await coordinator.cancel(
        "call-force",
        reason=CancelReason.USER,
        force=True,
    )
    assert ok is True
    assert entry.ctx.cancel_event.is_set()
    assert entry.ctx.cancel_reason == CancelReason.USER
    assert entry.force_cancelled is True

    await asyncio.wait_for(task, timeout=2)


@pytest.mark.asyncio
async def test_cancel_running_for_session_is_scoped_and_skips_offloaded():
    """Chat Stop cancels only foreground tools in its session tree."""
    coordinator = ToolCoordinator(
        default_timeout_secs=30.0,
        offload_on_deadline=False,
    )
    release = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        await release.wait()
        yield _text_response(tool_call.id, "done")

    async def start(
        call_id: str,
        session_id: str,
        root_session_id: str,
        *,
        agent_id: str = "agent-1",
        root_agent_id: str = "",
        run_id: str = "run-a",
    ) -> asyncio.Task[list[Any]]:
        task = asyncio.create_task(
            _collect(
                coordinator.execute(
                    tool_call=_ToolCall(id=call_id),
                    next_handler=next_handler,
                    session_id=session_id,
                    agent_id=agent_id,
                    root_session_id=root_session_id,
                    root_agent_id=root_agent_id,
                    run_id=run_id,
                ),
            ),
        )
        async with asyncio.timeout(2):
            while coordinator.get(call_id, run_id) is None:
                await asyncio.sleep(0)
        return task

    direct = await start("call-direct", "session-a", "session-a")
    child = await start(
        "call-child",
        "session-a-child",
        "session-a",
        agent_id="child-agent",
        root_agent_id="agent-1",
        run_id="child-run",
    )
    successor = await start(
        "call-direct",
        "session-a",
        "session-a",
        run_id="run-b",
    )
    parent = coordinator.get("call-direct", "run-a")
    delegation = ForegroundChat("child-agent", "session-a-child")
    parent.ctx.foreground_chats[delegation.client_message_id] = delegation
    assert (
        coordinator.claim_foreground_chat(
            delegation.client_message_id,
            "other-agent",
            "session-a-child",
        )
        is None
    )
    assert (
        coordinator.claim_foreground_chat(
            delegation.client_message_id,
            "child-agent",
            "session-a-child",
        )
        is delegation
    )
    delegation.run_id = "child-run"
    child_successor = await start(
        "call-child",
        "session-a-child",
        "session-a",
        agent_id="child-agent",
        root_agent_id="agent-1",
        run_id="child-next",
    )
    other = await start("call-other", "session-b", "session-b")
    same_session = await start(
        "call-same-session",
        "session-a",
        "session-a",
        agent_id="other-agent",
    )
    other_child = await start(
        "call-other-child",
        "session-a-child",
        "session-a",
        agent_id="child-agent",
        root_agent_id="other-agent",
    )
    offloaded = await start("call-offloaded", "session-a", "session-a")
    assert await coordinator.request_offload("call-offloaded") is True
    await asyncio.wait_for(offloaded, timeout=2)

    count = await coordinator.cancel_running_for_session(
        "session-a",
        agent_id="agent-1",
        run_id="run-a",
    )
    assert count == 2
    await asyncio.wait_for(asyncio.gather(direct, child), timeout=2)

    direct_entry = coordinator.get("call-direct", "run-a")
    successor_entry = coordinator.get("call-direct", "run-b")
    assert successor_entry is not None and not successor_entry.ctx.is_cancelled
    assert not coordinator.get("call-child", "child-next").ctx.is_cancelled
    child_entry = coordinator.get("call-child", "child-run")
    other_entry = coordinator.get("call-other")
    offloaded_entry = coordinator.get("call-offloaded")
    assert direct_entry is not None and direct_entry.force_cancelled is True
    assert child_entry is not None and child_entry.force_cancelled is True
    assert other_entry is not None and other_entry.force_cancelled is False
    assert (
        offloaded_entry is not None
        and offloaded_entry.force_cancelled is False
    )
    for call_id in ("call-same-session", "call-other-child"):
        entry = coordinator.get(call_id)
        assert entry is not None and entry.force_cancelled is False

    release.set()
    await asyncio.wait_for(
        asyncio.gather(
            other,
            same_session,
            other_child,
            successor,
            child_successor,
        ),
        timeout=2,
    )
    assert offloaded_entry.background_task is not None
    await asyncio.wait_for(offloaded_entry.background_task, timeout=2)


@pytest.mark.asyncio
async def test_equal_timeout_budget_offloads_before_kill():
    """Default equal offload/kill budgets must still auto-offload.

    Regression for review P1: when hook timeout equals tool kill timeout,
    kill must not win at the same instant and skip backgrounding.
    """
    coordinator = ToolCoordinator(
        default_timeout_secs=0.08,
        offload_on_deadline=True,
    )
    tool_call = _ToolCall(id="call-equal-budget", name="equal_budget_tool")
    release = asyncio.Event()
    saw_cancel = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait

        # Arm kill to the same budget the coordinator resolved for offload.
        try:
            await cancellable_wait(
                release.wait(),
                fallback_secs=0.08,
                as_kill_deadline=True,
            )
        except asyncio.CancelledError:
            saw_cancel.set()
            raise
        yield _text_response(tool_call.id, "should-not-matter")

    events = await asyncio.wait_for(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-equal-budget",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
        timeout=2,
    )

    assert events[-1].metadata.get("offloaded") is True
    entry = coordinator.get("call-equal-budget")
    assert entry is not None
    assert entry.status.value == "offloaded"
    assert not entry.ctx.cancel_event.is_set()
    assert entry.ctx.kill_deadline is not None
    remaining = entry.ctx.kill_deadline - asyncio.get_running_loop().time()
    assert remaining > 0.02
    assert not saw_cancel.is_set()

    release.set()
    await asyncio.wait_for(
        _wait_for_hint(coordinator, "session-equal-budget"),
        timeout=2,
    )


@pytest.mark.asyncio
async def test_extend_kill_allows_tool_past_original_budget():
    """extend_kill must keep a tool alive past its first kill budget."""
    coordinator = ToolCoordinator(offload_on_deadline=False)
    tool_call = _ToolCall(id="call-extend-e2e", name="slow_tool")
    started = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait

        started.set()
        await cancellable_wait(
            asyncio.sleep(0.25),
            fallback_secs=0.08,
            as_kill_deadline=True,
        )
        yield _text_response(tool_call.id, "survived-extend")

    async def extend_soon() -> None:
        await started.wait()
        ok = await coordinator.extend_kill_deadline(
            "call-extend-e2e",
            seconds=1.0,
        )
        assert ok is True

    ext_task = asyncio.create_task(extend_soon())
    events = await asyncio.wait_for(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-extend-e2e",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
        timeout=2,
    )
    await ext_task
    assert any(
        getattr(evt, "content", None)
        and any(
            getattr(b, "text", "") == "survived-extend" for b in evt.content
        )
        for evt in events
    )


@pytest.mark.asyncio
async def test_extend_kill_keeps_chat_style_async_collect_alive():
    """chat_with_agent-style async wait must survive past original timeout."""
    coordinator = ToolCoordinator(offload_on_deadline=False)
    tool_call = _ToolCall(id="call-chat-extend", name="chat_with_agent")
    started = asyncio.Event()
    release = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait

        async def collect_hang() -> str:
            started.set()
            await release.wait()
            return "peer-ok"

        await cancellable_wait(
            collect_hang(),
            fallback_secs=0.08,
            as_kill_deadline=True,
        )
        yield _text_response(tool_call.id, "chat-survived-extend")

    async def extend_soon() -> None:
        await started.wait()
        ok = await coordinator.extend_kill_deadline(
            "call-chat-extend",
            seconds=1.0,
        )
        assert ok is True
        # Past original 0.08s kill budget; tool must still be running.
        await asyncio.sleep(0.08)
        assert release.is_set() is False
        release.set()

    ext_task = asyncio.create_task(extend_soon())
    events = await asyncio.wait_for(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-chat-extend",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
        timeout=2,
    )
    await ext_task
    assert any(
        getattr(evt, "content", None)
        and any(
            getattr(b, "text", "") == "chat-survived-extend"
            for b in evt.content
        )
        for evt in events
    )


@pytest.mark.asyncio
async def test_offloaded_rejects_clearing_kill_deadline():
    """OFFLOADED tasks must keep a hard kill bound (no_deadline refused)."""
    coordinator = ToolCoordinator(
        default_timeout_secs=0.05,
        offload_on_deadline=True,
    )
    tool_call = _ToolCall(id="call-no-clear-kill", name="bound_tool")
    release = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait

        await cancellable_wait(
            release.wait(),
            fallback_secs=5.0,
            as_kill_deadline=True,
        )
        yield _text_response(tool_call.id, "done")

    events = await asyncio.wait_for(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-no-clear-kill",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
        timeout=2,
    )
    assert events[-1].metadata.get("offloaded") is True

    ok = await coordinator.extend_kill_deadline(
        "call-no-clear-kill",
        no_deadline=True,
    )
    assert ok is False
    entry = coordinator.get("call-no-clear-kill")
    assert entry is not None
    assert entry.ctx.kill_deadline is not None

    release.set()
    await asyncio.wait_for(
        _wait_for_hint(coordinator, "session-no-clear-kill"),
        timeout=2,
    )


@pytest.mark.asyncio
async def test_extend_kill_refuses_past_max_internal_and_no_deadline():
    """API must not promise more than a tool's internal executor ceiling."""
    from qwenpaw.tool_calls import COORDINATOR_OWNED_EXEC_TIMEOUT_SECS

    coordinator = ToolCoordinator(offload_on_deadline=False)
    coordinator.hooks.register(
        "execute_shell_command",
        max_internal_timeout_secs=float(COORDINATOR_OWNED_EXEC_TIMEOUT_SECS),
    )
    tool_call = _ToolCall(id="call-cap", name="execute_shell_command")
    started = asyncio.Event()
    release = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        from qwenpaw.tool_calls import cancellable_wait

        started.set()
        await cancellable_wait(
            release.wait(),
            fallback_secs=30.0,
            as_kill_deadline=True,
        )
        yield _text_response(tool_call.id, "done")

    task = asyncio.create_task(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-cap",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    entry = coordinator.get("call-cap")
    assert entry is not None

    # Jump kill near the ceiling, then refuse another +30 days.
    loop = asyncio.get_running_loop()
    entry.ctx.kill_deadline = (
        entry.ctx.started_at + float(COORDINATOR_OWNED_EXEC_TIMEOUT_SECS) - 1.0
    )
    ok = await coordinator.extend_kill_deadline("call-cap", seconds=86400.0)
    assert ok is False
    ok_clear = await coordinator.extend_kill_deadline(
        "call-cap",
        no_deadline=True,
    )
    assert ok_clear is False
    assert entry.ctx.kill_deadline is not None

    # Small extend still under the ceiling succeeds.
    ok_small = await coordinator.extend_kill_deadline("call-cap", seconds=0.5)
    assert ok_small is True
    assert entry.ctx.kill_deadline <= (
        entry.ctx.started_at
        + float(COORDINATOR_OWNED_EXEC_TIMEOUT_SECS)
        + 1e-6
    )
    assert entry.ctx.kill_deadline > loop.time()

    await coordinator.cancel("call-cap", force=True)
    release.set()
    await asyncio.wait_for(task, timeout=2)


@pytest.mark.asyncio
async def test_request_offload_rejects_short_kill_without_bound():
    """Refuse offload when kill remaining is tiny and cannot be topped up."""
    coordinator = ToolCoordinator(
        default_timeout_secs=None,
        offload_on_deadline=False,
    )
    tool_call = _ToolCall(id="call-short-kill", name="delegate_external_agent")
    started = asyncio.Event()

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        started.set()
        await asyncio.sleep(10)
        yield _text_response(tool_call.id, "done")

    task = asyncio.create_task(
        _collect(
            coordinator.execute(
                tool_call=tool_call,
                next_handler=next_handler,
                session_id="session-short-kill",
                agent_id="agent-1",
                root_session_id="root-1",
            ),
        ),
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    entry = coordinator.get("call-short-kill")
    assert entry is not None
    entry.ctx.kill_deadline = asyncio.get_running_loop().time() + 0.01

    ok = await coordinator.request_offload("call-short-kill")
    assert ok is False

    await coordinator.cancel(
        "call-short-kill",
        reason=CancelReason.USER,
        force=True,
    )
    await asyncio.wait_for(task, timeout=2)


@pytest.fixture()
def _coordinator_caplog(caplog: pytest.LogCaptureFixture):
    """Capture logs from qwenpaw.tool_calls._coordinator."""
    target = logging.getLogger("qwenpaw")
    old_propagate = target.propagate
    target.propagate = True
    with caplog.at_level(
        logging.ERROR,
        logger="qwenpaw.tool_calls._coordinator",
    ):
        yield
    target.propagate = old_propagate


@pytest.mark.asyncio
async def test_drain_logs_handler_exception(_coordinator_caplog, caplog):
    """Exceptions in next_handler must be logged with traceback."""
    coordinator = ToolCoordinator()
    tool_call = _ToolCall(id="call-drain-err", name="boom_tool")

    should_fail = True

    async def next_handler(
        tool_call: _ToolCall,
    ) -> AsyncGenerator[Any, None]:
        if should_fail:
            raise RuntimeError("handler exploded")
        yield _text_response(tool_call.id, "unreachable")

    events = await _collect(
        coordinator.execute(
            tool_call=tool_call,
            next_handler=next_handler,
            session_id="session-drain-err",
            agent_id="agent-1",
            root_session_id="root-1",
        ),
    )

    assert len(events) == 1
    response = events[0]
    assert response.state == ToolResultState.ERROR
    assert "Tool error: handler exploded" in response.content[0].text

    error_records = [
        record
        for record in caplog.records
        if record.levelno == logging.ERROR
        and "Tool handler failed" in record.getMessage()
    ]
    assert len(error_records) == 1
    assert "RuntimeError: handler exploded" in caplog.text


@pytest.mark.parametrize("result_ready_first", [True, False])
async def test_completed_run_forwards_unread_background_result_once(
    result_ready_first,
):
    coordinator = ToolCoordinator(default_timeout_secs=30)
    results = BackgroundToolResults()
    started, completed = asyncio.Queue(), asyncio.Queue()
    instances = {}
    releases = {name: asyncio.Event() for name in ("old", "new")}

    async def tool(tool_call):
        started.put_nowait(tool_call.name)
        await releases[tool_call.name].wait()
        yield _text_response(tool_call.id, tool_call.name)

    async def on_completion(entry):
        completed.put_nowait(entry.ctx.tool_name)

    coordinator.on_completion(on_completion)
    async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
        try:
            # A later step can reuse the same tool ID before the old call exits.
            for name in releases:
                response = tasks.create_task(
                    _collect(
                        coordinator.execute(
                            _ToolCall(id="sales", name=name),
                            tool,
                            session_id="shared",
                            agent_id="owner",
                            root_session_id="shared",
                            run_id="A",
                            background_results=results,
                        ),
                    ),
                )
                assert await started.get() == name
                [entry] = [
                    item
                    for item in coordinator.list_entries()
                    if item.ctx.tool_name == name
                ]
                instances[name] = entry.instance_id
                assert await coordinator.request_offload(entry)
                await response

            if not result_ready_first:
                results.finish_run("A", "completed")
                assert results.pop_hints("B") == []
            order = ("old", "new") if result_ready_first else ("new", "old")
            for name in order:
                releases[name].set()
                assert await completed.get() == name
                assert coordinator.get("sales", "A") is None
                for label, instance in instances.items():
                    found = coordinator.get("sales", "A", instance_id=instance)
                    assert found.ctx.tool_name == label
                if result_ready_first:
                    assert results.pop_hints("B") == []
            if result_ready_first:
                results.finish_run("A", "completed")
        finally:
            for release in releases.values():
                release.set()

    hints = results.pop_hints("B")
    assert len(hints) == 2
    assert {
        hint.content[-1].text: hint.metadata["instance_id"] for hint in hints
    } == instances
    assert results.pop_hints("B") == []


@pytest.mark.asyncio
async def test_late_offloaded_result_is_delivered_only_to_its_run():
    coordinator = ToolCoordinator(default_timeout_secs=30.0)
    started, release, completed = (asyncio.Event() for _ in range(3))

    async def tool(tool_call):
        started.set()
        await release.wait()
        yield _text_response(tool_call.id, "result from first run")

    async def on_completion(entry):
        completed.set()

    coordinator.on_completion(on_completion)
    async with asyncio.timeout(3):
        response = asyncio.create_task(
            _collect(
                coordinator.execute(
                    _ToolCall(id="late"),
                    tool,
                    session_id="shared",
                    agent_id="owner",
                    root_session_id="shared",
                    run_id="first",
                ),
            ),
        )
        try:
            await started.wait()
            assert await coordinator.request_offload("late")
            await response
            assert (
                await coordinator.cancel_running_for_session(
                    "shared",
                    agent_id="owner",
                    run_id="first",
                )
                == 0
            )
            release.set()
            await completed.wait()
            assert (
                await coordinator.pop_pending_hints("shared", run_id="second")
                == []
            )
            assert await coordinator.pop_pending_hints("shared") == []
            [hint] = await coordinator.pop_pending_hints(
                "shared",
                run_id="first",
            )
            assert "result from first run" in str(hint.content)
            assert (
                await coordinator.pop_pending_hints("shared", run_id="first")
                == []
            )
        finally:
            release.set()
            await asyncio.gather(response, return_exceptions=True)


@pytest.mark.asyncio
async def test_call_id_reuse_requires_a_run_when_active_calls_overlap():
    coordinator = ToolCoordinator(default_timeout_secs=30)
    started = asyncio.Queue()
    release = asyncio.Event()

    async def settled(tool_call):
        yield _text_response(tool_call.id, "previous result")

    async def blocked(tool_call):
        started.put_nowait(None)
        await release.wait()
        yield _text_response(tool_call.id, "current result")

    async def execute(run_id, handler):
        return await _collect(
            coordinator.execute(
                _ToolCall(id="reused"),
                handler,
                session_id="shared",
                agent_id="owner",
                root_session_id="shared",
                run_id=run_id,
            ),
        )

    await execute("settled", settled)
    async with asyncio.timeout(3):
        calls = [
            asyncio.create_task(execute(run_id, blocked))
            for run_id in ("first", "second")
        ]
        try:
            await started.get()
            await started.get()
            assert coordinator.get("reused", session_id="shared") is None
            assert not await coordinator.cancel("reused", session_id="shared")
            assert coordinator.get("reused", "settled").status == (
                ToolCallStatus.COMPLETED
            )
            assert coordinator.get("reused", "first").status == (
                ToolCallStatus.RUNNING
            )
            assert coordinator.get("reused", "second").status == (
                ToolCallStatus.RUNNING
            )
        finally:
            release.set()
            await asyncio.gather(*calls, return_exceptions=True)


@pytest.mark.asyncio
async def test_background_result_requires_instance_for_reused_id():
    from agentscope.message import Msg

    results = BackgroundToolResults()
    first = results.start("run", "call", "shell", "first")
    second = results.start("run", "call", "shell", "second")
    for item in (second, first):
        content = [TextBlock(text=item.key[2])]
        hint = Msg(name="system", content=content, role="assistant")
        results.complete(item, hint)
    ambiguous = await results.read_background_result("run", "call")
    assert "instance_id" in ambiguous.content[0].text
    for instance in ("first", "second"):
        chunk = await results.read_background_result("run", "call", instance)
        assert chunk.content[0].text == instance
    assert not results
