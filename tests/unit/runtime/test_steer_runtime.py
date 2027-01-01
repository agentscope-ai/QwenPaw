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
from qwenpaw.runtime.envelope import Envelope
from qwenpaw.agents.react_agent import QwenPawAgent
from qwenpaw.config.config import AgentProfileConfig
from qwenpaw.runtime.executor import AgentExecutor
from qwenpaw.runtime.session_input import InputReceipt, SessionInput
from qwenpaw.runtime.steer import RunInbox
from qwenpaw.runtime.steering_history import authored_corrections
from qwenpaw.schemas import AgentRequest, Message, RunStatus, TextContent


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
