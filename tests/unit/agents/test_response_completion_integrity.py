# -*- coding: utf-8 -*-
"""Exercise completion integrity through real provider and agent code."""

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest
from agentscope.agent import ReActConfig
from agentscope.credential import DashScopeCredential, OpenAICredential
from agentscope.event import ReplyEndEvent
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import (
    Base64Source,
    DataBlock,
    Msg,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolResultState,
    URLSource,
)
from agentscope.model import ChatModelBase
from agentscope.model._model_response import ChatResponse, FinishedReason
from agentscope.tool import FunctionTool, ToolChunk, Toolkit

from qwenpaw.agents.acp.server import _EnvelopeTracker
from qwenpaw.agents.context.scroll.serialize import msg_to_entries
from qwenpaw.agents.react_agent import QwenPawAgent
from qwenpaw.app.agent_context import scoped_session_id
from qwenpaw.config.config import AgentProfileConfig
from qwenpaw.app.chats.utils import (
    agentscope_msg_to_message,
    clean_display_text,
)
from qwenpaw.loop.gates import StopAction, StopHandlerResult
from qwenpaw.loop.gates.completion import CompletionRubricGate
from qwenpaw.modes.goal.goal_mode import GoalMode, GoalSession
from qwenpaw.modes.goal.tools import make_update_goal
from qwenpaw.providers.dashscope_provider import _DashScopeChatModelCompat
from qwenpaw.providers.fallback_chat_model import FallbackChatModel
from qwenpaw.providers.openai_chat_model_compat import OpenAIChatModelCompat
from qwenpaw.providers.retry_chat_model import RetryChatModel
from qwenpaw.runtime.envelope import Envelope
from qwenpaw.runtime.executor import AgentExecutor
from qwenpaw.runtime.tool_guard import GuardedFunctionTool
from qwenpaw.tool_calls import (
    ToolCoordinator,
    ToolCoordinatorMiddleware,
    cancellable_wait,
)
from qwenpaw.tool_calls._context import CancelReason


@asynccontextmanager
async def model_response(provider, stream, replies, body=None):
    """Serve deterministic wire responses without a real model or API key."""
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        reply = replies[min(len(requests) - 1, len(replies) - 1)]
        content, reasoning, reason = reply
        if not isinstance(content, dict):
            content = {f"content": content}
        message = {f"role": f"assistant", **content}
        if reasoning:
            message[f"reasoning_content"] = reasoning
        common = {f"id": f"completion", f"created": 1, f"model": f"test"}
        if not stream:
            return httpx.Response(
                200,
                json={
                    **common,
                    f"object": f"chat.completion",
                    f"choices": [
                        {
                            f"index": 0,
                            f"message": message,
                            f"finish_reason": reason,
                        },
                    ],
                },
            )
        if body is not None:
            return httpx.Response(
                200,
                stream=body,
                headers={f"content-type": f"text/event-stream"},
            )
        frames = []
        deltas = [message]
        if isinstance(message[f"content"], list):
            deltas = [{f"content": s} for s in message[f"content"]]
        for delta in [*deltas, {}]:
            chunk = {
                **common,
                f"object": f"chat.completion.chunk",
                f"choices": [
                    {
                        f"index": 0,
                        f"delta": delta,
                        f"finish_reason": None if delta else reason,
                    },
                ],
            }
            frames.append(f"data: {json.dumps(chunk)}\n\n")
        frames.append(f"data: [DONE]\n\n")
        return httpx.Response(
            200,
            text=f"".join(frames),
            headers={f"content-type": f"text/event-stream"},
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond),
    ) as client:
        credential_type, model_type = (
            (DashScopeCredential, _DashScopeChatModelCompat)
            if provider == f"dashscope"
            else (OpenAICredential, OpenAIChatModelCompat)
        )
        model = model_type(
            credential=credential_type(
                api_key=f"test-key",
                base_url=f"https://example.test/v1",
            ),
            model=f"test",
            stream=stream,
            max_retries=0,
            context_size=32768,
            client_kwargs={f"http_client": client},
        )
        try:
            yield model, requests
        finally:
            await model.client.close()


def make_agent(model, middlewares=None):
    """Build an agent with an empty toolkit and optional middleware."""
    return QwenPawAgent(
        name=f"test",
        model=RetryChatModel(model),
        system_prompt=f"Answer the question.",
        toolkit=Toolkit(tools=[]),
        react_config=ReActConfig(max_iters=3),
        middlewares=middlewares or [],
        agent_config=AgentProfileConfig(id=f"test", name=f"Test"),
    )


def question():
    return Msg(
        name=f"user",
        role=f"user",
        content=[TextBlock(text=f"What is six times seven?")],
    )


def goal_call(answer, status=f"complete"):
    """Return an OpenAI-compatible tool call with optional preceding text."""
    call = {
        f"index": 0,
        f"id": f"goal-1",
        f"type": f"function",
        f"function": {
            f"name": f"update_goal",
            f"arguments": json.dumps({f"status": status}),
        },
    }
    return {f"content": answer, f"tool_calls": [call]}, None, f"tool_calls"


@asynccontextmanager
async def goal_agent(replies, provider=f"dashscope", stream=True, active=True):
    """Exercise the built-in tool through the runtime wrapper."""
    mode = GoalMode()
    if active:
        mode.sessions[f"demo"] = GoalSession(goal=f"Calculate the answer.")
    with scoped_session_id(f"demo"):
        async with model_response(provider, stream, replies) as (model, calls):
            agent = make_agent(
                model,
                middlewares=[ToolCoordinatorMiddleware(ToolCoordinator())],
            )
            tool = GuardedFunctionTool(make_update_goal(mode))
            await agent.toolkit.add_tool(tool)
            yield agent, calls


@pytest.mark.parametrize(f"provider", [f"openai", f"dashscope"])
@pytest.mark.parametrize(f"stream", [False, True])
@pytest.mark.parametrize(f"tail", [f"⟦ done ⟧", f"〚 done |"])
async def test_goal_headline_reuses_delivered_answer(provider, stream, tail):
    replies = [goal_call(f"42"), (tail, f"Thought", f"stop")]
    async with goal_agent(replies, provider, stream) as (agent, calls):
        answer = await agent.reply(inputs=question())
        assert len(calls) == 2
        assert answer.get_text_content() == f"42"
        assert len(answer.content) == 1
        stored = agent.state.context[-1]
        assert stored.id == answer.id
        texts = [b.text for b in stored.get_content_blocks(f"text")]
        assert texts == [f"42", tail]
        assert msg_to_entries(stored)[0].headline == (
            f"done" if tail.endswith(f"⟧") else None
        )
        restored = Msg.from_dict(stored.model_dump())
        history = agentscope_msg_to_message(restored)
        visible = [
            part.text
            for message in history
            if message.type.value == f"message"
            for part in message.content
            if part.text
        ]
        assert visible == [f"42"]


@pytest.mark.parametrize(
    f"tail",
    [
        [f"⟦", f" done ", f"⟧"],
        [f"⟦ done", f" |"],
        [f"<!", f"-- ⟦ done ⟧ --", f">"],
    ],
)
async def test_goal_headline_completes_without_replaying_answer(tail):
    replies = [goal_call(f"42"), (tail, None, f"stop")]
    async with goal_agent(replies) as (agent, calls):
        envelope = Envelope(session_id=f"demo")
        tracker = _EnvelopeTracker()
        chunks = []
        executor = AgentExecutor(agent, envelope)
        async for event in executor.run([question()]):
            for update in tracker.process(event):
                if update.session_update == f"agent_message_chunk":
                    chunks.append(update.content.text)
        assert f"".join(chunks).count(f"42") == 1
        final = [event async for event in envelope.finalize()][-1]
        assert len(calls) == 2
        assert final.status.value == f"completed"
        texts = [
            getattr(part, f"text", None)
            for msg in final.output
            for part in msg.content
        ]
        assert texts.count(f"42") == 1


async def test_goal_technical_title_preserves_code_formatting():
    tail = f"⟦ Fixed </div> | A --> B ⟧"
    code = f"    return 42\n"
    replies = [goal_call(code), (tail, None, f"stop")]
    async with goal_agent(replies) as (agent, calls):
        answer = await agent.reply(inputs=question())
        assert answer.get_text_content() == code
        assert len(calls) == 2


@pytest.mark.parametrize(f"before", [None, f"Marking complete."])
async def test_goal_prefers_new_answer(before):
    replies = [goal_call(before), (f"42", None, f"stop")]
    async with goal_agent(replies) as (agent, calls):
        answer = await agent.reply(inputs=question())
        assert answer.get_text_content() == f"42"
        assert len(calls) == 2


@pytest.mark.parametrize(
    (f"before", f"status", f"active", f"tail", f"reason"),
    [
        (None, f"complete", True, f"⟦ done ⟧", f"stop"),
        (f"⟦ title ⟧", f"complete", True, f"⟦ done ⟧", f"stop"),
        (f"⟦ a ⟧\n⟦ b ⟧", f"complete", True, f"⟦ done ⟧", f"stop"),
        (f"42", f"blocked", True, f"⟦ done ⟧", f"stop"),
        (f"42", f"complete", False, f"⟦ done ⟧", f"stop"),
        (f"42", f"complete", True, f"⟦ done", f"length"),
        (f"42", f"complete", True, f"⟦ done ⟧", f"content_filter"),
        (f"42", f"complete", True, f"⟦ done ⟧", None),
        (f"42", f"complete", True, None, f"stop"),
        (f"42", f"complete", True, f" \n", f"stop"),
        (f"42", f"complete", True, f"⟦", f"stop"),
        (f"42", f"complete", True, f"⟦ one ⟧⟦ two ⟧", f"stop"),
    ],
)
async def test_goal_rejects_unsafe_reuse(before, status, active, tail, reason):
    replies = [goal_call(before, status), (tail, None, reason)]
    async with goal_agent(replies, active=active) as (agent, calls):
        with pytest.raises(RuntimeError, match=f"empty answer"):
            await agent.reply(inputs=question())
        assert len(calls) == 2


async def test_goal_rejects_multiple_tool_calls():
    message, _, reason = goal_call(f"42")
    call = message[f"tool_calls"][0]
    message[f"tool_calls"].append({**call, f"index": 1, f"id": f"goal-2"})
    replies = [(message, None, reason), (f"⟦ done ⟧", None, f"stop")]
    async with goal_agent(replies) as (agent, calls):
        with pytest.raises(RuntimeError, match=f"empty answer"):
            await agent.reply(inputs=question())
        assert len(calls) == 2


async def test_goal_does_not_reuse_earlier_progress():
    early, _, reason = goal_call(f"Starting work.", f"invalid")
    early[f"tool_calls"][0][f"id"] = f"earlier"
    replies = [
        (early, None, reason),
        goal_call(None),
        (f"⟦ done ⟧", None, f"stop"),
    ]
    async with goal_agent(replies) as (agent, calls):
        with pytest.raises(RuntimeError, match=f"empty answer"):
            await agent.reply(inputs=question())
        assert len(calls) == 3


async def test_goal_answer_is_scoped_to_one_reply():
    replies = [goal_call(f"42"), (f"⟦ done ⟧", None, f"stop")]
    async with goal_agent(replies) as (agent, calls):
        await agent.reply(inputs=question())
        with pytest.raises(RuntimeError, match=f"empty answer"):
            await agent.reply(inputs=question())
        assert len(calls) == 3


@pytest.mark.parametrize(f"fault", [f"id", f"error", f"cancel", f"metadata"])
async def test_goal_requires_matching_success_result(fault):
    replies = [goal_call(f"42"), (f"⟦ done ⟧", None, f"stop")]
    async with goal_agent(replies) as (agent, calls):
        save = agent._save_to_context

        def change_result(blocks, usage=None):
            for block in blocks:
                if isinstance(block, ToolResultBlock):
                    if fault == f"id":
                        block.id = f"unrelated"
                    elif fault == f"error":
                        block.state = ToolResultState.ERROR
                    elif fault == f"cancel":
                        block.state = ToolResultState.INTERRUPTED
                    else:
                        block.metadata.clear()
            save(blocks, usage)

        agent._save_to_context = change_result
        with pytest.raises(RuntimeError, match=f"empty answer"):
            await agent.reply(inputs=question())
        assert len(calls) == 2


async def test_goal_does_not_override_stop_handler():
    replies = [goal_call(f"42"), (f"⟦ done ⟧", None, f"stop")]

    async def replace(final):
        if final is not None:
            final = final.model_copy(update={f"content": []})
        return StopHandlerResult(
            action=StopAction.TERMINATE,
            final_message=final,
        )

    async with goal_agent(replies) as (agent, calls):
        agent._run_stop_handlers = replace
        with pytest.raises(RuntimeError, match=f"empty answer"):
            await agent.reply(inputs=question())
        assert len(calls) == 2


async def test_goal_does_not_answer_a_new_instruction_with_old_text():
    replies = [goal_call(f"42"), (f"⟦ done ⟧", None, f"stop")]

    async def continue_after_tool(final):
        if final is None:
            return StopHandlerResult(
                action=StopAction.INTERRUPT_AND_CONTINUE,
                inject_on_tool_call=True,
                continuation_message=f"Now verify the calculation.",
            )
        return StopHandlerResult(action=StopAction.TERMINATE)

    async with goal_agent(replies) as (agent, calls):
        agent._run_stop_handlers = continue_after_tool
        with pytest.raises(RuntimeError, match=f"empty answer"):
            await agent.reply(inputs=question())
        assert len(calls) == 2


@pytest.mark.parametrize(f"provider", [f"openai", f"dashscope"])
@pytest.mark.parametrize(f"stream", [False, True])
@pytest.mark.parametrize(
    f"content",
    [
        f"",
        f" \n",
        f"⟦ Internal index title ⟧",
        f"<!-- ⟦ Internal index title ⟧ -->",
        f"〚 Internal index title 〛",
        f"⟦ Unfinished index title",
    ],
)
async def test_empty_terminal_answer_is_not_completed(
    provider,
    stream,
    content,
):
    async with model_response(
        provider,
        stream,
        [(content, f"Thinking" if content else None, f"stop")],
    ) as (model, requests):
        agent = make_agent(model)
        with pytest.raises(RuntimeError, match=f"empty|answer|output"):
            _ = [event async for event in agent._reply(inputs=question())]
        assert len(requests) == 1


@pytest.mark.parametrize(f"provider", [f"openai", f"dashscope"])
@pytest.mark.parametrize(f"stream", [False, True])
async def test_thinking_only_still_continues(provider, stream):
    replies = [(None, f"Thinking", f"stop"), (f"42", None, f"stop")]
    async with model_response(provider, stream, replies) as (model, requests):
        events = [
            event
            async for event in make_agent(model)._reply(
                inputs=question(),
            )
        ]
        assert len(requests) == 2
        assert [
            e.get_text_content() for e in events if isinstance(e, Msg)
        ] == [
            f"42",
        ]
        assert any(isinstance(e, ReplyEndEvent) for e in events)


@pytest.mark.parametrize(f"provider", [f"openai", f"dashscope"])
@pytest.mark.parametrize(f"stream", [False, True])
@pytest.mark.parametrize(f"reason", [f"stop", f"length"])
async def test_finish_reason_survives_to_sse_and_history(
    provider,
    stream,
    reason,
):
    async with model_response(
        provider,
        stream,
        [(f"partial answer", None, reason)],
    ) as (model, _requests):
        agent = make_agent(model)
        envelope = Envelope(session_id=f"test")
        _ = [
            event
            async for event in AgentExecutor(agent, envelope).run(
                [question()],
            )
        ]
        final = [event async for event in envelope.finalize()][-1]
        completion = {
            f"finish_reason": reason,
            f"truncated": reason == f"length",
        }
        assert final.metadata[f"qwenpaw_model_completion"] == completion
        assert (
            agent.state.context[-1].metadata[f"qwenpaw_model_completion"]
            == completion
        )
        assert any(
            getattr(part, f"text", None) == f"partial answer"
            for message in final.output
            for part in message.content
        )
        restored = Msg.from_dict(agent.state.context[-1].model_dump())
        history = agentscope_msg_to_message(restored)
        assert (
            history[-1].metadata[f"metadata"][f"qwenpaw_model_completion"]
            == completion
        )


async def test_concurrent_provider_calls_keep_their_finish_reasons():
    async with model_response(
        f"openai",
        True,
        [(f"first", None, f"length"), (f"second", None, f"stop")],
    ) as (model, _requests):

        async def consume():
            response = await model(messages=[question()])
            chunks = []
            while True:
                try:
                    chunks.append(await asyncio.create_task(anext(response)))
                except StopAsyncIteration:
                    break
            return chunks[-1]

        first, second = await asyncio.gather(consume(), consume())
        reasons = [
            response.metadata[f"qwenpaw_model_completion"][f"finish_reason"]
            for response in (first, second)
        ]
        assert sorted(reasons) == [f"length", f"stop"]


class _BlockModel(ChatModelBase):
    """Return native blocks to exercise non-text and interruption paths."""

    def __init__(self, blocks, reason=FinishedReason.COMPLETED):
        super().__init__(
            credential=None,
            model=f"blocks",
            parameters=ChatModelBase.Parameters(),
            stream=False,
            context_size=32768,
        )
        self.blocks = blocks
        self.reason = reason
        self.formatter = OpenAIChatFormatter()

    async def __call__(self, *args, **kwargs):
        return ChatResponse(
            content=self.blocks,
            is_last=True,
            finished_reason=self.reason,
        )


@pytest.mark.parametrize(
    f"block",
    [
        DataBlock(source=Base64Source(media_type=f"image/png", data=f"YWJj")),
        DataBlock(
            source=URLSource(
                media_type=f"audio/wav",
                url=f"https://example.test/a.wav",
            ),
        ),
        ToolCallBlock(id=f"lookup", name=f"lookup", input=f"{{}}"),
    ],
)
async def test_valid_non_text_outputs_are_not_empty_answers(block):
    agent = make_agent(_BlockModel([block]))
    events = [event async for event in agent._reasoning()]
    assert events


async def test_cancelled_empty_response_keeps_interruption_semantics():
    agent = make_agent(_BlockModel([], FinishedReason.INTERRUPTED))
    events = [event async for event in agent._reasoning()]
    assert not any(isinstance(event, Msg) for event in events)
    assert events[-1].finished_reason == FinishedReason.INTERRUPTED


@pytest.mark.parametrize(
    ("tool_count", "concurrent"),
    [(1, True), (2, True), (1, False)],
)
@pytest.mark.parametrize(
    "reason",
    [CancelReason.USER, CancelReason.TIMEOUT, CancelReason.TASK_TIMEOUT],
)
async def test_cancelled_tool_turn_does_not_restart_calls(
    tool_count,
    concurrent,
    reason,
    monkeypatch,
):
    """Exercise Stop through the real agent, coordinator and heartbeat."""
    started = asyncio.Event()
    running = asyncio.Event()
    release = asyncio.Event()
    calls = []
    cleaned = []
    monkeypatch.setattr(
        "qwenpaw.runtime.executor.HEARTBEAT_INTERVAL_SECONDS",
        0.01,
    )

    async def waiting_tool(index: int):
        """Wait until cancelled, recording every execution and cleanup."""
        calls.append(index)
        if len(calls) == tool_count:
            started.set()
        try:
            await cancellable_wait(release.wait())
        finally:
            cleaned.append(index)
        return ToolChunk(content=[TextBlock(text="finished")])

    coordinator = ToolCoordinator(cancel_grace_period_secs=0.2)
    model = _BlockModel(
        [
            ToolCallBlock(
                id=f"stop-{index}",
                name="waiting_tool",
                input=json.dumps({"index": index}),
            )
            for index in range(tool_count)
        ],
    )
    agent = QwenPawAgent(
        name="test",
        model=model,
        system_prompt="Run the requested tool.",
        toolkit=Toolkit(
            tools=[
                FunctionTool(
                    waiting_tool,
                    is_concurrency_safe=concurrent,
                ),
            ],
        ),
        react_config=ReActConfig(max_iters=3),
        middlewares=[ToolCoordinatorMiddleware(coordinator)],
        agent_config=AgentProfileConfig(id="test", name="Test"),
        request_context={"session_id": "test", "agent_id": "test"},
    )

    async def consume():
        async for event in AgentExecutor(agent, Envelope("test")).run(
            [question()],
        ):
            if getattr(event, "type", None) == "heartbeat":
                if started.is_set():
                    running.set()

    producer = asyncio.create_task(consume())
    try:
        await asyncio.wait_for(running.wait(), timeout=2)
        assert (
            await coordinator.cancel_running_for_session(
                "test",
                agent_id="test",
                reason=reason,
            )
            == tool_count
        )
        producer.cancel(reason.value)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(producer, timeout=2)

        async def wait_for_interrupted_results():
            while agent.state.get_unfinished_tool_calls(agent.name):
                assert len(calls) <= tool_count
                await asyncio.sleep(0.01)

        await asyncio.wait_for(wait_for_interrupted_results(), timeout=2)
        assert sorted(calls) == list(range(tool_count))
        assert sorted(cleaned) == list(range(tool_count))
        assert not agent.state.get_unfinished_tool_calls(agent.name)
        results = [
            block
            for message in agent.state.context
            for block in message.content
            if isinstance(block, ToolResultBlock)
        ]
        assert len(results) == tool_count
        assert all(r.state == ToolResultState.INTERRUPTED for r in results)
        for index in range(tool_count):
            entry = coordinator.get(f"stop-{index}")
            assert entry.ctx.cancel_reason == reason
            assert entry.background_task.done()

        # A new user turn remains usable and cannot replay the old calls.
        model.blocks = [TextBlock(text="AFTER-STOP")]
        events = [event async for event in agent._reply(inputs=question())]
        assert events[-1].get_text_content() == "AFTER-STOP"
        assert sorted(calls) == list(range(tool_count))
    finally:
        release.set()
        producer.cancel()
        await asyncio.gather(producer, return_exceptions=True)
        await coordinator.shutdown()


async def test_stop_handler_can_replace_an_empty_answer():
    agent = make_agent(_BlockModel([]))

    async def stop_handler(_message):
        return StopHandlerResult(
            action=StopAction.TERMINATE,
            final_message=Msg(
                name=f"test",
                role=f"assistant",
                content=[TextBlock(text=f"Explicit stop result")],
            ),
        )

    agent._run_stop_handlers = stop_handler
    events = [event async for event in agent._reasoning()]
    assert events[-1].get_text_content() == f"Explicit stop result"


async def test_stop_handler_can_continue_after_an_empty_answer():
    agent = make_agent(_BlockModel([]))

    async def stop_handler(_message):
        return StopHandlerResult(
            action=StopAction.INTERRUPT_AND_CONTINUE,
            continuation_message=f"Finish the task.",
        )

    agent._run_stop_handlers = stop_handler
    events = [event async for event in agent._reasoning()]
    assert not any(isinstance(event, Msg) for event in events)
    assert agent.state.context[-1].get_text_content() == f"Finish the task."


async def test_empty_answer_produces_a_failed_sse_response():
    agent = make_agent(
        _BlockModel(
            [ThinkingBlock(thinking=f"Thought"), TextBlock(text=f" ")],
        ),
    )
    envelope = Envelope()
    with pytest.raises(RuntimeError) as failure:
        _ = [
            event
            async for event in AgentExecutor(agent, envelope).run([question()])
        ]
    final = [
        event async for event in envelope.error_envelope(str(failure.value))
    ][-1]
    assert final.status.value == f"failed"
    assert f"empty answer" in final.error[f"message"]


async def test_later_success_does_not_inherit_earlier_truncation():
    replies = [(None, f"Thinking", f"length"), (f"42", None, f"stop")]
    async with model_response(f"dashscope", True, replies) as (
        model,
        requests,
    ):
        envelope = Envelope()
        agent = make_agent(model)
        _ = [
            event
            async for event in AgentExecutor(agent, envelope).run([question()])
        ]
        final = [event async for event in envelope.finalize()][-1]
        assert len(requests) == 2
        assert final.metadata[f"qwenpaw_model_completion"] == {
            f"finish_reason": f"stop",
            f"truncated": False,
        }


@pytest.mark.parametrize(f"provider", [f"openai", f"dashscope"])
@pytest.mark.parametrize(f"stream", [False, True])
@pytest.mark.parametrize(
    f"headline",
    [f"⟦ Internal index title ⟧", f"<!-- ⟦ Internal index title ⟧ -->"],
)
async def test_visible_answer_keeps_original_headline_in_history(
    provider,
    stream,
    headline,
):
    """Validation must not mutate the text used by context and indexing."""
    content = f"42\n{headline}"
    async with model_response(
        provider,
        stream,
        [(content, None, f"stop")],
    ) as (model, _requests):
        agent = make_agent(model)
        events = [event async for event in agent._reply(inputs=question())]
        assert any(isinstance(event, ReplyEndEvent) for event in events)
        assert agent.state.context[-1].get_text_content() == content
        assert clean_display_text(content, f"assistant") == f"42"


def _reloaded_history_completion(agent):
    """Inspect metadata after a state reload and history conversion."""
    restored = make_agent(_BlockModel([]))
    restored.load_state_dict(agent.state_dict())
    messages = agentscope_msg_to_message(restored.state.context[-1])
    metadata = messages[-1].metadata[f"metadata"]
    return metadata.get(f"qwenpaw_model_completion")


@pytest.mark.parametrize(f"provider", [f"openai", f"dashscope"])
@pytest.mark.parametrize(f"stream", [False, True])
@pytest.mark.parametrize(
    (f"candidate_reason", f"evaluation_reason"),
    [
        (f"length", f"stop"),
        (f"stop", f"length"),
        (None, f"length"),
        (f"length", None),
    ],
)
async def test_rubric_preserves_selected_candidate_completion(
    provider,
    stream,
    candidate_reason,
    evaluation_reason,
):
    """Use the selected answer's reason for SSE and restored history."""
    replies = [
        (f"Candidate answer", None, candidate_reason),
        (f"COMPLETED", None, evaluation_reason),
    ]
    async with model_response(provider, stream, replies) as (model, requests):
        agent = make_agent(model)
        gate = CompletionRubricGate(prompt=f"Check the answer.")
        candidates = []
        candidate_metadata = []

        async def stop_handler(message):
            candidates.append(message)
            candidate_metadata.append(dict(message.metadata))
            return await gate.check(
                {f"final_msg": message, f"has_tool_calls": message is None},
            )

        agent._run_stop_handlers = stop_handler
        envelope = Envelope()
        _ = [
            event
            async for event in AgentExecutor(agent, envelope).run([question()])
        ]
        final = [event async for event in envelope.finalize()][-1]
        completion = (
            {
                f"finish_reason": candidate_reason,
                f"truncated": candidate_reason == f"length",
            }
            if candidate_reason is not None
            else None
        )
        assert len(requests) == 2
        assert candidates[0].get_text_content() == f"Candidate answer"
        assert (
            candidate_metadata[0].get(f"qwenpaw_model_completion")
            == completion
        )
        assert (
            candidates[0].metadata.get(f"qwenpaw_model_completion")
            == completion
        )
        assert final.status.value == f"completed"
        assert (final.metadata or {}).get(
            f"qwenpaw_model_completion",
        ) == completion
        assert _reloaded_history_completion(agent) == completion


@pytest.mark.parametrize(f"provider", [f"openai", f"dashscope"])
@pytest.mark.parametrize(f"stream", [False, True])
async def test_unknown_final_reason_clears_old_history_warning(
    provider,
    stream,
):
    """A later answer without finish metadata must clear an old warning."""
    replies = [(None, f"Thinking", f"length"), (f"42", None, None)]
    async with model_response(provider, stream, replies) as (model, requests):
        agent = make_agent(model)
        envelope = Envelope()
        _ = [
            event
            async for event in AgentExecutor(agent, envelope).run([question()])
        ]
        final = [event async for event in envelope.finalize()][-1]
        assert len(requests) == 2
        assert final.status.value == f"completed"
        assert not (final.metadata or {}).get(f"qwenpaw_model_completion")
        assert agent.state.context[-1].get_text_content() == f"42"
        assert _reloaded_history_completion(agent) is None


class _RateLimitedPrimary(_BlockModel):
    """Think once, then trigger the configured cross-provider fallback."""

    def __init__(self):
        super().__init__([ThinkingBlock(thinking=f"Thinking")])
        self.calls = 0

    async def __call__(self, *args, **kwargs):
        self.calls += 1
        if self.calls > 1:
            raise httpx.HTTPStatusError(
                f"Rate limited",
                request=httpx.Request(f"POST", f"https://example.test/v1"),
                response=httpx.Response(429),
            )
        response = await super().__call__(*args, **kwargs)
        response.metadata[f"qwenpaw_model_completion"] = {
            f"finish_reason": f"length",
            f"truncated": True,
        }
        return response


async def test_successful_cross_provider_fallback_clears_history_warning():
    """A native fallback answer must not inherit the primary model limit."""
    native = _BlockModel([TextBlock(text=f"42")])
    native.model = f"native-fallback"
    agent = make_agent(FallbackChatModel([_RateLimitedPrimary(), native]))
    envelope = Envelope()
    _ = [
        event
        async for event in AgentExecutor(agent, envelope).run([question()])
    ]
    final = [event async for event in envelope.finalize()][-1]
    assert final.status.value == f"completed"
    assert not (final.metadata or {}).get(f"qwenpaw_model_completion")
    assert agent.state.context[-1].get_text_content() == f"42"
    assert _reloaded_history_completion(agent) is None


async def test_audio_only_reply_preserves_previous_reply_completion():
    """Audio omitted from context must not change a previous reply marker."""
    audio = DataBlock(
        source=Base64Source(media_type=f"audio/wav", data=f"YWJj"),
    )
    agent = make_agent(_BlockModel([audio]))
    metadata = {
        f"custom": f"keep",
        f"qwenpaw_model_completion": {
            f"finish_reason": f"length",
            f"truncated": True,
        },
    }
    previous = Msg(
        id=f"previous-reply",
        name=agent.name,
        role=f"assistant",
        content=[TextBlock(text=f"Previous answer")],
        metadata=metadata,
    )
    agent.state.context.append(previous)
    events = [event async for event in agent._reasoning()]
    assert any(isinstance(event, Msg) for event in events)
    assert agent.state.context == [previous]
    assert previous.metadata == metadata


def test_completion_metadata_clear_preserves_unrelated_metadata():
    """Removing a stale completion marker must preserve extension metadata."""
    agent = make_agent(_BlockModel([]))
    target = Msg(
        name=agent.name,
        role=f"assistant",
        content=[TextBlock(text=f"Answer")],
        metadata={
            f"custom": f"keep",
            f"qwenpaw_model_completion": {f"truncated": True},
        },
    )
    agent._attach_model_completion(target)
    assert target.metadata == {f"custom": f"keep"}


class _HangingBody(httpx.AsyncByteStream):
    """Keep a real HTTP response open after emitting partial text."""

    def __init__(self, error=None):
        self.closed = False
        self.waiting = asyncio.Event()
        self.error = error

    async def __aiter__(self):
        chunk = {
            f"id": f"partial",
            f"created": 1,
            f"model": f"test",
            f"object": f"chat.completion.chunk",
            f"choices": [
                {
                    f"index": 0,
                    f"finish_reason": None,
                    f"delta": {f"content": f"partial"},
                },
            ],
        }
        yield f"data: {json.dumps(chunk)}\n\n".encode()
        self.waiting.set()
        if self.error is not None:
            raise self.error
        await asyncio.Event().wait()

    async def aclose(self):
        # Real transports yield while releasing the connection. This lets
        # the abandoned iterator's finalizer race with explicit cancellation.
        await asyncio.sleep(0.01)
        self.closed = True


@pytest.mark.parametrize(f"provider", [f"openai", f"dashscope"])
async def test_abandoned_provider_stream_closes_http_response(
    provider,
    caplog,
):
    body = _HangingBody()
    async with model_response(
        provider,
        True,
        [(f"partial", None, f"stop")],
        body,
    ) as (model, _requests):
        stream = await model(messages=[question()])
        assert (await anext(stream)).content[0].text == f"partial"
        await asyncio.create_task(stream.aclose())
        assert body.closed
        assert "asynchronous generator is already running" not in caplog.text


@pytest.mark.parametrize(f"provider", [f"openai", f"dashscope"])
async def test_cancelled_provider_stream_is_not_completed(provider):
    body = _HangingBody()
    async with model_response(
        provider,
        True,
        [(f"partial", None, f"stop")],
        body,
    ) as (model, _requests):
        stream = await model(messages=[question()])
        await anext(stream)
        pending = asyncio.create_task(anext(stream))
        await body.waiting.wait()
        pending.cancel()
        final = await pending
        assert final.finished_reason == FinishedReason.INTERRUPTED
        assert f"qwenpaw_model_completion" not in final.metadata
        await stream.aclose()
        assert body.closed


@pytest.mark.parametrize(f"provider", [f"openai", f"dashscope"])
async def test_transport_failure_after_text_does_not_become_success(provider):
    failure = httpx.ReadError(f"Connection dropped after partial output")
    body = _HangingBody(failure)
    async with model_response(
        provider,
        True,
        [(f"partial", None, f"stop")],
        body,
    ) as (model, _requests):
        stream = await model(messages=[question()])
        await anext(stream)
        with pytest.raises(httpx.ReadError) as error:
            await anext(stream)
        assert error.value is failure
        assert body.closed
