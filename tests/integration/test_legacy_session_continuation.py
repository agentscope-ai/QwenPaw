# -*- coding: utf-8 -*-
"""Compare JSON and migrated sessions through real two-turn execution."""

import json
import shutil
from copy import deepcopy
from types import SimpleNamespace

import pytest
from agentscope.agent import ContextConfig, ReActConfig
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import Msg, TextBlock, ToolCallBlock
from agentscope.model import ChatModelBase, ChatResponse
from agentscope.tool import FunctionTool, Toolkit, ToolChunk

from qwenpaw.agents.context.scroll.history import HistoryStore
from qwenpaw.agents.context.scroll.manager import ScrollContextManager
from qwenpaw.agents.context.scroll.memoryspace import MemorySpace
from qwenpaw.agents.react_agent import QwenPawAgent
from qwenpaw.app.chats.session import DatabaseSession, SafeJSONSession
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.config.config import AgentProfileConfig
from qwenpaw.hooks.session.session_hook import (
    SessionPrepareHook,
    SessionSaveHook,
)
from qwenpaw.services.session_state import load_session_state
from qwenpaw.runtime.envelope import Envelope
from qwenpaw.runtime.executor import AgentExecutor
from qwenpaw.schemas import AgentRequest, Message, TextContent


pytestmark = pytest.mark.p0


SUMMARY = """## Active Task
Remember the color green and finish the lookup.
Status: in_progress
## Current State
- The color is green.
## Constraints
- Keep the color unchanged.
## Decisions
- Use deterministic responses.
## Open Work
- Run the next lookup.
"""


def messages_view(messages):
    """Keep model-visible semantics, excluding generated envelope identity."""

    def block_view(block):
        raw = block.model_dump(mode="json")
        # These fields measure execution, not model-visible tool data.
        for key in ("created_at", "finished_at"):
            raw.pop(key, None)
        if block.type not in {"tool_call", "tool_result"}:
            raw.pop("id", None)
        if hasattr(block, "output"):
            raw["output"] = [block_view(item) for item in block.output]
        return raw

    return [
        {
            "role": str(msg.role),
            "name": msg.name,
            "content": [block_view(block) for block in msg.content],
        }
        for msg in messages
    ]


class ContinuationModel(ChatModelBase):
    """Replace provider responses only; retain agent/tool execution."""

    def __init__(self, tool=False):
        super().__init__(
            None,
            "continuation-test",
            self.Parameters(),
            stream=False,
            context_size=8192,
        )
        self.formatter = OpenAIChatFormatter()
        self.inputs = []
        self.tool = tool
        self.summarizing = False

    async def count_tokens(self, messages=None, *args, **kwargs):
        if self.summarizing:
            return max(1, len(str(messages)) // 4)
        return 1

    async def __call__(self, messages, **kwargs):
        self.inputs.append(messages_view(messages))
        if self.summarizing:
            content = [TextBlock(text=SUMMARY)]
        else:
            prompt = next(
                m.get_text_content()
                for m in reversed(messages)
                if m.role == "user"
            )
            round_id = prompt.split()[-1]
            call_id = f"lookup-{round_id}"
            has_result = any(
                b.type == "tool_result" and b.id == call_id
                for m in messages
                for b in m.content
            )
            if not self.tool or has_result:
                # A canned answer must not hide missing history/tool results.
                assert "green" in str(messages_view(messages))
            if self.tool and has_result:
                result = next(
                    b
                    for m in messages
                    for b in m.content
                    if b.type == "tool_result" and b.id == call_id
                )
                assert "green" in str(result.output)
            content = (
                [
                    ToolCallBlock(
                        id=call_id,
                        name="lookup",
                        input='{"key":"color"}',
                    ),
                ]
                if self.tool and not has_result
                else [TextBlock(text=f"answer {round_id}: green")]
            )
        return ChatResponse(content=content, is_last=True)


def make_agent(model, history=None, calls=None):
    async def lookup(key: str):
        """Read a deterministic external value."""
        calls.append(key)
        if history is not None:
            memory = MemorySpace(
                history_db_path=history.path,
                session_id="session",
            )
            try:
                archived = memory.expand(1, 2)
                assert any("green" in row["content"] for row in archived)
                return ToolChunk(
                    content=[
                        TextBlock(
                            text=json.dumps(
                                [
                                    (row["seq"], row["role"], row["content"])
                                    for row in archived
                                ],
                            ),
                        ),
                    ],
                )
            finally:
                memory.close()
        return ToolChunk(content=[TextBlock(text="green")])

    manager = (
        ScrollContextManager(history=history, session_id="session")
        if history is not None
        else None
    )
    agent = QwenPawAgent(
        name="continuation",
        model=model,
        system_prompt="Remember the color.",
        toolkit=Toolkit(tools=[FunctionTool(lookup)]),
        react_config=ReActConfig(max_iters=4),
        middlewares=[],
        agent_config=AgentProfileConfig(id="test", name="Test"),
        context_manager=manager,
    )
    return agent, manager


async def seed_snapshot(root, scenario):
    root.mkdir()
    scroll = scenario == "compressed_scroll"
    history = HistoryStore(root / "history.db") if scroll else None
    model = ContinuationModel()
    agent, manager = make_agent(model, history, [])
    for n in range(6 if scroll else 1):
        agent.state.context.extend(
            [
                Msg(
                    id=f"old-user-{n}",
                    name="user",
                    role="user",
                    content=[
                        TextBlock(
                            text="Remember green. " * (150 if scroll else 1),
                        ),
                    ],
                ),
                Msg(
                    id=f"old-answer-{n}",
                    name="continuation",
                    role="assistant",
                    content=[
                        TextBlock(
                            text="The color is green. "
                            * (150 if scroll else 1),
                        ),
                    ],
                ),
            ],
        )
    if scenario == "tools":
        model.tool = True
        _ = [
            event
            async for event in agent.reply_stream(
                inputs=Msg(
                    id="old-tool-user",
                    name="user",
                    role="user",
                    content=[TextBlock(text="seed tool")],
                ),
            )
        ]
        assert any(
            b.type == "tool_result"
            for m in agent.state.context
            for b in m.content
        )
    if scenario in {"unfinished_tail", "unfinished_tool", "compressed_scroll"}:
        agent.state.context.append(
            Msg(
                id="unfinished",
                name="user",
                role="user",
                content=[TextBlock(text="Continue the pending task")],
            ),
        )
    if scenario == "unfinished_tool":
        agent.state.context.append(
            Msg(
                id="unfinished-assistant",
                name="continuation",
                role="assistant",
                content=[
                    ToolCallBlock(
                        id="pending-lookup",
                        name="lookup",
                        input='{"key":"color"}',
                    ),
                ],
            ),
        )
    if scroll:
        model.summarizing = True
        await agent.compress_context(
            ContextConfig(
                trigger_ratio=0.01,
                reserve_ratio=0.01,
            ),
        )
        assert manager.last_compress["evicted"] > 0
        assert manager.to_dict()["continuation_summary"] is not None
    snapshot = {"agent": agent.state_dict()}
    if manager:
        manager.close()
    return snapshot


async def run_path(root, snapshot, scenario, migrated):
    legacy = root / "sessions"
    legacy.mkdir(parents=True)
    (legacy / "session.json").write_text(json.dumps(snapshot))
    channel = "" if scenario == "acp" else "console"
    identity = dict(session_id="session", user_id="session", channel=channel)
    traces = []
    previous_state = None
    for round_id in (1, 2, 3):
        # The third load verifies the second commit without another model call.
        catalog = TranscriptCatalog(root) if migrated else None
        session = (
            DatabaseSession(catalog=catalog, legacy_save_dir=str(legacy))
            if migrated
            else SafeJSONSession(str(legacy))
        )
        request = AgentRequest(
            session_id="session",
            user_id="",
            request_context={},
            input=[
                Message(
                    id=f"new-user-{round_id}",
                    role="user",
                    content=[TextContent(text=f"continue {round_id}")],
                ),
            ],
            **({"channel": channel} if channel else {}),
        )
        ctx = SimpleNamespace(
            request=request,
            session_id="session",
            session_state=None,
            workspace=SimpleNamespace(session=session, agent_id="test"),
            agent=None,
            mode_state={},
            extras={},
        )
        manager = None
        try:
            ctx.agent_config = SimpleNamespace(session_persistence=True)
            ctx.session_state = await load_session_state(ctx, ctx.agent_config)
            await SessionPrepareHook().run(ctx)
            history = None
            if scenario == "compressed_scroll":
                path = (
                    root
                    / "transcripts"
                    / (catalog.storage_id_for(**identity) + ".db")
                    if catalog
                    else root / "history.db"
                )
                history = HistoryStore(path)
            calls = []
            model = ContinuationModel(
                tool=scenario in {"tools", "compressed_scroll"},
            )
            agent, manager = make_agent(model, history, calls)
            agent.load_state_dict(ctx.session_state)
            ctx.agent = agent
            if previous_state is not None:
                assert agent.state_dict() == previous_state
            loaded = messages_view(agent.state.context)
            if round_id == 3:
                assert "answer 2: green" in str(loaded)
                traces.append({"loaded": loaded})
                continue
            recorder = TranscriptRecorder(store=catalog, request=request)
            await recorder.start()
            envelope = Envelope("session")
            envelope.bind_turn(
                recorder.turn_id,
                f"new-user-{round_id}",
                "scope",
            )
            executor = AgentExecutor(agent, envelope)
            async for event in executor.run(
                [
                    Msg(
                        id=f"new-user-{round_id}",
                        name="user",
                        role="user",
                        content=[TextBlock(text=f"continue {round_id}")],
                    ),
                ],
            ):
                await recorder.observe(event)
            await SessionSaveHook().run(ctx)
            outputs = [event async for event in envelope.finalize()]
            for event in outputs:
                await recorder.observe(event)
            await recorder.finish("completed")
            assert str(outputs[-1].status) in {
                "completed",
                "RunStatus.Completed",
            }
            assert f"answer {round_id}: green" in str(outputs[-1].output)
            if catalog:
                assert catalog.can_fork_turn(
                    **identity,
                    turn_id=recorder.turn_id,
                )
                saved = catalog.read_turn_context(
                    **identity,
                    turn_id=recorder.turn_id,
                )
                assert saved.state["agent"] == {
                    **agent.state_dict(),
                    "mode_state": ctx.mode_state,
                }
            previous_state = deepcopy(agent.state_dict())
            traces.append(
                {
                    "loaded": loaded,
                    "inputs": model.inputs,
                    "calls": calls,
                    "saved": messages_view(agent.state.context),
                },
            )
            assert len(model.inputs) == (2 if model.tool else 1)
            assert calls == (["color"] if model.tool else [])
        finally:
            if manager:
                manager.close()
            if catalog:
                catalog.close()
    return traces


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "ordinary",
        "tools",
        "compressed_scroll",
        "unfinished_tail",
        "unfinished_tool",
        "acp",
    ],
)
async def test_migrated_snapshot_continues_like_json(tmp_path, scenario):
    snapshot = await seed_snapshot(tmp_path / "seed", scenario)
    results = []
    for migrated in (False, True):
        root = tmp_path / ("migrated" if migrated else "json")
        root.mkdir()
        if scenario == "compressed_scroll":
            shutil.copyfile(tmp_path / "seed/history.db", root / "history.db")
        results.append(
            await run_path(root, deepcopy(snapshot), scenario, migrated),
        )
    (tmp_path / "comparison.json").write_text(json.dumps(results, indent=2))
    assert results[0] == results[1]
