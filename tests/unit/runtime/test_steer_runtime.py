# -*- coding: utf-8 -*-
"""Exercise steering through the real agent loop and transcript writer."""

import asyncio
import json
from contextlib import aclosing
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from agentscope.agent import Agent, ReActConfig
from agentscope.message import Msg, TextBlock, ThinkingBlock, ToolCallBlock
from agentscope.tool import FunctionTool, Toolkit, ToolResponse
from agentscope.permission import PermissionDecision, PermissionBehavior
from agentscope.model import ChatModelBase, ChatResponse

from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.replay_message_state import ReplayMessageState
from qwenpaw.app.workspace import workspace as workspace_module
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.app.chats.utils import is_synthetic_user
from qwenpaw.runtime.envelope import Envelope
from qwenpaw.runtime.executor import AgentExecutor
from qwenpaw.runtime.steer import (
    SteerControl,
    SteerMiddleware,
    current_steer,
)
from qwenpaw._session_signals import RECORDED_INPUT_KEY
from qwenpaw.schemas import (
    AgentRequest,
    AgentResponse,
    Message,
    RunStatus,
    TextContent,
)


class ControlledModel(ChatModelBase):
    """Replace only the remote provider, retaining the real agent loop."""

    def __init__(self, control, content=None):
        super().__init__(None, "test", self.Parameters(), stream=False)
        self.formatter = SimpleNamespace(supported_input_media_types=set())
        self.control = control
        self.content = content or [{"type": "text", "text": "use green"}]
        self.inputs = []

    async def count_tokens(self, *args, **kwargs):
        return 1

    async def __call__(self, messages, **kwargs):
        self.inputs.append([m.model_dump() for m in messages])
        if len(self.inputs) == 1:
            await self.control.accept("correction", self.content)
        return ChatResponse(
            content=[TextBlock(text=f"answer {len(self.inputs)}")],
            is_last=True,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("max_iters", [1, 3])
@pytest.mark.parametrize("attachment", [False, True])
async def test_normal_exit_continues_same_run_with_steer_in_model_input(
    tmp_path,
    max_iters,
    attachment,
):
    store = TranscriptStore(tmp_path / "s.db")
    request = SimpleNamespace(
        session_id="s",
        user_id="u",
        channel="console",
        request_context={},
        input=[
            Message(id="u1", role="user", content=[TextContent(text="go")]),
        ],
    )
    recorder = TranscriptRecorder(store=store, request=request)
    await recorder.start()
    control = SteerControl(recorder)
    content = [{"type": "text", "text": "use green"}]
    if attachment:
        file = tmp_path / "steer.txt"
        file.write_text("ATTACHMENT_GREEN")
        content.append(
            {"type": "file", "file_url": str(file), "file_name": "steer.txt"},
        )
    model = ControlledModel(control, content)
    agent = Agent(
        "test",
        "help",
        model,
        middlewares=[SteerMiddleware(control)],
        react_config=ReActConfig(max_iters=max_iters),
    )
    envelope = Envelope("s")
    envelope.bind_turn(recorder.turn_id, "u1", "scope")
    control.envelope = envelope
    executor = AgentExecutor(agent, envelope)
    async for item in executor.run(
        [
            Msg(
                name="user",
                content=[TextBlock(text="go")],
                role="user",
                id="u1",
            ),
        ],
    ):
        # Console streaming dispatches every envelope by this discriminator.
        assert item.object in {"message", "content", "response"}
        await recorder.observe(item)
    result = [item async for item in envelope.finalize()][-1]
    if max_iters == 1:
        assert len(model.inputs) == 1
        assert all(message.role != "user" for message in result.output)
        receipt = store.list_steers(session_id="s")[0]
        assert receipt["status"] == "failed"
        assert receipt["reason"] == "iteration_limit"
        store.close()
        return
    assert len(model.inputs) == 2
    assert any(
        m["role"] == "user" and "use green" in str(m["content"])
        for m in model.inputs[1]
    )
    assert [m.role for m in result.output] == [
        "assistant",
        "user",
        "assistant",
    ]
    assert result.output[0].id != result.output[-1].id
    assert (
        result.output[-1].metadata["after_user_message_id"]
        == result.output[1].id
    )
    receipt = store.list_steers(session_id="s")[0]
    assert receipt["status"] == "applied"
    assert (
        datetime.fromisoformat(
            result.output[1].metadata["timestamp"],
        ).timestamp()
        == receipt["created_at"]
    )
    if attachment:
        assert result.output[1].content[1].file_url == str(file)
        assert "steer.txt" in str(model.inputs[1])
        user = next(
            m for m in agent.state.context if m.id == result.output[1].id
        )
        assert "steer.txt" in str(user.metadata)
    store.write_runtime_state(
        session_id="s",
        user_id="u",
        channel="console",
        turn_id=recorder.turn_id,
        state={"agent": {"state": agent.state.model_dump(mode="json")}},
    )
    store.finish_turn(
        session_id="s",
        turn_id=recorder.turn_id,
        status="completed",
    )
    assert store.can_fork_turn(session_id="s", turn_id=recorder.turn_id)
    store.close()


class StreamingModel(ChatModelBase):
    """A provider stream below AgentScope's own handling of cancellation."""

    def __init__(self, *first):
        super().__init__(None, "test", self.Parameters(), stream=True)
        self.formatter = SimpleNamespace(supported_input_media_types=set())
        self.first = first  # what the first request streams, then it hangs
        self.log, self.inputs = [], []
        self.waiting, self.go_on = asyncio.Event(), asyncio.Event()

    async def count_tokens(self, *args, **kwargs):
        return 1

    async def _call_api(self, model_name, messages, *args, **kwargs):
        self.inputs.append(str([m.model_dump() for m in messages]))
        number = len(self.inputs)
        self.log.append(f"request {number}")
        if number == 1 and not self.first:
            await self.hang()
        return self.chunks(number)

    async def hang(self):
        self.waiting.set()
        try:
            await self.go_on.wait()
        except asyncio.CancelledError:
            self.log.append("cancelled")
            raise

    async def chunks(self, number):
        try:
            if number == 1:
                for block in self.first:
                    yield ChatResponse(content=[block], is_last=False)
                await self.hang()
            yield ChatResponse(
                content=[TextBlock(text=f"answer {number}")],
                is_last=False,
            )
        finally:
            self.log.append(f"closed {number}")


class SteeredRun:
    """One console run, driven the way the runtime drives it."""

    def __init__(
        self,
        tmp_path,
        model,
        *tools,
        max_iters=1,
        interruptible=True,
    ):
        self.store = TranscriptStore(tmp_path / "s.db")
        self.model, self.on_item = model, None
        # It reduces the stream by the rules of the Console client.
        self.client = ReplayMessageState()
        message = Message(
            id="u1",
            role="user",
            content=[TextContent(text="go")],
        )
        self.recorder = TranscriptRecorder(
            store=self.store,
            request=SimpleNamespace(
                session_id="s",
                user_id="u",
                channel="console",
                request_context={},
                input=[message],
            ),
        )
        self.control = control = SteerControl(self.recorder)
        allow = PermissionDecision(PermissionBehavior.ALLOW, "test")
        self.agent = Agent(
            "test",
            "help",
            model,
            toolkit=Toolkit(
                tools=[FunctionTool(tool, permission=allow) for tool in tools],
            ),
            middlewares=[SteerMiddleware(control)],
            react_config=ReActConfig(max_iters=max_iters),
        )
        self.envelope = control.envelope = Envelope("s")
        if interruptible:  # as during a voice call
            control.allow_interrupts()

    def stored(self, kind):
        """How many messages of a kind the database has, also mid-turn."""
        rows = self.store.read_replay_page(
            session_id="s",
            turn_id=self.recorder.turn_id,
            through=9999,
            after=-1,
        )
        return [json.loads(row)["type"] for _, row in rows].count(kind)

    async def run(self):
        await self.recorder.start()
        self.envelope.bind_turn(self.recorder.turn_id, "u1", "scope")
        user = Msg(
            id="u1",
            name="user",
            role="user",
            content=[TextBlock(text="go")],
        )
        events = AgentExecutor(self.agent, self.envelope).run([user])
        try:
            async with aclosing(events):
                async for item in events:
                    await self.observe(item)
                    if self.on_item:
                        await self.on_item(item)
            async for item in self.envelope.finalize():
                await self.observe(item)
        finally:
            await self.control.close()

    async def observe(self, item):
        await self.recorder.observe(item)
        self.client.apply(item.model_dump(mode="json"))

    async def steer(self, text="use green", interrupt=True, **fields):
        content = [{"type": "text", "text": text}]
        await self.control.accept(text, content, interrupt=interrupt, **fields)

    def receipts(self):
        return [r["status"] for r in self.store.list_steers(session_id="s")]

    def history(self):
        """What a reader gets back from the database."""
        page = self.store.get_page(
            session_id="s",
            user_id="u",
            channel="console",
        )
        return page.messages

    def texts(self):
        messages = [m for m in self.history() if m.type == "message"]
        return [m.content[0].text for m in messages]


HALF = TextBlock(text="half of it")
CALL = ToolCallBlock(id="call", name="work", input='{"a": ')
PARTIAL = {
    "before the first token": [],
    "text": [HALF],
    "thinking": [ThinkingBlock(thinking="half a thought")],
    "tool call": [HALF, CALL],
    "whole tool call": [CALL, HALF],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", PARTIAL.values(), ids=PARTIAL.keys())
@pytest.mark.parametrize("while_waiting", [True, False])
async def test_a_queued_input_ends_the_generation_but_not_the_turn(
    tmp_path,
    partial,
    while_waiting,
):
    """As with instant_interrupt in Codex 0.179."""
    ran = []

    async def work(a: str = ""):
        """Work."""
        ran.append(a)
        return ToolResponse(content=[TextBlock(text="done")])

    model = StreamingModel(*partial)
    run = SteeredRun(tmp_path, model, work)

    async def on_item(_item):
        """Queue it while the run hands an event on, not in the model."""
        run.on_item = None
        await run.steer()

    if partial and not while_waiting:
        run.on_item = on_item
    task = asyncio.create_task(run.run())
    if not run.on_item:
        await asyncio.wait_for(model.waiting.wait(), 2)
        await run.steer()
    await asyncio.wait_for(task, 2)

    # The old stream is closed before the next request, not just ignored.
    requests = [entry for entry in model.log if entry != "cancelled"]
    if partial:
        assert requests == ["request 1", "closed 1", "request 2", "closed 2"]
    else:
        assert model.log[:3] == ["request 1", "cancelled", "request 2"]
    assert not ran
    assert "go" in model.inputs[1] and "use green" in model.inputs[1]
    # A text is finished once a call begins. The model and the history keep
    # it, but nothing else of the response.
    kept = while_waiting and partial == [HALF, CALL]
    for context in (model.inputs[1], str(run.agent.state.context)):
        assert context.count("half") == kept
        assert "'id': 'call'" not in context and "id='call'" not in context
    assert run.receipts() == ["applied"]
    texts = ["half of it"] * kept + ["use green", "answer 2"]
    assert run.texts() == ["go", *texts]
    output = run.envelope.response.output
    assert [m.id for m in run.history()[1:]] == [m.id for m in output]
    assert [m.content[0].text for m in output] == texts
    # The client is told how each of the others ended.
    live = {m["id"]: m["status"] for m in run.client.messages.values()}
    for message in output:
        assert live.pop(message.id) == "completed"
    assert set(live.values()) <= {"cancelled"}
    assert run.envelope.response.status == RunStatus.Completed
    run.store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["finished", "stopped"])
async def test_calls_are_stored_once_their_response_is_over(tmp_path, ending):
    ran = []

    async def work(a: int = 0):
        """Work."""
        ran.append(a)
        return ToolResponse(content=[TextBlock(text="done")])

    class TwoCalls(StreamingModel):
        async def chunks(self, number):
            for i in range(2 if number == 1 else 0):
                call = ToolCallBlock(id=f"c{i}", name="work", input="{}")
                yield ChatResponse(content=[call], is_last=False)
            if number == 1:
                await self.hang()
            else:
                yield ChatResponse(content=[HALF], is_last=False)

    model = TwoCalls(HALF)
    run = SteeredRun(tmp_path, model, work, max_iters=3)
    task = asyncio.create_task(run.run())
    await asyncio.wait_for(model.waiting.wait(), 2)
    # AgentScope has ended the first call, but the response goes on.
    live = [m["status"] for m in run.client.messages.values()]
    assert live == ["completed", "in_progress"] and not ran
    if ending == "finished":
        model.go_on.set()
        await asyncio.wait_for(task, 2)
        assert len(ran) == 2
    else:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
        async for item in run.envelope.cancel_envelope():
            await run.observe(item)
    stored = [m.type for m in run.history()].count("plugin_call")
    assert stored == 2
    run.store.close()


WHOLE = ToolCallBlock(id="whole", name="work", input="{}")


@pytest.mark.asyncio
@pytest.mark.parametrize("interruptible", [False, True])
async def test_only_an_interruptible_run_stores_calls_late(
    tmp_path,
    interruptible,
):
    ran = []

    async def work():
        """Work."""
        ran.append(1)
        return ToolResponse(content=[TextBlock(text="done")])

    model = StreamingModel(WHOLE, HALF)
    run = SteeredRun(
        tmp_path,
        model,
        work,
        max_iters=3,
        interruptible=interruptible,
    )
    task = asyncio.create_task(run.run())
    await asyncio.wait_for(model.waiting.wait(), 2)
    # The call has ended, but the response goes on.
    assert run.stored("plugin_call") == (not interruptible) and not ran
    model.go_on.set()
    await asyncio.wait_for(task, 2)
    assert ran == [1] and len(model.inputs) == 2
    assert run.control.interruptible == interruptible
    assert run.stored("plugin_call") == 1
    assert run.stored("plugin_call_output") == 1
    run.store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "partial",
    [[], [HALF], [HALF, CALL]],
    ids=["request", "text", "open call"],
)
async def test_an_ordinary_run_can_be_interrupted_while_it_waits(
    tmp_path,
    partial,
):
    """Nothing announced it, and the model never sends another chunk."""
    ran = []

    async def work(a: str = ""):
        """Work."""
        ran.append(a)
        return ToolResponse(content=[TextBlock(text="done")])

    model = StreamingModel(*partial)
    run = SteeredRun(tmp_path, model, work, interruptible=False)
    task = asyncio.create_task(run.run())
    await asyncio.wait_for(model.waiting.wait(), 2)
    await run.steer()
    await asyncio.wait_for(task, 2)
    assert not model.go_on.is_set() and not ran
    assert len(model.inputs) == 2 and "use green" in model.inputs[1]
    assert run.receipts() == ["applied"]
    assert run.stored("plugin_call") == 0
    run.store.close()


@pytest.mark.asyncio
async def test_a_response_with_a_stored_call_is_not_cut_off(tmp_path):
    """The call is in the history already, so it has to get its result."""
    ran = []

    async def work():
        """Work."""
        ran.append(1)
        return ToolResponse(content=[TextBlock(text="tool result")])

    model = StreamingModel(WHOLE, HALF)
    run = SteeredRun(
        tmp_path,
        model,
        work,
        max_iters=3,
        interruptible=False,
    )
    task = asyncio.create_task(run.run())
    await asyncio.wait_for(model.waiting.wait(), 2)
    assert run.stored("plugin_call") == 1
    await run.steer()
    await asyncio.sleep(0.02)
    assert model.log == ["request 1"] and run.receipts() == ["accepted"]
    model.go_on.set()
    await asyncio.wait_for(task, 2)
    assert ran == [1] and len(model.inputs) == 2
    assert "tool result" in model.inputs[1] and "use green" in model.inputs[1]
    assert run.receipts() == ["applied"]
    assert run.stored("plugin_call") == run.stored("plugin_call_output") == 1
    run.store.close()


@pytest.mark.asyncio
async def test_a_call_after_the_announcement_can_be_taken_back(tmp_path):
    """The run becomes interruptible in the middle of a response."""
    ran = []

    async def work():
        """Work."""
        ran.append(1)
        return ToolResponse(content=[TextBlock(text="done")])

    class LateCall(StreamingModel):
        async def chunks(self, number):
            yield ChatResponse(content=[HALF], is_last=False)
            if number == 1:
                await self.hang()
                self.go_on.clear()
                for block in (WHOLE, HALF):
                    yield ChatResponse(content=[block], is_last=False)
                await self.hang()

    model = LateCall(HALF)
    run = SteeredRun(tmp_path, model, work, interruptible=False)
    task = asyncio.create_task(run.run())
    await asyncio.wait_for(model.waiting.wait(), 2)
    model.waiting.clear()
    run.control.allow_interrupts()
    model.go_on.set()
    await asyncio.wait_for(model.waiting.wait(), 2)
    assert run.stored("plugin_call") == 0
    await run.steer()
    await asyncio.wait_for(task, 2)
    assert not ran and len(model.inputs) == 2
    assert run.receipts() == ["applied"]
    assert run.stored("plugin_call") == 0
    output = run.envelope.response.output
    assert [m.type for m in output] == ["message"] * 3
    run.store.close()


@pytest.mark.asyncio
async def test_tools_that_ran_before_the_draft_are_kept(tmp_path):
    runs = []

    async def work():
        """Work."""
        runs.append(1)
        return ToolResponse(content=[TextBlock(text="tool result")])

    class ToolThenDraft(StreamingModel):
        async def chunks(self, number):
            blocks = {
                1: ToolCallBlock(id="call", name="work", input="{}"),
                2: HALF,
            }
            block = blocks.get(number, TextBlock(text="done"))
            yield ChatResponse(content=[block], is_last=False)
            if number == 2:
                await self.hang()

    model = ToolThenDraft(HALF)
    run = SteeredRun(tmp_path, model, work, max_iters=3)
    task = asyncio.create_task(run.run())
    await asyncio.wait_for(model.waiting.wait(), 2)
    await run.steer()
    await asyncio.wait_for(task, 2)
    assert runs == [1] and len(model.inputs) == 3
    assert "tool result" in model.inputs[2] and "half" not in model.inputs[2]
    output = run.envelope.response.output
    types = ["plugin_call", "plugin_call_output", "message", "message"]
    assert [m.type for m in output] == types
    assert all(m.status == RunStatus.Completed for m in output)
    assert [m.id for m in run.history()[1:]] == [m.id for m in output]
    assert run.texts() == ["go", "use green", "done"]
    run.store.close()


@pytest.mark.asyncio
async def test_a_later_stop_keeps_only_its_own_partial_answer(tmp_path):
    class TwiceModel(StreamingModel):
        async def chunks(self, number):
            yield ChatResponse(
                content=[TextBlock(text=f"half {number}")],
                is_last=False,
            )
            await self.hang()

    model = TwiceModel(HALF)
    run = SteeredRun(tmp_path, model)
    task = asyncio.create_task(run.run())
    await asyncio.wait_for(model.waiting.wait(), 2)
    model.waiting.clear()
    await run.steer()
    await asyncio.wait_for(model.waiting.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    # What the runtime saves and sends after a stop.
    assert run.envelope.collect_partial_blocks() == [("text", "half 2")]
    async for item in run.envelope.cancel_envelope():
        await run.observe(item)
    assert run.texts() == ["go", "use green", "half 2"]
    run.store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["ordinary", "invalid", "not stored"])
async def test_only_a_queued_voice_input_ends_a_generation(
    tmp_path,
    monkeypatch,
    why,
):
    model = StreamingModel(HALF)
    run = SteeredRun(tmp_path, model, max_iters=3)
    task = asyncio.create_task(run.run())
    await asyncio.wait_for(model.waiting.wait(), 2)
    if why == "ordinary":
        await run.steer(interrupt=False)
    elif why == "invalid":
        with pytest.raises(ValueError):
            await run.steer(" ")
    else:
        with monkeypatch.context() as broken:
            broken.setattr(
                run.store,
                "accept_steer",
                Mock(side_effect=OSError("disk")),
            )
            with pytest.raises(OSError):
                await run.steer()
    await asyncio.sleep(0.02)
    assert model.log == ["request 1"]
    model.go_on.set()
    await asyncio.wait_for(task, 2)
    expected = ["go", "half of itanswer 1"]
    if why == "ordinary":
        expected += ["use green", "answer 2"]
    assert run.texts() == expected
    assert "cancelled" not in model.log
    run.store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [[], [HALF]], ids=["request", "stream"])
async def test_a_stop_wins_over_an_interruption(tmp_path, partial):
    """The stop comes while the interrupted generation is still closing."""

    class StoppedModel(StreamingModel):
        async def hang(self):
            try:
                await super().hang()
            except asyncio.CancelledError:
                asyncio.current_task().cancel()
                raise

    model = StoppedModel(*partial)
    run = SteeredRun(tmp_path, model)
    task = asyncio.create_task(run.run())
    await asyncio.wait_for(model.waiting.wait(), 2)
    await run.steer()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert len(model.inputs) == 1
    assert run.receipts() == ["failed"]
    run.store.close()


@pytest.mark.asyncio
async def test_a_stop_during_a_generation_still_ends_the_turn(tmp_path):
    model = StreamingModel(HALF)
    run = SteeredRun(tmp_path, model)
    task = asyncio.create_task(run.run())
    await asyncio.wait_for(model.waiting.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert model.log == ["request 1", "cancelled", "closed 1"]
    with pytest.raises(ValueError, match="no_active_turn"):
        await run.steer()
    run.store.close()


@pytest.mark.asyncio
async def test_an_error_of_the_model_is_still_an_error(tmp_path):
    class BrokenModel(StreamingModel):
        async def hang(self):
            await super().hang()
            raise RuntimeError("provider down")

    model = BrokenModel(HALF)
    model.go_on.set()
    run = SteeredRun(tmp_path, model)
    with pytest.raises(RuntimeError, match="provider down"):
        await asyncio.wait_for(run.run(), 2)
    run.store.close()


@pytest.mark.asyncio
async def test_each_new_input_ends_the_generation_before_it(tmp_path):
    class SlowModel(StreamingModel):
        async def chunks(self, number):
            if number < 3:
                self.waiting.set()
                await self.go_on.wait()
            yield ChatResponse(
                content=[TextBlock(text=f"answer {number}")],
                is_last=False,
            )

    model = SlowModel(HALF)
    run = SteeredRun(tmp_path, model)
    task = asyncio.create_task(run.run())
    for text in ("use green", "no, use blue"):
        await asyncio.wait_for(model.waiting.wait(), 2)
        model.waiting.clear()
        await run.steer(text)
    await asyncio.wait_for(task, 2)
    assert run.texts() == ["go", "use green", "no, use blue", "answer 3"]
    assert len(model.inputs) == 3 and "use green" in model.inputs[2]
    assert run.receipts() == ["applied", "applied"]
    run.store.close()


@pytest.mark.asyncio
async def test_a_finished_answer_is_kept_and_not_asked_for_again(tmp_path):
    model = StreamingModel()
    model.go_on.set()
    run = SteeredRun(tmp_path, model, max_iters=3)

    async def on_item(item):
        if getattr(item, "text", "") == "answer 1" and not item.delta:
            run.on_item = None
            await run.steer()

    run.on_item = on_item
    await asyncio.wait_for(run.run(), 2)
    assert run.texts() == ["go", "answer 1", "use green", "answer 2"]
    output = run.envelope.response.output
    assert all(m.status == RunStatus.Completed for m in output)
    assert "answer 1" in model.inputs[1] and len(model.inputs) == 2
    run.store.close()


@pytest.mark.asyncio
async def test_a_queued_input_waits_for_the_tool(tmp_path):
    started, release, runs = asyncio.Event(), asyncio.Event(), []

    async def work():
        """Work."""
        runs.append(1)
        started.set()
        await release.wait()
        return ToolResponse(content=[TextBlock(text="tool result")])

    class ToolFirst(StreamingModel):
        async def chunks(self, number):
            block = TextBlock(text="done")
            if number == 1:
                block = ToolCallBlock(id="call", name="work", input="{}")
            yield ChatResponse(content=[block], is_last=False)

    model = ToolFirst(HALF)
    run = SteeredRun(tmp_path, model, work, max_iters=3)
    task = asyncio.create_task(run.run())
    await asyncio.wait_for(started.wait(), 2)
    await run.steer()
    await asyncio.sleep(0.02)
    assert len(model.inputs) == 1 and run.receipts() == ["accepted"]
    release.set()
    await asyncio.wait_for(task, 2)
    assert runs == [1] and len(model.inputs) == 2
    assert "tool result" in model.inputs[1] and "use green" in model.inputs[1]
    assert run.receipts() == ["applied"]
    run.store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("applied", [True, False])
async def test_display_rows_around_a_steer(tmp_path, applied):
    """They keep their place, and only an applied one enters the context."""
    store = TranscriptStore(tmp_path / "s.db")
    identity = {"session_id": "s", "user_id": "u", "channel": "console"}
    request = SimpleNamespace(
        **identity,
        request_context={},
        input=[
            Message(id="u1", role="user", content=[TextContent(text="go")]),
        ],
    )
    recorder = TranscriptRecorder(store=store, request=request)
    await recorder.start()
    control = SteerControl(recorder)
    agent = Agent("test", "help", ControlledModel(control))
    control.agent = agent
    control.envelope = envelope = Envelope("s")
    envelope.bind_turn(recorder.turn_id, "u1", "scope")

    def row(ident, role, **metadata):
        content = [TextContent(text=ident)]
        return Message(
            id=ident,
            role=role,
            content=content,
            metadata=metadata,
        ).completed()

    shown = {"input_kind": "steer", "display_only": True}
    reply = row("reply", "assistant", qwenpaw_voice={"interrupted": False})
    reply.content = []  # it still plays, and only takes its place
    assert await control.show(row("first", "user", **shown))
    assert await control.show(row("said", "user", **shown))
    assert await control.show(reply)
    assert await control.show(row("second", "user", **shown))
    live = envelope.take_shown()
    assert [m.id for m in live] == ["first", "said", "second"]
    for message in live:
        await recorder.observe(message)
    reply = reply.model_copy(update={"content": [TextContent(text="reply")]})
    assert await control.show(reply)
    for name in ("first", "second"):
        await control.accept(
            "c-" + name,
            [{"type": "text", "text": name}],
            user_message_id=name,
        )
    if applied:
        output = [event.output async for event in control.apply(agent)]
        assert [m.id for m in output] == ["first", "second"]
        assert all("display_only" not in m.metadata for m in output)
        for message in output:
            await recorder.observe(message)
    else:
        await control.close("cancelled")
    (live,) = envelope.take_shown()
    assert live.id == "reply" and "after_user_message_id" not in live.metadata
    await recorder.observe(live)
    answer = row("answer", "assistant")
    await recorder.observe(answer)
    context = str(agent.state.context)
    assert "said" not in context and "reply" not in context
    assert ("second" in context) == applied
    ids = [m.id for m in envelope.response.output]
    assert sorted(ids) == ["first", "reply", "said", "second"]
    store.write_runtime_state(
        **identity,
        turn_id=recorder.turn_id,
        state={"agent": {"state": agent.state.model_dump(mode="json")}},
    )
    usage = {"usage": {"prompt_tokens": 1}, "context_usage": None}
    store.attach_turn_usage(
        session_id="s",
        turn_id=recorder.turn_id,
        **usage,
    )
    await recorder.finish("completed")

    def texts(source, session="s"):
        page = source.get_page(**{**identity, "session_id": session})
        return [m.content[0].text for m in page.messages]

    expected = ["go", "first", "said", "reply", "second", "answer"]
    assert texts(store) == expected
    page = store.get_page(**identity)
    assert "qwenpaw_turn_usage" in page.messages[-1].metadata
    index = store.get_user_message_page(**identity).items
    assert [item.preview for item in index] == [
        text for text in expected if text not in ("reply", "answer")
    ]
    replay = store.read_replay_page(
        session_id="s",
        turn_id=recorder.turn_id,
        through=99,
        after=-1,
    )
    # The live stream carried them, so a client that reconnects gets them.
    assert [json.loads(payload)["id"] for _, payload in replay] == [
        *("first", "said", "reply", "second"),
    ]
    store.rebuild_projections()
    assert texts(store) == expected
    assert store.can_fork_turn(session_id="s", turn_id=recorder.turn_id)
    child = TranscriptStore(tmp_path / "child.db")
    child.fork_completed_turn_from(
        source_path=store.path,
        source_session_id="s",
        source_chat_id="chat",
        turn_id=recorder.turn_id,
        target_session_id="child",
        target_user_id="u",
        target_channel="console",
    )
    assert texts(child, "child") == expected
    child.close()
    # A turn that is over takes no new rows, but finishes those it has.
    async for _ in envelope.finalize():
        pass
    assert not await control.show(row("late", "user", **shown))
    reply = reply.model_copy(update={"content": [TextContent(text="more")]})
    assert await control.show(reply)
    assert texts(store) == [t.replace("reply", "more") for t in expected]
    store.close()


@pytest.mark.asyncio
async def test_a_row_changed_while_the_turn_ends_keeps_its_last_version(
    tmp_path,
):
    """The final response still holds the version from before the change."""
    store = TranscriptStore(tmp_path / "s.db")
    identity = {"session_id": "s", "user_id": "u", "channel": "console"}
    request = SimpleNamespace(
        **identity,
        request_context={},
        input=[
            Message(id="u1", role="user", content=[TextContent(text="go")]),
        ],
    )
    recorder = TranscriptRecorder(store=store, request=request)
    await recorder.start()
    control = SteerControl(recorder)
    control.envelope = envelope = Envelope("s")
    envelope.bind_turn(recorder.turn_id, "u1", "scope")

    def said(text):
        return Message(
            id="said",
            role="assistant",
            content=[TextContent(text=text)],
            metadata={"display_only": True},
        ).completed()

    assert await control.show(said("first words"))
    async for event in envelope.finalize():
        if not isinstance(event, Message):
            # The output is taken, and the turn is not committed yet.
            assert await control.show(said("all words"))
        await recorder.observe(event)
    page = store.get_page(**identity)
    assert [m.content[0].text for m in page.messages] == ["go", "all words"]
    store.close()


@pytest.mark.asyncio
async def test_stop_during_commit_drains_context_before_snapshot(tmp_path):
    store = TranscriptStore(tmp_path / "s.db")
    request = SimpleNamespace(
        session_id="s",
        user_id="u",
        channel="console",
        request_context={},
        input=[
            Message(id="u1", role="user", content=[TextContent(text="go")]),
        ],
    )
    recorder = TranscriptRecorder(store=store, request=request)
    await recorder.start()
    control = SteerControl(recorder)
    agent = Agent("test", "help", ControlledModel(control))
    control.agent = agent
    control.envelope = Envelope("s")
    control.envelope.bind_turn(recorder.turn_id, "u1", "scope")
    await control.accept("c", [{"type": "text", "text": "fix"}])
    entered, release = asyncio.Event(), asyncio.Event()
    original = recorder.apply_steers

    async def delayed(messages, step, **fields):
        await original(messages, step, **fields)
        entered.set()
        await release.wait()

    recorder.apply_steers = delayed

    async def apply():
        return [event async for event in control.apply(agent)]

    task = asyncio.create_task(apply())
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert store.list_steers(session_id="s")[0]["status"] == "applied"
    assert agent.state.context[-1].role == "user"
    assert agent.state.context[-1].content[0].text == "fix"
    assert control.envelope.response.output[-1].role == "user"
    await control.close("cancelled")
    assert store.list_steers(session_id="s")[0]["status"] == "applied"
    store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [True, False])
async def test_context_for_a_typed_input_reaches_the_model_only(
    tmp_path,
    stored,
):
    run = SteeredRun(tmp_path, StreamingModel())
    control, agent = run.control, run.agent
    await run.recorder.start()
    run.envelope.bind_turn(run.recorder.turn_id, "u1", "scope")
    control.agent, taken = agent, Mock()

    async def hints(frozen):
        return {i: f"about {what}" for i, what in frozen.items()}, taken

    control.background = SimpleNamespace(freeze=lambda: "speech", hints=hints)
    image = {"type": "image", "image_url": "https://example.com/a.png"}
    await control.accept("typed", [{"type": "text", "text": "typed"}, image])
    await run.steer("spoken", model_text="what was said")
    if not stored:
        run.recorder.apply_steers = AsyncMock(side_effect=OSError("disk"))
        with pytest.raises(OSError):
            _ = [event async for event in control.apply(agent)]
        taken.assert_not_called()  # so nothing counts as told
        assert not agent.state.context
    else:
        events = [event.output async for event in control.apply(agent)]
        taken.assert_called_once_with()
        # Just before its input, which keeps every block.
        hint, typed, spoken = agent.state.context
        assert hint.get_text_content() == "about speech"
        assert is_synthetic_user(hint.role, hint.name, hint.metadata)
        assert typed.get_text_content() == "typed" and len(typed.content) == 2
        assert spoken.get_text_content() == "what was said"
        # No event, row, receipt or boundary has it.
        marker = agent.state.middle_context["qwenpaw_steer_boundary"]
        assert marker["message_ids"] == [typed.id, spoken.id]
        kept = run.history(), run.store.list_steers(session_id="s")
        assert "about" not in str((events, kept))
        assert run.texts() == ["go", "typed", "spoken"]
    await control.close()
    run.store.close()


@pytest.mark.asyncio
async def test_tool_round_finishes_before_steer_enters_context(tmp_path):
    store = TranscriptStore(tmp_path / "s.db")
    request = SimpleNamespace(
        session_id="s",
        user_id="u",
        channel="console",
        request_context={},
        input=[
            Message(id="u1", role="user", content=[TextContent(text="go")]),
        ],
    )
    recorder = TranscriptRecorder(store=store, request=request)
    await recorder.start()
    control = SteerControl(recorder)
    completed = []

    async def tool_one():
        """Finish the first tool and submit a correction."""
        await control.accept(
            "c",
            [{"type": "text", "text": "after both tools"}],
        )
        completed.append("one")
        return ToolResponse(content=[TextBlock(text="one done")])

    async def tool_two():
        """Ensure steering has not split the current tool round."""
        await asyncio.sleep(0)
        assert not any(
            m.role == "user" and m.id != "u1"
            for m in control.agent.state.context
        )
        completed.append("two")
        return ToolResponse(content=[TextBlock(text="two done")])

    class ToolModel(ControlledModel):
        async def __call__(self, messages, **kwargs):
            self.inputs.append([m.model_dump() for m in messages])
            if len(self.inputs) == 1:
                return ChatResponse(
                    content=[
                        ToolCallBlock(id="one", name="tool_one", input="{}"),
                        ToolCallBlock(id="two", name="tool_two", input="{}"),
                    ],
                    is_last=True,
                )
            assert sorted(completed) == ["one", "two"]
            assert messages[-1].role == "user"
            return ChatResponse(content=[TextBlock(text="done")], is_last=True)

    model = ToolModel(control)
    agent = Agent(
        "test",
        "help",
        model,
        toolkit=Toolkit(
            tools=[
                FunctionTool(
                    fn,
                    permission=PermissionDecision(
                        PermissionBehavior.ALLOW,
                        "test",
                    ),
                )
                for fn in (tool_one, tool_two)
            ],
        ),
        middlewares=[SteerMiddleware(control)],
    )
    control.envelope = envelope = Envelope("s")
    envelope.bind_turn(recorder.turn_id, "u1", "scope")
    async for item in AgentExecutor(agent, envelope).run(
        [
            Msg(
                id="u1",
                name="user",
                role="user",
                content=[TextBlock(text="go")],
            ),
        ],
    ):
        await recorder.observe(item)
    output = [item async for item in envelope.finalize()][-1].output
    steer_index = next(i for i, m in enumerate(output) if m.role == "user")
    results = [
        i for i, m in enumerate(output) if m.type == "plugin_call_output"
    ]
    assert len(results) == 2
    assert max(results) < steer_index
    assert len(model.inputs) == 2
    store.close()


@pytest.mark.asyncio
async def test_workspace_stop_at_steer_output_settles_history(
    tmp_path,
    monkeypatch,
):
    catalog = TranscriptCatalog(tmp_path)
    controls = []
    streams = []

    class Runtime(workspace_module.Runtime):
        def __init__(self, **kwargs):
            pass

        async def run(self, request):
            control = current_steer.get()
            controls.append(control)
            model = ControlledModel(control)
            agent = Agent(
                "test",
                "help",
                model,
                middlewares=[SteerMiddleware(control)],
                react_config=ReActConfig(max_iters=3),
            )
            envelope = Envelope("s")
            envelope.bind_turn(control.turn_id, "u1", "scope")
            control.envelope = envelope
            reply_stream = agent.reply_stream

            def retain_source(**kwargs):
                source = reply_stream(**kwargs)
                streams.append(source)
                return source

            agent.reply_stream = retain_source
            events = AgentExecutor(agent, envelope).run(
                [
                    Msg(
                        name="user",
                        role="user",
                        id="u1",
                        content=[TextBlock(text="go")],
                    ),
                ],
            )
            streams.append(events)
            async with aclosing(events):
                async for obj in events:
                    yield obj

    monkeypatch.setattr(workspace_module, "Runtime", Runtime)
    monkeypatch.setattr(
        workspace_module,
        "load_agent_config_async",
        AsyncMock(return_value=SimpleNamespace(backend="qwenpaw")),
    )
    workspace = SimpleNamespace(
        agent_id="test",
        workspace_dir=tmp_path,
        transcript_store=catalog,
        session=None,
        _app_services=None,
        steer_runs={},
        finalize_turn_usage=AsyncMock(),
    )
    identity = dict(session_id="s", user_id="u", channel="console")
    stream = workspace_module.Workspace._stream_query(
        workspace,
        AgentRequest(
            **identity,
            input=[
                Message(
                    id="u1",
                    role="user",
                    content=[TextContent(text="go")],
                ),
            ],
        ),
    )
    try:
        async for obj in stream:
            if (
                isinstance(obj, Message)
                and obj.role == "assistant"
                and obj.status == RunStatus.Completed
            ):
                break
        else:
            pytest.fail("steer boundary not reached")
        control = controls[0]
        # Made in the task that runs the turn, which here is this one.
        assert control.run_task is asyncio.current_task()
        assert not control.lock.locked()
        await asyncio.wait_for(stream.aclose(), 2)
        assert all(source.ag_frame is None for source in streams)
        assert not workspace.steer_runs
        assert not catalog._handles
        receipt = catalog.list_steers(**identity)[0]
        assert receipt["status"] == "failed"
        page = catalog.get_page(**identity)
        assert page.messages[0].metadata["qwenpaw_turn_state"]["status"] == (
            "canceled"
        )
        assert [m.role for m in page.messages] == ["user", "assistant"]
        catalog.close()
        catalog = TranscriptCatalog(tmp_path)
        assert [m.id for m in catalog.get_page(**identity).messages] == [
            m.id for m in page.messages
        ]
    finally:
        await stream.aclose()
        catalog.close()


@pytest.mark.asyncio
async def test_new_attachment_during_boundary_stays_in_next_batch(tmp_path):
    store = TranscriptStore(tmp_path / "s.db")
    request = SimpleNamespace(
        session_id="s",
        user_id="u",
        channel="console",
        request_context={},
        input=[],
    )
    recorder = TranscriptRecorder(store=store, request=request)
    await recorder.start()
    control = SteerControl(recorder)
    agent = Agent("test", "help", ControlledModel(control))
    control.agent = agent
    envelope = Envelope("s")
    envelope.bind_turn(recorder.turn_id, "u1", "scope")
    control.envelope = envelope

    async def boundary():
        yield Message(
            id="a1",
            role="assistant",
            content=[TextContent(text="before")],
            status=RunStatus.Completed,
        )

    envelope.close_input_segment = boundary
    await control.accept("first", [{"type": "text", "text": "first"}])
    stream = control.apply(agent)
    try:
        item = await anext(stream)
        await recorder.observe(item.output)
        file = tmp_path / "next.txt"
        file.write_text("NEXT_ATTACHMENT", encoding="utf-8")
        await asyncio.wait_for(
            control.accept(
                "next",
                [
                    {"type": "text", "text": "next"},
                    {
                        "type": "file",
                        "file_url": str(file),
                        "file_name": "next.txt",
                    },
                ],
            ),
            2,
        )
        async for item in stream:
            await recorder.observe(item.output)
        receipts = store.list_steers(session_id="s")
        assert [r["status"] for r in receipts] == ["applied", "accepted"]
        assert [r["client_message_id"] for r in control.pending] == ["next"]
        async for item in control.apply(agent):
            await recorder.observe(item.output)
        await recorder.finish("completed")
        page = store.get_page(session_id="s", user_id="u", channel="console")
        assert [m.role for m in page.messages] == ["assistant", "user", "user"]
        assert page.messages[-1].content[-1].file_url == str(file)
        assert "next.txt" in str(agent.state.context[-1].metadata)
        assert not control.pending
    finally:
        await stream.aclose()
        store.close()


@pytest.mark.asyncio
async def test_stop_drains_accepted_attachment_before_settling(tmp_path):
    store = TranscriptStore(tmp_path / "s.db")
    recorder = TranscriptRecorder(
        store=store,
        request=SimpleNamespace(
            session_id="s",
            user_id="u",
            channel="console",
            request_context={},
            input=[],
        ),
    )
    await recorder.start()
    control = SteerControl(recorder)
    control.agent = Agent("test", "help", ControlledModel(control))
    control.envelope = Envelope("s")
    entered, release = asyncio.Event(), asyncio.Event()
    original = recorder.steer_io

    async def delayed(method, **kwargs):
        result = await original(method, **kwargs)
        if method == "accept_steer":
            entered.set()
            await release.wait()
        return result

    recorder.steer_io = delayed
    attachment = tmp_path / "pending.txt"
    attachment.write_text("PENDING", encoding="utf-8")
    submit = asyncio.create_task(
        control.accept(
            "pending",
            [
                {
                    "type": "file",
                    "file_url": str(attachment),
                    "file_name": "pending.txt",
                },
            ],
        ),
    )
    try:
        await asyncio.wait_for(entered.wait(), 2)
        control.closed = True
        closing = asyncio.create_task(control.close("cancelled"))
        submit.cancel()
        await asyncio.sleep(0)
        submit.cancel()
        await asyncio.sleep(0)
        assert not closing.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await submit
        await asyncio.wait_for(closing, 2)
        await recorder.finish("cancelled")
        with pytest.raises(ValueError, match="no_active_turn"):
            await control.accept("late", [{"type": "text", "text": "late"}])
        receipts = store.list_steers(session_id="s")
        assert len(receipts) == 1
        assert receipts[0]["status"] == "failed"
        assert receipts[0]["reason"] == "cancelled"
        assert not control.pending
        assert not control.agent.state.context
        store.rebuild_projections()
        assert store.list_steers(session_id="s")[0]["status"] == "failed"
    finally:
        release.set()
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "end",
    ["response", "exception", "completed", "cancelled", "output", "typed"],
)
async def test_a_turn_that_fails_after_speech_is_in_the_history(tmp_path, end):
    """Speech is a turn of its own, and a turn without a message is in no
    history. So one that fails before any output gets an empty message."""
    store = TranscriptStore(tmp_path / "s.db")
    identity = {"session_id": "s", "user_id": "u", "channel": "console"}

    def text(ident, role):
        content = [TextContent(text=ident)]
        return Message(id=ident, role=role, content=content).completed()

    store.start_turn(**identity, turn_id="voice:said")
    store.commit_turn(
        **identity,
        turn_id="voice:said",
        status="completed",
        messages=[(text("said", "user"), 0)],
    )
    typed = end == "typed"
    request = SimpleNamespace(
        **identity,
        request_context={} if typed else {RECORDED_INPUT_KEY: "said"},
        input=[text("typed" if typed else "said", "user")],
    )
    recorder = TranscriptRecorder(store=store, request=request)
    await recorder.start()
    error = {"code": "RuntimeError", "message": ""}
    if end == "output":
        await recorder.observe(text("so far", "assistant"))
    if end == "response":
        failed = AgentResponse(status=RunStatus.Failed, error=error)
        await recorder.observe(failed)
    elif end in ("completed", "cancelled"):
        await recorder.finish(end)
    await recorder.finish_failed(error)  # it only settles an open turn
    store.close()
    store = TranscriptStore(tmp_path / "s.db")
    store.rebuild_projections()
    said, *rest = store.get_page(**identity).messages
    assert said.metadata["qwenpaw_turn_state"] == {"status": "completed"}
    carrier = f"msg_{recorder.turn_id}_failed"
    assert [message.id for message in rest] == {
        "response": [carrier],
        "exception": [carrier],
        "output": ["so far"],
        "typed": ["typed"],
    }.get(end, [])
    for message in rest:
        state = message.metadata["qwenpaw_turn_state"]
        assert (state["status"], state["error"]) == ("failed", error)
        assert bool(message.content) == (message.id != carrier)
    store.close()
