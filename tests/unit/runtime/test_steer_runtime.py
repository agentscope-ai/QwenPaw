# -*- coding: utf-8 -*-
"""Exercise steering through the real agent loop and transcript writer."""

import asyncio
import json
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentscope.agent import Agent, ReActConfig
from agentscope.message import Msg, TextBlock, ToolCallBlock
from agentscope.tool import FunctionTool, Toolkit, ToolResponse
from agentscope.permission import PermissionDecision, PermissionBehavior
from agentscope.formatter import DashScopeChatFormatter
from agentscope.model import ChatModelBase, ChatResponse

from tests.unit.runtime.steering_support import consume_steer_events

from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.workspace import workspace as workspace_module
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.utils import agentscope_msg_to_message
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.app.voice_history import history_text
from qwenpaw.runtime.envelope import Envelope
from qwenpaw.agents.react_agent import QwenPawAgent
from qwenpaw.config.config import AgentProfileConfig
from qwenpaw.providers.retry_chat_model import RateLimitConfig, RetryChatModel
from qwenpaw.runtime.executor import AgentExecutor
from qwenpaw.runtime.runtime import Runtime
from qwenpaw.runtime.session_input import InputReceipt, SessionInput
from qwenpaw.runtime.steer import GenerationPreempted, RunInbox
from qwenpaw.runtime.steering_history import authored_corrections
from qwenpaw.schemas import AgentRequest, Message, RunStatus, TextContent

from ..plugins.voice_chat_support import load


async def submit_steer(control, client_id, content):
    """Offer an admitted user correction to the active run."""
    request = AgentRequest(
        session_id="s",
        user_id="u",
        channel="console",
        input=[Message(role="user", content=content)],
    )
    envelope = SessionInput.from_request("chat", request)
    envelope.input_id = client_id
    receipt = InputReceipt(
        session_id=envelope.session_id,
        input_id=client_id,
        disposition="steer_accepted",
        run_id="run",
        sequence=1 + len(control.pending),
    )
    control.offer(envelope, receipt, "run")
    return receipt


def steering_agent(model, control, toolkit=None, max_iters=3):
    return QwenPawAgent(
        name="test",
        system_prompt="help",
        model=model,
        toolkit=toolkit or Toolkit(),
        react_config=ReActConfig(max_iters=max_iters),
        middlewares=[],
        agent_config=AgentProfileConfig(id="test", name="test"),
        inbox=control,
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
        self.inputs.append(await DashScopeChatFormatter().format(messages))
        if len(self.inputs) == 1:
            self.receipt = await submit_steer(
                self.control,
                "correction",
                self.content,
            )
        return ChatResponse(
            content=[TextBlock(text=f"answer {len(self.inputs)}")],
            is_last=True,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("max_iters", "attachment"),
    [(1, None), (3, None), (3, "local"), (3, "remote")],
)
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
    control = RunInbox(recorder)
    content = [{"type": "text", "text": "use green"}]
    if attachment:
        file = tmp_path / "steer.txt"
        file.write_text("ATTACHMENT_GREEN")
        reference = (
            str(file)
            if attachment == "local"
            else "https://files.example.invalid/steer.txt"
        )
        content.append(
            {"type": "file", "file_url": reference, "filename": "steer.txt"},
        )
    model = ControlledModel(control, content)
    agent = steering_agent(model, control, max_iters=max_iters)
    envelope = Envelope("s")
    envelope.bind_turn(recorder.turn_id, "u1")
    control.envelope = envelope
    control.agent = agent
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
        assert not store.has_applied_input("correction")
        assert model.receipt.status == "pending"
        store.close()
        return
    assert len(model.inputs) == 2
    corrections = [
        m
        for m in model.inputs[1]
        if any(part.get("text") == "use green" for part in m["content"] or [])
    ]
    assert [m["role"] for m in corrections] == ["user"]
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
    assert model.receipt.status == "applied"
    metadata = result.output[1].metadata
    assert metadata["timestamp"] == metadata["received_at"]
    assert store.has_applied_input("correction")
    if attachment:
        assert result.output[1].content[1].file_url == reference
        assert reference in str(model.inputs[1])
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
    snapshot = store.read_runtime_state(
        session_id="s",
        user_id="u",
        channel="console",
    )
    context = snapshot.state["agent"]["state"]["context"]
    restored = agentscope_msg_to_message(
        [Msg.model_validate(m) for m in context],
    )
    [correction] = [m for m in restored if m.id == result.output[1].id]
    assert correction.role == "user"
    assert correction.content == result.output[1].content
    if not attachment:
        assert json.dumps(context).count("use green") == 1
    else:
        child = TranscriptStore(tmp_path / "fork.db")
        try:
            child.fork_completed_turn_from(
                source_path=store.path,
                source_session_id="s",
                source_chat_id="chat",
                turn_id=recorder.turn_id,
                target_session_id="fork",
                target_user_id="u",
                target_channel="console",
            )
            identity = dict(session_id="fork", user_id="u", channel="console")
            correction_id = result.output[1].id
            page = child.get_page(**identity)
            corrections = [
                message
                for message in page.messages
                if message.id == correction_id
            ]
            assert len(corrections) == 1
            assert corrections[0].content[1].file_url == reference
            snapshot = child.read_runtime_state(**identity)
            context = snapshot.state["agent"]["state"]["context"]
            wire = await DashScopeChatFormatter().format(
                [Msg.model_validate(m) for m in context],
            )
            corrections = [
                m
                for m in wire
                if m["role"] == "user" and "use green" in str(m["content"])
            ]
            assert len(corrections) == 1
            assert "steer.txt" in str(corrections[0])
        finally:
            child.close()
    store.close()


async def pending_model_read():
    """An inbox whose agent waits for a model, and that read."""
    inbox = RunInbox(SimpleNamespace(ready=True, apply_steers=AsyncMock()))
    inbox.envelope = Envelope("s")
    inbox.agent = steering_agent(ControlledModel(inbox), inbox)
    started, release = asyncio.Event(), asyncio.Event()
    closed = asyncio.Event()

    async def sample():
        try:
            started.set()
            await release.wait()
            return "original"
        finally:
            closed.set()

    read = asyncio.create_task(inbox.wait_for_model(sample()))
    await asyncio.wait_for(started.wait(), 2)
    return inbox, read, release, closed


@pytest.mark.parametrize("action", ["withdraw", "revoke", "stop"])
async def test_only_a_valid_steer_replaces_a_pending_model_read(action):
    inbox, read, release, closed = await pending_model_read()
    if action == "stop":
        read.cancel()
        with pytest.raises(asyncio.CancelledError):
            await read
        assert closed.is_set()
        return

    receipt = await submit_steer(
        inbox,
        "edit",
        [{"type": "text", "text": "change"}],
    )
    settled = asyncio.Event()
    entry = inbox.pending["edit"]
    entry.on_settled = settled.set
    entry.authorize = AsyncMock(return_value=False)
    inbox.request_preemption("edit")
    if action == "withdraw":
        inbox.withdraw_offer(receipt)
    else:
        await asyncio.wait_for(settled.wait(), 2)
        assert receipt.reason == "authorization_changed"
    assert not closed.is_set()
    release.set()
    assert await read == "original"


@pytest.mark.parametrize(
    "change",
    [None, "ordinary withdrawn", "follow-up withdrawn", "follow-up revoked"],
)
async def test_inputs_stay_withdrawable_until_a_follow_up_commits(change):
    inbox, read, release, closed = await pending_model_read()
    text = [{"type": "text", "text": "change"}]
    ordinary = await submit_steer(inbox, "ordinary", text)
    follow_up = await submit_steer(inbox, "follow-up", text)
    checking, checked = asyncio.Event(), asyncio.Event()

    async def authorize():
        checking.set()
        await checked.wait()
        return change != "follow-up revoked"

    inbox.pending["follow-up"].authorize = authorize
    inbox.request_preemption("follow-up")
    await asyncio.wait_for(checking.wait(), 2)
    # The session withdraws only an input that is still pending.
    assert ordinary.status == follow_up.status == "pending"
    if change == "ordinary withdrawn":
        inbox.withdraw_offer(ordinary)
    elif change == "follow-up withdrawn":
        inbox.withdraw_offer(follow_up)
    checked.set()

    if change in (None, "ordinary withdrawn"):
        with pytest.raises(GenerationPreempted) as replaced:
            await asyncio.wait_for(read, 2)
        assert closed.is_set() and follow_up.status == "applied"
        applied = [event.block_id for event in replaced.value.events]
        if change:
            assert applied == ["follow-up:0"]
        else:
            assert applied == ["ordinary:0", "follow-up:0"]
            assert ordinary.status == "applied"
        return
    # Nothing asks to interrupt any more, so the read goes on, and the
    # ordinary input waits for the next step.
    release.set()
    assert await asyncio.wait_for(read, 2) == "original"
    inbox.recorder.apply_steers.assert_not_awaited()
    assert ordinary.status == "pending"
    assert [event.block_id for event in await inbox.consume_steer()] == [
        "ordinary:0",
    ]
    assert follow_up.status == (
        "failed" if change == "follow-up revoked" else "pending"
    )


class StreamingModel(ChatModelBase):
    """Replace only the remote provider with one that streams these texts."""

    def __init__(self, name, *texts):
        super().__init__(None, name, self.Parameters(), stream=True)
        self.formatter = SimpleNamespace(supported_input_media_types=set())
        self.texts = texts
        self.requests = 0

    async def count_tokens(self, *args, **kwargs):
        return 1

    async def __call__(self, *args, **kwargs):
        self.requests += 1

        async def stream():
            for left, text in enumerate(self.texts, 1 - len(self.texts)):
                yield ChatResponse(
                    content=[TextBlock(text=text)],
                    is_last=not left,
                )

        return stream()

    @staticmethod
    async def read(agent):
        async with aclosing(await agent._call_model([], [])) as stream:
            return [chunk.content[0].text async for chunk in stream]


@pytest.mark.parametrize("texts", [(), ("one",), ("a", "ab", "abc")])
async def test_an_interruptible_read_keeps_every_chunk(texts):
    inbox = RunInbox(SimpleNamespace(ready=True, apply_steers=AsyncMock()))
    agent = steering_agent(StreamingModel("chunks", *texts), inbox)
    assert await StreamingModel.read(agent) == list(texts)


@pytest.mark.parametrize("slow_check", [False, True])
@pytest.mark.parametrize("reason", ["stop", "follow-up"])
async def test_a_stream_dropped_before_use_frees_its_slot(reason, slow_check):
    """The model has one slot, and the next run has to get it."""

    class Model(RetryChatModel):
        before_return = AsyncMock()

        async def __call__(self, *args, **kwargs):
            response = await super().__call__(*args, **kwargs)
            await self.before_return()
            return response

    provider = StreamingModel(f"slot {reason} {slow_check}", "a", "ab")
    limits = RateLimitConfig(max_concurrent=1, acquire_timeout=1)
    model = Model(provider, rate_limit_config=limits)
    inbox = RunInbox(SimpleNamespace(ready=True, apply_steers=AsyncMock()))
    inbox.envelope = Envelope("s")
    inbox.agent = steering_agent(model, inbox)
    receipt = await submit_steer(
        inbox,
        "edit",
        [{"type": "text", "text": "change"}],
    )
    checking, checked = asyncio.Event(), asyncio.Event()

    async def authorize():
        checking.set()
        await checked.wait()
        return True

    inbox.pending["edit"].authorize = authorize

    def drop():
        if reason == "stop":
            read.cancel()
        else:
            checked.set()
            inbox.request_preemption("edit")

    async def before_return():
        if slow_check:
            inbox.request_preemption("edit")
            await checking.wait()
        # This runs once the call has returned, before its caller goes on.
        asyncio.get_running_loop().call_soon(drop)

    model.before_return = before_return
    read = asyncio.create_task(StreamingModel.read(inbox.agent))
    stopped = reason == "stop"
    with pytest.raises(
        asyncio.CancelledError if stopped else GenerationPreempted,
    ):
        await asyncio.wait_for(read, 2)
    assert receipt.status == ("pending" if stopped else "applied")

    model.before_return = AsyncMock()
    following = steering_agent(model, None)
    assert await asyncio.wait_for(StreamingModel.read(following), 2) == [
        "a",
        "ab",
    ]
    assert provider.requests == 2


@pytest.mark.parametrize("stopped", [True, False])
async def test_only_a_finished_message_is_resumed_by_a_call(stopped):
    """A stop or an error cuts off the second message of a reply."""
    waiting = asyncio.Event()

    class Model(StreamingModel):
        async def __call__(self, *args, **kwargs):
            self.requests += 1
            first = self.requests == 1

            async def stream():
                text = TextBlock(text="Checking." if first else "Half an")
                yield ChatResponse(content=[text], is_last=False)
                if first:
                    call = ToolCallBlock(id="call", name="work", input="{}")
                    yield ChatResponse(content=[text, call], is_last=True)
                    return
                waiting.set()
                if stopped:
                    await asyncio.Event().wait()
                raise ValueError("connection lost")

            return stream()

    async def work():
        """Do the work."""
        return ToolResponse(content=[TextBlock(text="done")])

    allowed = PermissionDecision(PermissionBehavior.ALLOW, "test")
    toolkit = Toolkit(tools=[FunctionTool(work, permission=allowed)])
    agent = steering_agent(Model("draft"), None, toolkit)
    envelope = Envelope("s")
    text = [TextBlock(text="Check it.")]
    question = Msg(name="user", role="user", content=text)

    async def run():
        async for _ in AgentExecutor(agent, envelope).run([question]):
            pass

    task = asyncio.create_task(run())
    await asyncio.wait_for(waiting.wait(), 5)
    if stopped:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if stopped else ValueError):
        await task
    Runtime._inject_partial_response(agent, envelope)

    rows = history_text(
        {"agent": agent.state_dict()},
        startup=load("plugin").StartupContext(),
    )
    assert [row["content"] for row in rows if row["role"] != "developer"] == [
        "Check it.",
        "Checking.",
    ]
    # The next model call and the chat still have the draft.
    reply = agent.state.context[-1]
    assert reply.get_text_content().endswith("Half an")
    shown = agentscope_msg_to_message(reply)
    assert shown[-1].content[0].text == "Half an"


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["asking", "submitted"])
async def test_background_hints_wait_for_tool_interaction(state):
    inbox = RunInbox(SimpleNamespace(ready=True))
    inbox.envelope = Envelope("s")
    agent = inbox.agent = steering_agent(ControlledModel(inbox), inbox)
    coordinator = SimpleNamespace(pop_pending_hints=AsyncMock(return_value=[]))
    agent._request_context.update(
        session_id="s",
        tool_coordinator=coordinator,
    )
    agent.state.append_context(
        agent.name,
        [ToolCallBlock(id="t", name="tool", input="{}", state=state)],
    )
    await agent._inject_pending_hints()
    coordinator.pop_pending_hints.assert_not_awaited()
    receipt = await submit_steer(
        inbox,
        "edit",
        [{"type": "text", "text": "later"}],
    )
    assert not await inbox.consume_steer()
    assert receipt.status == "pending"
    assert not authored_corrections(agent.state.context[-1].metadata)


@pytest.mark.asyncio
@pytest.mark.parametrize("write_fails", [False, True])
async def test_steer_commit_precedes_snapshot(tmp_path, write_fails):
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
    control = RunInbox(recorder)
    agent = Agent("test", "help", ControlledModel(control))
    control.agent = agent
    control.envelope = Envelope("s")
    control.envelope.bind_turn(recorder.turn_id, "u1")
    receipt = await submit_steer(
        control,
        "c",
        [{"type": "text", "text": "fix"}],
    )
    entered, release = asyncio.Event(), asyncio.Event()
    original = recorder.apply_steers
    if write_fails:
        recorder.apply_steers = AsyncMock(side_effect=OSError("disk full"))
        with pytest.raises(OSError, match="disk full"):
            await control.consume_steer()
        assert not agent.state.context
        assert not control.envelope.response.output
        await control.close()
        assert not store.has_applied_input("c")
        assert receipt.status == "pending"
        store.close()
        return

    async def delayed(messages):
        await original(messages)
        entered.set()
        await release.wait()

    recorder.apply_steers = delayed

    task = asyncio.create_task(consume_steer_events(control))
    try:
        await asyncio.wait_for(entered.wait(), 3)
    finally:
        if not entered.is_set():
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert receipt.status == "applied"
    wire = await DashScopeChatFormatter().format(agent.state.context)
    assert wire[-1]["role"] == "user"
    assert "fix" in str(wire[-1]["content"])
    assert control.envelope.response.output[-1].role == "user"
    await control.close()
    assert store.has_applied_input("c")
    assert receipt.status == "applied"
    store.close()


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
    control = RunInbox(recorder)
    completed = []

    async def tool_one():
        """Finish the first tool and submit a correction."""
        await submit_steer(
            control,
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
            self.inputs.append(await DashScopeChatFormatter().format(messages))
            if len(self.inputs) == 1:
                return ChatResponse(
                    content=[
                        ToolCallBlock(id="one", name="tool_one", input="{}"),
                        ToolCallBlock(id="two", name="tool_two", input="{}"),
                    ],
                    is_last=True,
                )
            assert sorted(completed) == ["one", "two"]
            assert self.inputs[-1][-1]["role"] == "user"
            assert "after both tools" in str(self.inputs[-1][-1]["content"])
            return ChatResponse(content=[TextBlock(text="done")], is_last=True)

    model = ToolModel(control)
    agent = steering_agent(
        model,
        control,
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
    )
    control.envelope = envelope = Envelope("s")
    envelope.bind_turn(recorder.turn_id, "u1")
    control.agent = agent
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
    streams = []

    class Runtime(workspace_module.Runtime):
        def __init__(self, **kwargs):
            pass

        async def run(self, request):
            control = request._run_inbox
            model = ControlledModel(control)
            agent = steering_agent(model, control, max_iters=3)
            envelope = Envelope("s")
            envelope.bind_turn(control.turn_id, "u1")
            control.envelope = envelope
            control.agent = agent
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
        app_services=None,
        chat_manager=None,
        chat_harness=AsyncMock(return_value="qwenpaw"),
        finalize_turn_usage=AsyncMock(),
    )
    identity = dict(session_id="s", user_id="u", channel="console")
    request = AgentRequest(
        **identity,
        input=[
            Message(
                id="u1",
                role="user",
                content=[TextContent(text="go")],
            ),
        ],
    )
    control = request._run_inbox = RunInbox()
    stream = workspace_module.Workspace._stream_query(workspace, request)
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
        await asyncio.wait_for(stream.aclose(), 2)
        assert all(source.ag_frame is None for source in streams)
        assert control.closed and not control.pending
        assert not catalog._handles
        assert catalog.has_applied_input("correction", **identity)
        page = catalog.get_page(**identity)
        assert (
            page.messages[0].metadata["qwenpaw_turn_state"]["status"]
            == "canceled"
        )
        assert [m.role for m in page.messages] == ["user", "assistant", "user"]
        assert page.messages[-1].metadata["input_id"] == "correction"
        catalog.close()
        catalog = TranscriptCatalog(tmp_path)
        assert [m.id for m in catalog.get_page(**identity).messages] == [
            m.id for m in page.messages
        ]
    finally:
        await stream.aclose()
        catalog.close()


@pytest.mark.asyncio
async def test_new_attachment_during_boundary_stays_in_next_batch(
    tmp_path,
    monkeypatch,
):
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
    control = RunInbox(recorder)
    agent = Agent("test", "help", ControlledModel(control))
    control.agent = agent
    envelope = Envelope("s")
    envelope.bind_turn(recorder.turn_id, "u1")
    control.envelope = envelope

    file = tmp_path / "next.txt"
    file.write_text("NEXT_ATTACHMENT", encoding="utf-8")
    await submit_steer(
        control,
        "next",
        [
            {"type": "text", "text": "next"},
            {"type": "file", "file_url": str(file), "file_name": "next.txt"},
        ],
    )
    try:
        from qwenpaw.agents import utils as media

        process_attachment = media.process_file_and_media_blocks_in_message

        async def read_while_another_input_arrives(message):
            await asyncio.wait_for(
                submit_steer(
                    control,
                    "last",
                    [{"type": "text", "text": "also check the date"}],
                ),
                2,
            )
            await process_attachment(message)

        monkeypatch.setattr(
            media,
            "process_file_and_media_blocks_in_message",
            read_while_another_input_arrives,
        )
        for item in await consume_steer_events(control):
            await recorder.observe(item)
        assert list(control.pending) == ["last"]
        for item in await consume_steer_events(control):
            await recorder.observe(item)
        await recorder.finish("completed")
        page = store.get_page(session_id="s", user_id="u", channel="console")
        assert [m.role for m in page.messages] == ["user", "user"]
        assert page.messages[-1].content[0].text == "also check the date"
        assert not control.pending
    finally:
        store.close()
