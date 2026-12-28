# -*- coding: utf-8 -*-
# pylint: disable=redefined-outer-name,protected-access,unused-argument
"""Unit tests for :class:`ScrollContextManager`.

Covers write-through dedup, the resume checkpoint (no re-append of a restored
window), the boundary-Msg double-presence fix, tool-result preview persistence,
degraded-durability fail-safe (no eviction when a write fails), and retention.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentscope.message import (
    HintBlock,
    Msg,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
)
from agentscope.model import ChatModelBase, ChatResponse, FinishedReason

from qwenpaw.agents.context.base import ContextManager
from qwenpaw.agents.context.scroll import manager as scroll_manager_module
from qwenpaw.agents.context.scroll.continuation_summary import (
    ContinuationSummary,
)
from qwenpaw.agents.context.scroll.eviction_index import Leaf
from qwenpaw.agents.context.scroll.history import HistoryStore
from qwenpaw.agents.context.scroll.manager import ScrollContextManager
from qwenpaw.agents.context.scroll.recall_tool import (
    RECALL_PAGE_METADATA_KEY,
    RecallLoopGuard,
)
from qwenpaw.agents.context.types import ContextWindowUnfitError, LogEntry
from qwenpaw.agents.memory.base_memory_manager import BaseMemoryManager
from qwenpaw.agents.tools.utils import truncate_text_output
from qwenpaw.constant import (
    AUTO_MEMORY_SEARCH_BLOCK_IDS_KEY,
    LOOP_CONTINUATION_MESSAGE_TAG,
    QWENPAW_MESSAGE_TAG_KEY,
    SCROLL_MEMORY_MESSAGE_TAG,
)
from qwenpaw.utils.tool_call_extra import (
    TOOL_CALL_EXTRAS_METADATA_KEY,
    persist_tool_call_extras,
)

# -- fixtures ---------------------------------------------------------------


def user(text: str) -> Msg:
    return Msg(
        name="u",
        role="user",
        content=[TextBlock(type="text", text=text)],
    )


def assistant(text: str, headline: str | None = None) -> Msg:
    if headline:
        text = f"{text}\n⟦ {headline} ⟧"
    return Msg(
        name="a",
        role="assistant",
        content=[TextBlock(type="text", text=text)],
    )


def assistant_with_tool(tcid: str, result_text: str = "RESULT") -> Msg:
    """An AS-2.0 accumulated assistant Msg: text + tool_call + tool_result."""
    return Msg(
        name="a",
        role="assistant",
        content=[
            TextBlock(type="text", text="calling a tool"),
            ToolCallBlock(type="tool_call", id=tcid, name="grep", input="{}"),
            ToolResultBlock(
                type="tool_result",
                id=tcid,
                name="grep",
                output=[TextBlock(type="text", text=result_text)],
            ),
        ],
    )


class FakeModel:
    """Constant token count, or a sequence (last value sticks) to model the
    window shrinking as compress() evicts. ``calls`` counts count_tokens
    invocations (compress must not recount an unchanged context)."""

    def __init__(self, tokens, context_size: int = 1000) -> None:
        self._tokens = (
            list(tokens) if isinstance(tokens, (list, tuple)) else [tokens]
        )
        self.context_size = context_size
        self.calls = 0

    async def count_tokens(self, *args, **kwargs) -> int:
        self.calls += 1
        if len(self._tokens) > 1:
            return self._tokens.pop(0)
        return self._tokens[0]


class PlainSummaryModel(FakeModel):
    """Fake chat model proving PR3 uses normal text generation only."""

    def __init__(
        self,
        tokens,
        responses: list[str],
        *,
        context_size: int = 1000,
    ) -> None:
        super().__init__(tokens, context_size=context_size)
        self._responses = list(responses)
        self.summary_calls: list[dict] = []
        self.summary_input_tokens: list[int] = []

    async def count_tokens(self, *args, **kwargs) -> int:
        if "messages" not in kwargs:
            return await super().count_tokens(*args, **kwargs)
        text = "".join(msg.get_text_content() for msg in kwargs["messages"])
        tokens = max(1, len(text) // 20)
        self.summary_input_tokens.append(tokens)
        return tokens

    async def __call__(self, **kwargs):
        self.summary_calls.append(kwargs)
        text = self._responses.pop(0)
        return ChatResponse(
            content=[TextBlock(type="text", text=text)],
            is_last=True,
        )

    async def generate_structured_output(self, *args, **kwargs):
        raise AssertionError("structured output must not be used")


class HangingSummaryModel(FakeModel):
    """Chat model that stalls until the summary timeout cancels it."""

    def __init__(self, tokens) -> None:
        super().__init__(tokens)
        self.summary_calls = 0

    async def __call__(self, **kwargs):
        del kwargs
        self.summary_calls += 1
        await asyncio.Event().wait()


class CancelConvertingSummaryModel(ChatModelBase):
    """AgentScope model that converts stream cancellation into a response."""

    def __init__(self) -> None:
        super().__init__(
            credential=SimpleNamespace(),
            model="test-model",
            parameters=self.Parameters(),
            max_retries=0,
        )

    async def _call_api(
        self,
        model_name,
        messages,
        tools=None,
        tool_choice=None,
        **kwargs,
    ):
        del model_name, messages, tools, tool_choice, kwargs

        async def hanging_stream():
            await asyncio.Event().wait()
            yield ChatResponse(
                content=[TextBlock(type="text", text="unreachable")],
                is_last=False,
            )

        return hanging_stream()


class InterruptedSummaryModel(FakeModel):
    """Chat model returning AgentScope's non-stream cancellation marker."""

    async def __call__(self, **kwargs):
        del kwargs
        return ChatResponse(
            content=[],
            is_last=True,
            finished_reason=FinishedReason.INTERRUPTED,
        )


class FailingSummaryModel(FakeModel):
    """Chat model simulating a provider/transport failure."""

    def __init__(self, tokens) -> None:
        super().__init__(tokens)
        self.summary_calls = 0

    async def __call__(self, **kwargs):
        del kwargs
        self.summary_calls += 1
        raise RuntimeError("provider unavailable")


class FakeConfig:
    trigger_ratio = 0.1
    reserve_ratio = 0.5


class FakeState:
    def __init__(self, context: list[Msg]) -> None:
        self.context = context


class FakeAgent:
    """Minimal stand-in exposing the AS-2.0 surface the manager touches."""

    def __init__(
        self,
        context: list[Msg],
        tokens: int | list[int] = 200,
    ) -> None:
        self.state = FakeState(context)
        self.model = FakeModel(tokens)
        self.context_config = FakeConfig()
        self._split_return: tuple | None = None
        self.omitted_thinking_ids: set[str] = set()

    async def _prepare_model_input(self) -> dict:
        return {"tools": []}

    async def _split_context_for_compression(self, reserve, tools) -> tuple:
        if self._split_return is not None:
            return self._split_return
        # Default: compress everything but the last msg.
        return (self.state.context[:-1], self.state.context[-1:])

    def _set_formatter_thinking_omit_ids(self, block_ids: set[str]) -> bool:
        self.omitted_thinking_ids = set(block_ids)
        return True


class AutoMemoryMsgBuilder(BaseMemoryManager):
    """Concrete memory manager used only to build synthetic memory messages."""

    async def start(self) -> None:
        pass

    async def close(self) -> bool:
        return True

    def get_memory_prompt(self) -> str:
        return ""

    async def memory_search(self, query: str, **_kwargs):
        del query
        return None

    async def auto_memory(self, messages: list[Msg], **_kwargs) -> str:
        del messages
        return ""


@pytest.fixture
def store(tmp_path: Path) -> HistoryStore:
    h = HistoryStore(tmp_path / "history.db")
    yield h
    h.close()


def make_manager(store: HistoryStore, **kw) -> ScrollContextManager:
    kw.setdefault("session_id", "s1")
    kw.setdefault("agent_id", "ag1")
    return ScrollContextManager(history=store, **kw)


def auto_memory_search_msg(*, query: str, max_results: int, text: str) -> Msg:
    return AutoMemoryMsgBuilder(
        working_dir="",
        agent_id="ag1",
    )._build_auto_memory_search_msg(
        query=query,
        max_results=max_results,
        text=text,
    )


def _persist_signature(msg: Msg, tool_id: str) -> None:
    persist_tool_call_extras(
        msg,
        {
            tool_id: {
                "provider_id": "example",
                "extra_content": {"thought_signature": "signature-abc"},
            },
        },
    )


# -- write-through dedup -----------------------------------------------------


def test_persist_new_writes_each_turn_once(store: HistoryStore):
    mgr = make_manager(store)
    ctx = [user("hi"), assistant("there", headline="greeted")]
    agent = FakeAgent(ctx)
    mgr._persist_new(agent)
    mgr._persist_new(agent)  # idempotent: same context again
    assert store.count("s1") == 2


def test_persist_new_records_seq_and_headline_leaf(store: HistoryStore):
    mgr = make_manager(store)
    a = assistant("did it", headline="milestone")
    agent = FakeAgent([user("go"), a])
    mgr._persist_new(agent)
    assert a.id in mgr._leaf_by_id
    assert mgr._leaf_by_id[a.id].headline == "milestone"
    assert a.id in mgr._seq_by_id


def test_persist_new_refreshes_late_tool_call_metadata(store: HistoryStore):
    """A streamed assistant row must gain metadata when its tool call lands."""
    mgr = make_manager(store)
    turn = assistant("starting")
    agent = FakeAgent([turn])
    mgr._persist_new(agent)

    turn.content.extend(
        [
            ToolCallBlock(
                type="tool_call",
                id="call-late",
                name="grep",
                input="{}",
            ),
            ToolResultBlock(
                type="tool_result",
                id="call-late",
                name="grep",
                output="done",
            ),
        ],
    )
    _persist_signature(turn, "call-late")
    mgr._persist_new(agent)

    row = store._conn.execute(
        "SELECT blocks, metadata FROM conversation_history "
        "WHERE kind='model_turn' AND dedup_key = ?",
        (turn.id,),
    ).fetchone()
    stored_blocks = json.loads(row["blocks"])
    assert any(block["id"] == "call-late" for block in stored_blocks)
    assert json.loads(row["metadata"])[TOOL_CALL_EXTRAS_METADATA_KEY] == {
        "call-late": {
            "provider_id": "example",
            "extra_content": {"thought_signature": "signature-abc"},
        },
    }


def test_tool_result_persisted_under_tool_call_id(store: HistoryStore):
    mgr = make_manager(store)
    msg = assistant_with_tool("call-1", "big output")
    msg.content[2].metadata.update(
        {
            "qwenpaw_truncation": {
                "0": {
                    "file_path": "/tmp/artifact.txt",
                },
            },
        },
    )
    agent = FakeAgent([msg])
    mgr._persist_new(agent)
    rows = store._conn.execute(
        "SELECT content, metadata FROM conversation_history "
        "WHERE kind='tool_result' AND tool_call_id='call-1'",
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["content"] == "big output"
    assert json.loads(rows[0]["metadata"])["qwenpaw_truncation"]["0"] == {
        "file_path": "/tmp/artifact.txt",
    }


def test_auto_memory_search_message_not_persisted(store: HistoryStore):
    """Auto-search context is live-only and must not pollute history.db."""
    mgr = make_manager(store)
    auto_msg = auto_memory_search_msg(
        query="deploy plan",
        max_results=2,
        text="remembered deployment notes",
    )
    agent = FakeAgent([user("what was the deploy plan?"), auto_msg])

    mgr._persist_new(agent)

    rows = store._conn.execute(
        "SELECT kind, name, content FROM conversation_history ORDER BY seq",
    ).fetchall()
    assert [(r["kind"], r["name"], r["content"]) for r in rows] == [
        ("context_msg", None, "what was the deploy plan?"),
    ]


def test_auto_memory_search_blocks_stripped_from_mixed_message(
    store: HistoryStore,
):
    """If a real Msg also carries auto-search blocks, keep only real blocks."""
    mgr = make_manager(store)
    real_block = TextBlock(type="text", text="real reply")
    synthetic_block = TextBlock(type="text", text="synthetic memory context")
    msg = Msg(
        name="a",
        role="assistant",
        content=[real_block, synthetic_block],
        metadata={
            AUTO_MEMORY_SEARCH_BLOCK_IDS_KEY: [synthetic_block.id],
        },
    )

    mgr._persist_new(FakeAgent([msg]))

    rows = store._conn.execute(
        "SELECT kind, content, metadata FROM conversation_history",
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["kind"] == "model_turn"
    assert rows[0]["content"] == "real reply"


# -- resume: a restored window is not re-appended ---------------------------


def test_checkpoint_round_trip_prevents_reappend(store: HistoryStore):
    ctx = [
        user("hi"),
        assistant("a1", headline="h1"),
        assistant("a2", headline="h2"),
    ]
    mgr1 = make_manager(store)
    mgr1._persist_new(FakeAgent(ctx))
    assert store.count("s1") == 3
    snap = mgr1.to_dict()

    # Fresh manager (new process / reload) over the SAME restored context.
    mgr2 = make_manager(store)
    mgr2.load_state(snap)
    assert mgr2._persisted_ids == mgr1._persisted_ids
    mgr2._persist_new(FakeAgent(ctx))
    assert store.count("s1") == 3  # nothing re-appended


def test_checkpoint_round_trip_preserves_seen_tool_results(
    store: HistoryStore,
):
    """Active-turn folding eligibility survives a session resume."""
    ctx = [user("run it"), assistant_with_tool("call-seen", "x" * 500)]
    agent = FakeAgent(ctx)
    mgr1 = make_manager(store)
    mgr1._persist_new(agent)
    captured = mgr1.model_input_tool_result_ids(agent)
    assert captured == {"call-seen"}
    mgr1.acknowledge_model_input_tool_results(captured)

    mgr2 = make_manager(store)
    mgr2.load_state(mgr1.to_dict())

    assert mgr2._seen_tool_result_ids == {"call-seen"}


def test_checkpoint_round_trip_preserves_active_thinking_fold_state(
    store: HistoryStore,
):
    """Acknowledgement and request-only omission survive session resume."""
    thought = ThinkingBlock(thinking="reasoning already consumed")
    ctx = [
        user("run it"),
        Msg(
            name="a",
            role="assistant",
            content=[thought, TextBlock(text="go")],
        ),
    ]
    agent = FakeAgent(ctx)
    mgr1 = make_manager(store)
    captured = mgr1.model_input_thinking_block_ids(agent)
    mgr1.acknowledge_model_input_thinking_blocks(captured)
    mgr1._folded_thinking_block_ids.update(captured)

    mgr2 = make_manager(store)
    mgr2.load_state(mgr1.to_dict())
    resumed = FakeAgent(ctx)

    assert mgr2.model_input_thinking_block_ids(resumed) == set()
    assert resumed.omitted_thinking_ids == {thought.id}
    assert mgr2._seen_thinking_block_ids == {thought.id}


def test_reappend_blocked_by_db_even_without_checkpoint(store: HistoryStore):
    """Belt-and-suspenders: even a fresh manager with no checkpoint cannot
    duplicate rows, because the ux_dedup unique index drops them."""
    ctx = [user("hi"), assistant("a1", headline="h1")]
    make_manager(store)._persist_new(FakeAgent(ctx))
    make_manager(store)._persist_new(FakeAgent(ctx))  # no load_state
    assert store.count("s1") == 2


def test_load_state_tolerates_garbage(store: HistoryStore):
    mgr = make_manager(store)
    mgr.load_state(None)
    mgr.load_state({})
    assert mgr._persisted_ids == set()


# -- tool-result preview persistence ----------------------------------------


def test_tool_result_preview_is_persisted_once(store: HistoryStore):
    """Tool results are persisted exactly as they appear in live context."""
    mgr = make_manager(store)
    preview = (
        "partial output\n"
        "<<<EXECUTION_TOOL_RESULT_TRUNCATED>>>\n"
        "Full output saved to: /tmp/tool-result.txt."
    )
    agent = FakeAgent([assistant_with_tool("call-1", preview)])
    mgr._persist_new(agent)

    rows = store._conn.execute(
        "SELECT content FROM conversation_history "
        "WHERE kind='tool_result' AND tool_call_id='call-1'",
    ).fetchall()
    assert [row["content"] for row in rows] == [preview]
    mgr._persist_new(agent)
    rows = store._conn.execute(
        "SELECT content FROM conversation_history "
        "WHERE kind='tool_result' AND tool_call_id='call-1'",
    ).fetchall()
    assert [row["content"] for row in rows] == [preview]
    assert "call-1" in mgr._persisted_tcids


# -- compress: eviction + the boundary double-presence fix ------------------


async def test_compress_evicts_middle_into_index(store: HistoryStore):
    # A newer user turn follows the evictable middle: the active turn (last
    # user msg onward) stays live, the finished older turns are evicted.
    ctx = [
        user("task"),
        assistant("step", headline="did-step"),
        user("next question"),
        assistant("recent"),
    ]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=200)
    agent._split_return = (
        ctx[:2],
        ctx[2:],
    )  # compress [task, step], keep [next, recent]
    await mgr.compress(agent)
    # Context is rebuilt as placeholder + tail.
    assert len(agent.state.context) == 3
    names = [m.name for m in agent.state.context]
    assert names[0] == "memory"  # the index placeholder leads
    assert "did-step" in mgr._index.render()
    assert (
        "[continuity checkpoint]"
        not in agent.state.context[0].get_text_content()
    )
    assert mgr.last_compress["evicted"] == 2  # /compact reporting source


async def test_compress_prunes_bookkeeping_to_live_context(
    store: HistoryStore,
):
    old_u = user("old request")
    old_a = assistant("old reply", headline="OLD")
    old_tool = assistant_with_tool("call-old")
    current_u = user("current request")
    current_tool = assistant_with_tool("call-current")
    ctx = [old_u, old_a, old_tool, current_u, current_tool]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=200)
    agent._split_return = (ctx[:3], ctx[3:])

    await mgr.compress(agent)

    archived_ids = {old_u.id, old_a.id, old_tool.id}
    live_ids = {current_u.id, current_tool.id}
    for mapping in (
        mgr._persisted_ids,
        mgr._seq_by_id,
        mgr._model_turn_seq,
        mgr._model_turn_nblk,
        mgr._leaf_by_id,
    ):
        assert archived_ids.isdisjoint(mapping)
    assert live_ids <= mgr._persisted_ids
    assert live_ids <= mgr._seq_by_id.keys()
    assert "call-old" not in mgr._persisted_tcids
    assert "call-old" not in mgr._seq_by_tcid
    assert "call-current" in mgr._persisted_tcids
    assert "call-current" in mgr._seq_by_tcid
    assert mgr._synthetic_ids == {agent.state.context[0].id}

    previous_placeholder = agent.state.context[0].id
    next_u = user("next request")
    next_a = assistant("next reply")
    agent.state.context.extend([next_u, next_a])
    agent._split_return = (
        agent.state.context[:-2],
        agent.state.context[-2:],
    )

    await mgr.compress(agent)

    for mapping in (
        mgr._persisted_ids,
        mgr._seq_by_id,
        mgr._model_turn_seq,
        mgr._model_turn_nblk,
        mgr._leaf_by_id,
    ):
        assert live_ids.isdisjoint(mapping)
    assert {next_u.id, next_a.id} <= mgr._persisted_ids
    assert "call-current" not in mgr._persisted_tcids
    assert "call-current" not in mgr._seq_by_tcid
    assert len(mgr._synthetic_ids) == 1
    assert previous_placeholder not in mgr._synthetic_ids
    assert mgr._synthetic_ids == {agent.state.context[0].id}


async def test_compress_does_not_index_boundary_msg_still_in_tail(
    store: HistoryStore,
):
    """The boundary Msg is deep-copied into BOTH split halves under the same
    id. It must NOT be folded into the eviction index while its reserve copy
    is still live in the tail."""
    old_task = user("task")
    a = assistant("middle turn", headline="MIDDLE")
    current = user("current request")
    boundary = assistant("boundary turn", headline="BOUNDARY")
    ctx = [old_task, a, current, boundary]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=200)
    # Mimic AgentScope: boundary id appears in BOTH halves (same id).
    compress_half = boundary
    reserve_half = Msg(
        name="a",
        role="assistant",
        content=[TextBlock(type="text", text="boundary tail blocks")],
    )
    object.__setattr__(
        reserve_half,
        "id",
        boundary.id,
    )  # same id, fewer blocks
    agent._split_return = (
        [old_task, a, current, compress_half],
        [reserve_half],
    )

    await mgr.compress(agent)
    rendered = mgr._index.render()
    assert "MIDDLE" in rendered  # the genuinely evicted turn
    assert "BOUNDARY" not in rendered  # still live → must not be indexed
    # And the boundary id is still present in the live context.
    assert boundary.id in {m.id for m in agent.state.context}
    assert boundary.id in mgr._persisted_ids
    assert boundary.id in mgr._seq_by_id
    assert boundary.id in mgr._model_turn_seq


async def test_compress_restores_complete_non_active_tool_boundary(
    store: HistoryStore,
):
    """A retained non-active boundary Msg must not remain a block fragment.

    AgentScope's splitter can reserve only the tool_result half of a Msg.  The
    orphan sanitizer used to drop that fragment, silently losing the retained
    boundary.  Restore the full live Msg before sanitizing instead.
    """
    old_u = user("older question")
    old_a = assistant("older reply", headline="OLD")
    boundary = assistant_with_tool("call-boundary")
    _persist_signature(boundary, "call-boundary")
    cur_u = user("current request")
    cur_a = assistant("current reply")
    ctx = [old_u, old_a, boundary, cur_u, cur_a]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=200)
    reserve_fragment = Msg(
        name="a",
        role="assistant",
        content=[boundary.content[-1]],
    )
    object.__setattr__(reserve_fragment, "id", boundary.id)
    agent._split_return = (
        [old_u, old_a, boundary],
        [reserve_fragment, cur_u, cur_a],
    )

    await mgr.compress(agent)

    retained = next(
        msg for msg in agent.state.context if msg.id == boundary.id
    )
    assert retained is boundary
    assert [block.type for block in retained.content] == [
        "text",
        "tool_call",
        "tool_result",
    ]
    assert retained.metadata[TOOL_CALL_EXTRAS_METADATA_KEY] == (
        boundary.metadata[TOOL_CALL_EXTRAS_METADATA_KEY]
    )


async def test_compress_keeps_active_turn_live(store: HistoryStore):
    """The token-based split may push the CURRENT user request (and its
    running assistant chain) into the compress half. The active turn must
    stay live — evicting it makes the model answer an older message
    (#5747)."""
    old_u = user("older question")
    old_a = assistant("older reply", headline="OLD")
    cur_u = user("/heartbeat")
    cur_a = assistant("running tools", headline="RUNNING")
    ctx = [old_u, old_a, cur_u, cur_a]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=200)
    # A long active turn blows the reserve budget: the split reserves nothing
    # and would evict the current request along with the old turns.
    agent._split_return = (ctx, [])
    await mgr.compress(agent)
    live_ids = [m.id for m in agent.state.context]
    assert cur_u.id in live_ids and cur_a.id in live_ids
    rendered = mgr._index.render()
    assert "OLD" in rendered  # the finished old turn is evicted
    assert "RUNNING" not in rendered  # the active turn is not
    # The active turn sits after the placeholder, mirroring a normal tail.
    names = [m.name for m in agent.state.context]
    assert names.index("memory") < live_ids.index(cur_u.id)


async def test_compress_does_not_evict_user_only_turn_boundary(
    store: HistoryStore,
):
    """If the split lands between an old user request and its assistant
    reply, pull the reply into the evicted middle. Otherwise scroll archives a
    user-only span and misses the existing assistant headline."""
    old_u = user("generate a long fixture")
    old_a = assistant("fixture generated", headline="FIXTURE GENERATED")
    cur_u = user("summarize it")
    cur_a = assistant("summary", headline="SUMMARY")
    ctx = [old_u, old_a, cur_u, cur_a]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=200)
    agent._split_return = ([old_u], [old_a, cur_u, cur_a])

    await mgr.compress(agent)

    rendered = mgr._index.render()
    assert "FIXTURE GENERATED" in rendered
    assert old_a.id not in {m.id for m in agent.state.context}
    assert cur_u.id in {m.id for m in agent.state.context}
    assert cur_a.id in {m.id for m in agent.state.context}


def continuation_stub(text: str = "Continue working on the task.") -> Msg:
    """The user-role stub loop gates / stop handlers inject mid-turn."""
    return Msg(
        name="user",
        role="user",
        content=[TextBlock(type="text", text=text)],
        metadata={QWENPAW_MESSAGE_TAG_KEY: LOOP_CONTINUATION_MESSAGE_TAG},
    )


async def test_active_turn_anchor_skips_continuation_stubs(
    store: HistoryStore,
):
    """A loop-continuation stub is user-role but NOT a new request: the
    active-turn anchor must stay on the real request that started the turn,
    or the real request becomes evictable middle again (#5746, loop-session
    flavor)."""
    old_u = user("older question")
    old_a = assistant("older reply", headline="OLD")
    real_u = user("write the report")
    a1 = assistant("working on it", headline="MID-TASK")
    stub = continuation_stub()
    a2 = assistant("continuing the report")
    ctx = [old_u, old_a, real_u, a1, stub, a2]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=200)
    agent._split_return = (ctx, [])  # split would evict everything
    await mgr.compress(agent)
    live_ids = [m.id for m in agent.state.context]
    # The whole extended turn — real request, pre-stub reply, the stub
    # itself, and the post-stub reply — stays live.
    for m in (real_u, a1, stub, a2):
        assert m.id in live_ids
    rendered = mgr._index.render()
    assert "OLD" in rendered  # the finished old turn is evicted
    assert "MID-TASK" not in rendered  # the extended active turn is not


async def test_compress_noop_when_active_turn_fits_reserve(
    store: HistoryStore,
):
    """Single-user-msg session (e.g. a cron run): the whole context is the
    active turn and nothing is evictable. While the window still fits the
    reserve, compress leaves it untouched — no compaction, no fold."""
    ctx = [
        user("/heartbeat"),
        assistant("step one", headline="S1"),
        assistant("step two", headline="S2"),
    ]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=200)  # over trigger, under reserve (500)
    agent._split_return = (ctx, [])
    await mgr.compress(agent)
    assert [m.id for m in agent.state.context] == [m.id for m in ctx]
    assert mgr._index.is_empty


def _multi_tool_turn(n: int = 3, *, padding: int = 0) -> Msg:
    """An accumulated assistant Msg with ``n`` completed call/result pairs."""
    blocks = []
    for i in range(n):
        blocks.append(TextBlock(type="text", text=f"step {i}"))
        blocks.append(
            ToolCallBlock(
                type="tool_call",
                id=f"c{i}",
                name="grep",
                input="{}",
            ),
        )
        blocks.append(
            ToolResultBlock(
                type="tool_result",
                id=f"c{i}",
                name="grep",
                output=[
                    TextBlock(
                        type="text",
                        text=f"RESULT-{i}" + "x" * padding,
                    ),
                ],
            ),
        )
    return Msg(name="a", role="assistant", content=blocks)


def _completed_tool_turn(tcid: str, *, padding: int = 5000) -> Msg:
    """A finished historical turn with one recoverable tool result."""
    return assistant_with_tool(tcid, f"RESULT-{tcid}" + "x" * padding)


def _completed_tool_history(
    count: int,
    *,
    padding: int = 5000,
) -> list[Msg]:
    """Build completed user/assistant turns with one tool result each."""
    history: list[Msg] = []
    for index in range(count):
        history.extend(
            [
                user(f"request-{index}"),
                _completed_tool_turn(f"tool-{index}", padding=padding),
            ],
        )
    return history


class _RealisticScrollConfig:
    trigger_ratio = 0.8
    reserve_ratio = 0.1


class _CopyableScrollConfig(_RealisticScrollConfig):
    def model_copy(self, *, update):
        """Return a config clone with the requested field updates."""
        return SimpleNamespace(
            trigger_ratio=update.get("trigger_ratio", self.trigger_ratio),
            reserve_ratio=update.get("reserve_ratio", self.reserve_ratio),
        )


_VALID_CONTINUATION_SUMMARY = """## Active Task
Fix provider discovery.
Status: in_progress

## Current State
- DashScope passes.

## Constraints
- Keep the public API unchanged.

## Decisions
- Preserve fallback behavior.

## Open Work
- Fix the OpenAI timeout.
"""


class _CheckpointModel(PlainSummaryModel):
    count_tokens = ChatModelBase.count_tokens


def _checkpoint_agent(store, *, summaries=1):
    from agentscope.state import AgentState
    from qwenpaw.agents.react_agent import QwenPawAgent

    agent = object.__new__(QwenPawAgent)
    agent.state = AgentState(context=[user("Fix provider discovery")])
    agent.name = "a"
    agent._agent_config = SimpleNamespace(
        running=SimpleNamespace(
            light_context_config=SimpleNamespace(
                context_compact_config=SimpleNamespace(enabled=True),
                decision_compact_config=SimpleNamespace(enabled=False),
            ),
        ),
    )
    agent._context_manager = make_manager(store)
    agent.context_config = _CopyableScrollConfig()
    agent.context_config.compression_tool_enabled = False
    agent._get_system_prompt = AsyncMock(return_value="system")
    agent.toolkit = SimpleNamespace(
        get_tool_schemas=AsyncMock(return_value=[]),
    )
    agent.model = _CheckpointModel(
        0,
        [_VALID_CONTINUATION_SUMMARY] * summaries,
        context_size=8192,
    )
    _append_checkpoint_batch(agent, 0)
    return agent


def _append_checkpoint_batch(agent, start):
    for n in range(start, start + 8):
        agent.state.append_context(
            "a",
            [
                ThinkingBlock(thinking=f"thought-{n}"),
                ToolCallBlock(
                    id=f"call-{n}",
                    name="write_file",
                    state="finished",
                    input=json.dumps(
                        {"content": "x" * 16000 if n < start + 3 else str(n)},
                    ),
                ),
                ToolResultBlock(
                    id=f"call-{n}",
                    name="write_file",
                    state="success",
                    output=[TextBlock(text=f"evidence-{n}")],
                ),
            ],
        )
    agent._context_manager.acknowledge_model_input_tool_results(
        {f"call-{n}" for n in range(start + 7)},
    )


async def test_checkpoint_restarts_chain_without_rewriting_reply(store):
    from agentscope.formatter import DeepSeekChatFormatter
    from qwenpaw.agents.model_factory import (
        _create_file_block_support_formatter,
    )
    from qwenpaw.providers.capping_formatter import (
        _CappingAnthropicFormatter,
        _CappingOpenAIFormatter,
    )

    agent = _checkpoint_agent(store)
    mgr = agent._context_manager
    original = agent.state.context[-1]
    await mgr.compress(agent)
    assert mgr.last_compress["checkpoint"]
    assert agent.state.context[-1] is original
    prompt = agent.model.summary_calls[0]["messages"][1].get_text_content()
    assert "evidence-7" not in prompt
    prepared = await agent._prepare_model_input()
    assert await agent.model.count_tokens(**prepared) < 8192
    for formatter in (
        _create_file_block_support_formatter(
            _CappingOpenAIFormatter,
            provider_id="deepseek",
        )(),
        DeepSeekChatFormatter(),
        _create_file_block_support_formatter(_CappingAnthropicFormatter)(),
    ):
        wire = await formatter.format(prepared["messages"])
        text = json.dumps(wire)
        assert "Fix provider discovery" in text
        assert "DashScope passes" in text
        assert "evidence-7" in text and "evidence-3" in text
        assert "thought-0" not in text and "x" * 16000 not in text
        assert all(m["role"] in ("system", "user") for m in wire)

    restored = make_manager(store)
    restored.load_state(json.loads(json.dumps(mgr.to_dict())))
    agent._context_manager = restored
    agent.state.append_context(
        "a",
        [
            ThinkingBlock(thinking="new reasoning"),
            ToolCallBlock(id="next", name="verify", input="{}"),
        ],
    )
    restored.on_save(agent, [])
    messages = (await agent._prepare_model_input())["messages"]
    wire = await DeepSeekChatFormatter().format(messages)
    assert wire[-1]["reasoning_content"] == "new reasoning"
    assert wire[-1]["tool_calls"][0]["id"] == "next"
    assert "thought-0" not in json.dumps(wire)
    stored = store._conn.execute(
        "SELECT blocks FROM conversation_history WHERE dedup_key = ?",
        (original.id,),
    ).fetchone()
    blocks = json.loads(stored["blocks"])
    assert blocks[1]["input"] == original.content[1].input
    assert blocks[-1]["id"] == "next"


async def test_checkpoint_preserves_trailing_finalization_hints(store):
    agent = _checkpoint_agent(store)
    hints = [HintBlock(hint="last iteration"), HintBlock(hint="answer now")]
    agent.state.append_context("a", hints)
    await agent._context_manager.compress(agent)
    reply = (await agent._prepare_model_input())["messages"][-1]
    assert reply.content[-2:] == hints
    assert "evidence-7" in reply.content[-3].hint


async def test_checkpoint_waits_for_overflow_or_provider_rejection(store):
    agent = _checkpoint_agent(store)
    agent.model.context_size = 14000
    mgr = agent._context_manager
    await mgr.compress(agent)
    assert not agent.model.summary_calls
    assert await mgr.recover_from_context_overflow(agent)
    assert mgr.last_compress["checkpoint"]


async def test_checkpoint_restored_compact_and_usage_share_request_view(
    store,
    monkeypatch,
):
    from agentscope.agent import Agent
    from qwenpaw.agents.command_handler import CommandHandler
    from qwenpaw.token_usage import turn_usage

    agent = _checkpoint_agent(store)
    await agent._context_manager.compress(agent)
    # Compare both reporting paths with the estimate from a real request.
    estimates = []
    monkeypatch.setattr(
        "qwenpaw.agents.react_agent.set_conversation_context_tokens",
        estimates.append,
    )
    await agent._prepare_model_input()
    live_tokens = estimates[-1]
    assert 0 < live_tokens < agent.model.context_size
    snapshot = {"agent": agent.state_dict()}
    handler = CommandHandler(
        agent_name="a",
        state=agent.state,
        scroll_state=snapshot["agent"]["scroll"],
    )
    config = agent._agent_config
    config.running.history_max_length = 10000
    config.running.light_context_config.token_count_estimate_divisor = 4
    monkeypatch.setattr(
        handler,
        "_get_runtime_config_async",
        AsyncMock(return_value=config),
    )
    monkeypatch.setattr(
        "qwenpaw.agents.command_handler.get_model_max_input_length",
        lambda _: 8192,
    )
    history = await handler._process_history([])
    assert f"Estimated tokens: {live_tokens}\n" in history.get_text_content()
    restored = make_manager(store)
    restored.load_state(snapshot["agent"]["scroll"])
    # Standalone /compact uses the raw AgentScope preparation method.
    monkeypatch.setattr(
        agent,
        "_prepare_model_input",
        Agent._prepare_model_input.__get__(agent),
    )
    await restored.compress(
        agent,
        SimpleNamespace(trigger_ratio=1e-6, reserve_ratio=0.1),
    )
    assert not restored.last_compress.get("checkpoint")
    assert len(agent.model.summary_calls) == 1
    monkeypatch.setattr(
        turn_usage.TokenRecordingModelWrapper,
        "pop_usage_for_session",
        lambda _: {"context_size": 8192},
    )
    _, ctx, state = await turn_usage.resolve_turn_usage(
        session_id="s1",
        agent_id="ag1",
        session=object(),
        user_id="u",
        channel="console",
        runtime_state=snapshot,
    )
    assert ctx["estimated_tokens"] == live_tokens
    await turn_usage.attach_turn_usage(
        session_id="s1",
        agent_id="ag1",
        agent_state=state,
        archived_messages=[],
        context_manager=restored,
    )
    saved = state.context[-1].metadata[turn_usage.TURN_USAGE_META_KEY]
    assert saved["context_usage"] == ctx
    assert "x" * 16000 in state.context[-1].content[1].input


async def test_checkpoint_recall_survives_split_reply_and_restore(store):
    from qwenpaw.agents.context.scroll.memoryspace import MemorySpace

    agent = _checkpoint_agent(store)
    mgr = agent._context_manager
    await mgr.compress(agent)
    assert mgr.last_compress["checkpoint"]
    expected = agent.state.context[-1].content[1].input
    agent.state.context.append(assistant("background notification"))
    agent.state.append_context("a", _multi_tool_turn(9).content)
    mgr.on_save(agent, [])

    def check_recall():
        space = MemorySpace(
            history_db_path=str(store.path),
            session_id="s1",
            agent_id="ag1",
        )
        try:
            first, result = space.recall_tool("call-0")
            assert first["tool_input"] == expected
            assert result["content"] == "evidence-0"
            assert space.recall_tool("c8")[0]["tool_input"] == "{}"
        finally:
            space.close()

    check_recall()
    snapshot = agent.state_dict()
    agent._context_manager = make_manager(store)
    agent.load_state_dict(snapshot)
    agent.state.context[-1].content.append(TextBlock(text="done"))
    agent._context_manager.on_save(agent, [])
    check_recall()


async def test_checkpoint_skips_when_eviction_restores_headroom(store):
    agent = _checkpoint_agent(store)
    agent.model.context_size = 20000
    agent.state.context[:0] = [user("previous"), assistant("y" * 24000)]
    mgr = agent._context_manager
    assert await mgr.recover_from_context_overflow(agent)
    assert mgr.last_compress["evicted"]
    assert len(agent.model.summary_calls) == 1


@pytest.mark.parametrize("split", [True, False])
async def test_checkpoint_requires_exact_archived_inputs(store, split):
    agent = _checkpoint_agent(store)
    mgr = agent._context_manager
    reply = agent.state.context[-1]
    if split:
        # A legacy snapshot may have archived only the longer first fragment.
        earlier = _multi_tool_turn(9).model_copy(update={"id": reply.id})
        agent.state.context[-1] = earlier
        mgr.on_save(agent, [])
        agent.state.context[-1] = reply
    else:
        mgr.on_save(agent, [])
        reply.content[1].input = "changed" + reply.content[1].input
    with pytest.raises(ContextWindowUnfitError):
        await mgr.compress(agent)
    assert not agent.model.summary_calls
    assert agent.state.context[-1] is reply


async def test_second_checkpoint_advances_without_replaying_first(store):
    agent = _checkpoint_agent(store, summaries=2)
    mgr = agent._context_manager
    await mgr.compress(agent)
    mgr.acknowledge_model_input_tool_results({"call-7"})
    _append_checkpoint_batch(agent, 8)
    await mgr.compress(agent)
    assert len(agent.model.summary_calls) == 2
    prompt = agent.model.summary_calls[-1]["messages"][1].get_text_content()
    assert "evidence-7" in prompt and "evidence-0" not in prompt
    prepared = await agent._prepare_model_input()
    hint = prepared["messages"][-1].content[0].hint
    assert "evidence-15" in hint and "evidence-7" not in hint


@pytest.mark.parametrize(
    "reason",
    ["pending", "unread", "disabled", "summary_failure", "still_too_large"],
)
async def test_checkpoint_preserves_unsafe_or_failed_reply(store, reason):
    agent = _checkpoint_agent(store)
    mgr = agent._context_manager
    if reason == "pending":
        # The final result only closes one of two parallel calls.
        agent.state.context[-1].content.insert(
            -1,
            ToolCallBlock(id="pending", name="verify", input="{}"),
        )
    elif reason == "disabled":
        light = agent._agent_config.running.light_context_config
        light.context_compact_config.enabled = False
    elif reason == "unread":
        mgr._seen_tool_result_ids.clear()
    elif reason == "still_too_large":
        agent.state.context[-1].content[-1].output = "y" * 40000
    else:
        agent.model._responses = ["invalid", "invalid"]
    with pytest.raises(ContextWindowUnfitError):
        await mgr.compress(agent)
    if reason in ("pending", "unread", "disabled"):
        assert not agent.model.summary_calls
    assert not mgr.last_compress.get("checkpoint")
    assert (
        "x" * 16000
        in (await agent._prepare_model_input())["messages"][-1]
        .content[1]
        .input
    )


async def test_eviction_generates_plain_text_pointer_backed_summary(
    store: HistoryStore,
):
    old = [user("fix discovery"), assistant("DashScope passes")]
    current = user("continue")
    ctx = [*old, current]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=[900, 300])
    agent.model = PlainSummaryModel([900, 300], [_VALID_CONTINUATION_SUMMARY])
    agent.context_config = _RealisticScrollConfig()
    agent._split_return = (old, [current])

    await mgr.compress(
        agent,
        instructions=HintBlock(
            hint="Prioritize provider failures.",
            source="user",
        ),
    )

    assert len(agent.model.summary_calls) == 1
    call = agent.model.summary_calls[0]
    assert call["tools"] is None
    assert call["max_tokens"] == 256
    assert call["disable_thinking"] is True
    assert "structured_model" not in call
    assert "Do NOT return JSON" in call["messages"][1].get_text_content()
    assert (
        "Prioritize provider failures."
        in call["messages"][1].get_text_content()
    )
    assert (
        "It is not evidence, conversation state"
        in call["messages"][1].get_text_content()
    )
    assert (
        "Create the first continuation summary"
        in call["messages"][1].get_text_content()
    )
    summary = mgr.describe_summary()
    assert "## Active Task\nFix provider discovery." in summary
    # The model-visible summary stays clean; code retains the range internally.
    assert "[seq:" not in summary
    placeholder = agent.state.context[0].get_text_content()
    assert "[archived task state]" in placeholder
    assert "not a user message" in placeholder
    assert "sequence range 1–2" in placeholder
    assert placeholder.index("[context compressed]") < placeholder.index(
        "[archived task state]",
    )
    assert placeholder.index("END OF ARCHIVED INDEX") < placeholder.index(
        "[archived task state]",
    )
    assert placeholder.index("[archived task state]") < placeholder.index(
        "CURRENT LIVE TURN",
    )
    assert placeholder.count("<system-info>") == 1
    assert placeholder.count("</system-info>") == 1
    assert "</system-info>\n\n<system-info>" not in placeholder
    assert (
        agent.state.context[0].metadata[QWENPAW_MESSAGE_TAG_KEY]
        == SCROLL_MEMORY_MESSAGE_TAG
    )

    restored = make_manager(store, session_id="s1")
    try:
        restored.load_state(mgr.to_dict())
        assert restored.describe_summary() == summary
    finally:
        restored.close()


async def test_summary_prompt_uses_agent_config_language(
    store: HistoryStore,
):
    old = [user("修复模型发现"), assistant("DashScope 已通过")]
    current = user("继续")
    chinese_summary = _VALID_CONTINUATION_SUMMARY.replace(
        "Fix provider discovery.",
        "修复模型自动发现。",
    )
    mgr = make_manager(store)
    agent = FakeAgent([*old, current], tokens=[900, 300])
    agent.model = PlainSummaryModel([900, 300], [chinese_summary])
    agent.context_config = _RealisticScrollConfig()
    agent._agent_config = SimpleNamespace(language="zh")
    agent._split_return = (old, [current])

    await mgr.compress(agent)

    call = agent.model.summary_calls[0]
    assert "使用中文填写自然语言内容" in call["messages"][0].get_text_content()
    prompt = call["messages"][1].get_text_content()
    assert "生成第一份 continuation summary" in prompt
    assert "所有自然语言内容均使用中文" in prompt


def test_summary_input_prioritizes_all_user_facts_over_tool_noise(
    store: HistoryStore,
):
    """Middle user facts must survive a tight summary-input budget."""
    mgr = make_manager(store)
    messages = []
    for index in range(20):
        messages.extend(
            [
                assistant("noise-before-" + "x" * 4000),
                user(f"CRITICAL-MEMO-{index:02d}: value-{index:02d}"),
                _completed_tool_turn(f"tool-{index}", padding=4000),
            ],
        )

    rendered = mgr._summary_archived_context(messages, max_chars=5000)

    for index in range(20):
        assert f"CRITICAL-MEMO-{index:02d}" in rendered
    assert len(rendered) <= 5000


def test_summary_input_keeps_tool_outcome_budget(store: HistoryStore):
    """User priority must not starve every tool-result preview."""
    mgr = make_manager(store)
    messages = [
        user("fix the provider timeout"),
        *[assistant("analysis-" + "x" * 3000) for _ in range(10)],
        assistant_with_tool("failure", "ERR-7731" + "z" * 3000),
    ]

    rendered = mgr._summary_archived_context(messages, max_chars=3000)

    assert "fix the provider timeout" in rendered
    assert "ERR-7731" in rendered
    assert len(rendered) <= 3000


def test_summary_reads_prefolded_tool_result_from_exact_durable_seq(
    store: HistoryStore,
):
    """Pre-fold stubs must not replace original summary evidence."""
    folded = assistant_with_tool(
        "folded-call",
        "ORIGINAL-OUTCOME-7731 " + "x" * 1000,
    )
    unrelated = LogEntry(
        kind="tool_result",
        role="assistant",
        name="grep",
        content="FOREIGN-SESSION-CONTENT",
        tool_call_id="foreign-call",
    )
    mgr = make_manager(store)
    agent = FakeAgent([folded])
    mgr._persist_new(agent)
    # Interleave an unrelated durable row to prove evidence is fetched by
    # exact seq rather than a broad global range.
    store.append(
        session_id="other-session",
        agent_id="other-agent",
        entry=unrelated,
        dedup_key="foreign-call",
    )
    folded.content[2].output = [
        TextBlock(
            type="text",
            text=(
                "[scroll folded] old tool result content cleared; recover "
                "with recall_history"
            ),
        ),
    ]

    rendered = mgr._summary_archived_context([folded], max_chars=2000)

    assert "ORIGINAL-OUTCOME-7731" in rendered
    assert "[scroll folded]" not in rendered
    assert "FOREIGN-SESSION-CONTENT" not in rendered


async def test_summary_fitting_loads_folded_results_only_once(
    store: HistoryStore,
    monkeypatch: pytest.MonkeyPatch,
):
    folded = assistant_with_tool(
        "folded-call",
        "ORIGINAL-OUTCOME-7731 " + "x" * 1000,
    )
    noisy_messages = [
        assistant(f"analysis-{index} " + "y" * 10_000) for index in range(5)
    ]
    mgr = make_manager(store)
    middle = [folded, *noisy_messages]
    agent = FakeAgent(middle)
    agent.model = PlainSummaryModel(
        [900, 300],
        [_VALID_CONTINUATION_SUMMARY],
        context_size=800,
    )
    mgr._persist_new(agent)
    folded.content[2].output = [
        TextBlock(
            type="text",
            text=(
                "[scroll folded] old tool result content cleared; recover "
                "with recall_history"
            ),
        ),
    ]
    original = store.contents_by_seqs
    reads = 0

    def counted_read(seqs):
        nonlocal reads
        reads += 1
        return original(seqs)

    monkeypatch.setattr(store, "contents_by_seqs", counted_read)

    await mgr._update_continuation_summary(agent, middle)

    assert reads == 1
    assert len(agent.model.summary_input_tokens) > 3
    assert len(agent.model.summary_calls) == 1
    prompt = agent.model.summary_calls[0]["messages"][1].get_text_content()
    assert "ORIGINAL-OUTCOME-7731" in prompt


async def test_summary_retry_shares_configured_budget(
    store: HistoryStore,
    monkeypatch: pytest.MonkeyPatch,
):
    old = [user("fix discovery"), assistant("DashScope passes")]
    mgr = make_manager(store, summary_timeout_seconds=180)
    agent = FakeAgent(old)
    agent.model = PlainSummaryModel([900, 300], [_VALID_CONTINUATION_SUMMARY])
    mgr._persist_new(agent)
    now = 100.0
    timeouts = []
    original = mgr._validated_summary_attempt

    async def slow_first_attempt(*args, **kwargs):
        nonlocal now
        timeouts.append(kwargs["timeout"])
        if len(timeouts) == 1:
            # A slow reasoning model exceeds the former 60s budget before
            # producing a candidate that needs a quality repair.
            now += 75
            raise scroll_manager_module._SummaryCandidateError(
                "missing headings",
            )
        return await original(*args, **kwargs)

    monkeypatch.setattr(
        scroll_manager_module,
        "time",
        SimpleNamespace(monotonic=lambda: now),
    )
    monkeypatch.setattr(mgr, "_validated_summary_attempt", slow_first_attempt)

    await mgr._update_continuation_summary(agent, old)

    assert timeouts == pytest.approx([180, 105])
    assert mgr._summary_update_failed is False
    assert mgr._continuation_summary is not None
    assert mgr.last_compress["summary_retries"] == 1


async def test_summary_timeout_covers_prompt_fitting(
    store: HistoryStore,
    monkeypatch: pytest.MonkeyPatch,
):
    old = [user("fix discovery")]
    mgr = make_manager(store)
    agent = FakeAgent(old)
    agent.model = PlainSummaryModel(
        [900, 300],
        [_VALID_CONTINUATION_SUMMARY],
    )
    mgr._persist_new(agent)

    async def hanging_fit(*args, **kwargs):
        del args, kwargs
        await asyncio.Event().wait()

    monkeypatch.setattr(mgr, "_fit_summary_prompt", hanging_fit)
    monkeypatch.setattr(
        mgr,
        "_summary_timeout_seconds",
        0.01,
    )

    await mgr._update_continuation_summary(agent, old)

    assert agent.model.summary_calls == []
    assert mgr._summary_update_failed is True


async def test_summary_timeout_survives_agentscope_stream_conversion():
    mgr = object.__new__(ScrollContextManager)
    agent = SimpleNamespace(model=CancelConvertingSummaryModel())

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(
            mgr._generate_plain_summary(
                agent,
                "summarize",
                max_tokens=256,
            ),
            timeout=0.05,
        )


async def test_non_stream_interrupted_summary_propagates_cancellation():
    mgr = object.__new__(ScrollContextManager)
    agent = SimpleNamespace(model=InterruptedSummaryModel(1000))

    with pytest.raises(asyncio.CancelledError):
        await mgr._generate_plain_summary(
            agent,
            "summarize",
            max_tokens=256,
        )


def test_summary_input_includes_timezone_safe_message_times(
    store: HistoryStore,
):
    mgr = make_manager(store)
    aware = Msg(
        name="u",
        role="user",
        content=[TextBlock(type="text", text="aware timestamp")],
        created_at="2026-07-22T10:30:45-07:00",
    )
    naive = Msg(
        name="u",
        role="user",
        content=[TextBlock(type="text", text="naive timestamp")],
        created_at="2026-07-22T10:31:46.123456",
    )
    malformed = Msg(
        name="u",
        role="user",
        content=[TextBlock(type="text", text="malformed timestamp")],
        created_at="not-a-time",
    )

    rendered = mgr._summary_archived_context(
        [aware, naive, malformed],
        max_chars=5000,
    )

    assert "created_at=2026-07-22T17:30:45Z" in rendered
    assert "created_at=2026-07-22T10:31:46 timezone=unspecified" in rendered
    assert rendered.count("created_at=") == 2


def test_summary_record_fitting_never_exceeds_tiny_budget(
    store: HistoryStore,
):
    """Even pathological record counts must respect the hard input bound."""
    mgr = make_manager(store)
    records = [(index, f"record-{index}") for index in range(100)]

    selected = mgr._fit_summary_records(records, 17)
    rendered = "\n".join(text for _, text in selected)

    assert len(rendered) <= 17
    assert selected[0][0] == 0
    assert selected[-1][0] == 99


async def test_invalid_summary_update_preserves_previous_and_marks_stale(
    store: HistoryStore,
):
    old = [user("fix discovery"), assistant("DashScope passes")]
    current = user("continue")
    ctx = [*old, current]
    mgr = make_manager(store)
    agent = FakeAgent(ctx)
    agent.model = PlainSummaryModel(
        [900, 300, 900, 300],
        [
            _VALID_CONTINUATION_SUMMARY,
            "not valid markdown",
            "still not valid markdown",
        ],
    )
    agent.context_config = _RealisticScrollConfig()
    agent._split_return = (old, [current])
    await mgr.compress(agent)
    first = mgr.describe_summary()

    finished = assistant("OpenAI is still pending")
    next_request = user("continue again")
    ctx2 = [*agent.state.context, finished, next_request]
    agent.state.context = ctx2
    agent._split_return = (ctx2[:-1], [next_request])
    await mgr.compress(agent)

    assert mgr.describe_summary() == first
    placeholder = agent.state.context[0].get_text_content()
    assert "Summary status: stale" in placeholder
    assert "Fix provider discovery." in placeholder
    assert len(agent.model.summary_calls) == 3
    assert mgr.last_compress["summary_retries"] == 1
    update_prompt = agent.model.summary_calls[1]["messages"][1]
    assert "Update the previous continuation summary" in (
        update_prompt.get_text_content()
    )


async def test_summary_timeout_preserves_valid_previous_without_retry(
    store: HistoryStore,
    monkeypatch: pytest.MonkeyPatch,
):
    old = [user("fix discovery"), assistant("DashScope passes")]
    current = user("continue")
    mgr = make_manager(store)
    agent = FakeAgent([*old, current], tokens=[900, 300])
    agent.model = PlainSummaryModel(
        [900, 300],
        [_VALID_CONTINUATION_SUMMARY],
    )
    agent.context_config = _RealisticScrollConfig()
    agent._split_return = (old, [current])
    await mgr.compress(agent)
    previous = mgr.describe_summary()

    hanging = HangingSummaryModel([900, 300])
    agent.model = hanging
    finished = assistant("OpenAI is still pending")
    next_request = user("continue again")
    context = [*agent.state.context, finished, next_request]
    agent.state.context = context
    agent._split_return = (context[:-1], [next_request])
    # The end-to-end timeout also covers SQLite offloads and prompt fitting.
    # Leave enough headroom for those stages on slower Windows CI runners so
    # this test deterministically reaches the intentionally hanging model.
    monkeypatch.setattr(
        mgr,
        "_summary_timeout_seconds",
        1.0,
    )

    await mgr.compress(agent)

    assert hanging.summary_calls == 1
    assert mgr.describe_summary() == previous
    assert "Summary status: stale" in agent.state.context[0].get_text_content()


async def test_summary_provider_failure_preserves_previous_without_retry(
    store: HistoryStore,
):
    old = [user("fix discovery"), assistant("DashScope passes")]
    current = user("continue")
    mgr = make_manager(store)
    agent = FakeAgent([*old, current], tokens=[900, 300])
    agent.model = PlainSummaryModel(
        [900, 300],
        [_VALID_CONTINUATION_SUMMARY],
    )
    agent.context_config = _RealisticScrollConfig()
    agent._split_return = (old, [current])
    await mgr.compress(agent)
    previous = mgr.describe_summary()

    failing = FailingSummaryModel([900, 300])
    agent.model = failing
    finished = assistant("OpenAI is still pending")
    next_request = user("continue again")
    context = [*agent.state.context, finished, next_request]
    agent.state.context = context
    agent._split_return = (context[:-1], [next_request])

    await mgr.compress(agent)

    assert failing.summary_calls == 1
    assert mgr.describe_summary() == previous
    assert "summary_retries" not in mgr.last_compress
    assert "Summary status: stale" in agent.state.context[0].get_text_content()


async def test_expired_summary_coverage_rebuilds_from_new_evidence(
    store: HistoryStore,
):
    old = [user("fix discovery"), assistant("DashScope passes")]
    for msg in old:
        msg.created_at = "2000-01-01T00:00:00+00:00"
    current = user("continue")
    mgr = make_manager(store)
    agent = FakeAgent([*old, current], tokens=[900, 300, 900, 300])
    agent.model = PlainSummaryModel(
        [900, 300, 900, 300],
        [_VALID_CONTINUATION_SUMMARY, _VALID_CONTINUATION_SUMMARY],
    )
    agent.context_config = _RealisticScrollConfig()
    agent._split_return = (old, [current])
    await mgr.compress(agent)
    expired_range = mgr._continuation_summary.covered_seq

    assert store.purge(before="2001-01-01T00:00:00+00:00") == 2
    assert store.existing_seqs(set(expired_range)) != set(expired_range)

    finished = assistant("OpenAI is still pending")
    next_request = user("continue again")
    context = [*agent.state.context, finished, next_request]
    agent.state.context = context
    agent._split_return = (context[:-1], [next_request])

    await mgr.compress(agent)

    rebuilt = mgr._continuation_summary
    assert rebuilt is not None
    assert rebuilt.covered_seq[0] > expired_range[0]
    assert not mgr._summary_update_failed
    prompt = agent.model.summary_calls[1]["messages"][1].get_text_content()
    assert "Create the first continuation summary" in prompt
    assert "Update the previous continuation summary" not in prompt


async def test_invalid_summary_is_retried_once_with_quality_feedback(
    store: HistoryStore,
):
    old = [user("fix discovery"), assistant("DashScope passes")]
    current = user("continue")
    mgr = make_manager(store)
    agent = FakeAgent([*old, current], tokens=[900, 300])
    agent.model = PlainSummaryModel(
        [900, 300],
        ["not valid markdown", _VALID_CONTINUATION_SUMMARY],
    )
    agent.context_config = _RealisticScrollConfig()
    agent._split_return = (old, [current])

    await mgr.compress(agent)

    assert len(agent.model.summary_calls) == 2
    retry_prompt = agent.model.summary_calls[1]["messages"][1]
    assert "failed local validation" in retry_prompt.get_text_content()
    assert mgr.last_compress["summary_retries"] == 1
    assert "Fix provider discovery." in mgr.describe_summary()


async def test_summary_evidence_respects_model_token_budget(
    store: HistoryStore,
):
    old = [user("需要记住：" + "部署约束。" * 10_000)]
    current = user("继续")
    mgr = make_manager(store)
    agent = FakeAgent([*old, current], tokens=[7000, 2000])
    agent.model = PlainSummaryModel(
        [7000, 2000],
        [_VALID_CONTINUATION_SUMMARY],
        context_size=8000,
    )
    agent.context_config = _RealisticScrollConfig()
    agent._split_return = (old, [current])

    await mgr.compress(agent)

    output_tokens = 2000
    safety_tokens = 160
    assert agent.model.summary_input_tokens
    assert agent.model.summary_input_tokens[-1] <= (
        agent.model.context_size - output_tokens - safety_tokens
    )
    prompt = agent.model.summary_calls[0]["messages"][1].get_text_content()
    assert len(prompt) < len(old[0].get_text_content())


@pytest.mark.parametrize("after_trim", [730, 790])
async def test_pretrim_avoids_eviction_at_or_below_trigger(
    store: HistoryStore,
    after_trim: int,
):
    """Batch pre-trim folds every eligible result and recounts once."""
    history = _completed_tool_history(7)
    current = user("current request")
    ctx = [*history, current]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=[900, after_trim])
    agent.context_config = _RealisticScrollConfig()
    agent._split_return = (history, [current])

    await mgr.compress(agent)

    tool_turns = history[1::2]
    for turn in tool_turns[:2]:
        assert turn.content[2].output[0].text.startswith("[scroll folded]")
    for index, turn in enumerate(tool_turns[2:], start=2):
        assert (
            turn.content[2].output[0].text.startswith(f"RESULT-tool-{index}")
        )
    durable = store._conn.execute(
        "SELECT content FROM conversation_history "
        "WHERE kind='tool_result' AND tool_call_id='tool-0'",
    ).fetchone()
    assert durable["content"].startswith("RESULT-tool-0")
    assert "[scroll folded]" not in durable["content"]
    assert agent.state.context == ctx
    assert mgr._index.is_empty
    assert mgr.last_compress == {
        "evicted": 0,
        "pre_folded": 2,
        "live_folded": 0,
        "active_folded": 0,
        "active_thinking_folded": 0,
        "folded": 2,
    }
    assert agent.model.calls == 2


async def test_exactly_at_trigger_does_not_evict_without_fold_candidates(
    store: HistoryStore,
):
    old = [user("old request"), assistant("old response")]
    current = user("current request")
    context = [*old, current]
    mgr = make_manager(store)
    agent = FakeAgent(context, tokens=800)
    agent.context_config = _RealisticScrollConfig()
    agent._split_return = (old, [current])

    await mgr.compress(agent)

    assert agent.state.context == context
    assert mgr._index.is_empty
    assert mgr.last_compress["evicted"] == 0
    assert agent.model.calls == 1


async def test_pretrim_insufficient_then_continues_to_eviction(
    store: HistoryStore,
):
    """Pre-trimming is a first stage, not a replacement for eviction."""
    history = _completed_tool_history(7)
    current = user("current request")
    ctx = [*history, current]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=[900, 810, 300])
    agent.context_config = _RealisticScrollConfig()
    agent._split_return = (history, [current])

    await mgr.compress(agent)

    tool_turns = history[1::2]
    assert all(
        turn.content[2].output[0].text.startswith("[scroll folded]")
        for turn in tool_turns[:2]
    )
    assert all(
        turn.content[2].output[0].text.startswith("RESULT-")
        for turn in tool_turns[2:]
    )
    assert not mgr._index.is_empty
    assert agent.state.context[-1].id == current.id
    assert mgr.last_compress == {
        "evicted": len(history),
        "pre_folded": 2,
        "live_folded": 0,
        "active_folded": 0,
        "active_thinking_folded": 0,
        "folded": 2,
    }
    assert agent.model.calls == 3


async def test_manual_compact_skips_pretrim_and_performs_eviction(
    store: HistoryStore,
):
    """The explicit /compact command requests archival, not a light trim."""

    class _ManualConfig:
        trigger_ratio = 1e-6
        reserve_ratio = 0.1

    older = _completed_tool_turn("old")
    newest = _completed_tool_turn("new")
    current = user("current request")
    ctx = [user("old"), older, user("newer"), newest, current]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=[900, 300])
    agent.context_config = _RealisticScrollConfig()
    agent._split_return = (ctx[:4], ctx[4:])

    await mgr.compress(agent, _ManualConfig())

    assert older.content[2].output[0].text.startswith("RESULT-old")
    assert mgr.last_compress["pre_folded"] == 0
    assert mgr.last_compress["evicted"] == 4
    assert agent.state.context[-1].id == current.id


@pytest.mark.parametrize(
    (f"compress_stats", f"tokens", f"expected"),
    [
        ({f"evicted": 1, f"folded": 0}, [900, 300], True),
        ({f"evicted": 0, f"folded": 1}, [900, 300], True),
        ({f"evicted": 0, f"folded": 0}, [900, 300], False),
        ({f"evicted": 1, f"folded": 0}, [200, 200], False),
        ({f"evicted": 0, f"folded": 1}, [200, 200], False),
        ({f"evicted": 1, f"folded": 0}, [200, 300], False),
        ({f"evicted": 1, f"folded": 0}, [900, 801], False),
        ({f"evicted": 1, f"folded": 0}, [900, 800], True),
    ],
)
async def test_overflow_recovery_forces_compaction_and_reports_change(
    store: HistoryStore,
    compress_stats: dict[str, int],
    tokens: list[int],
    expected: bool,
):
    """Recovery requires actual token reduction and restored headroom."""
    mgr = make_manager(store)
    agent = FakeAgent([user(f"current")], tokens=tokens)
    agent.context_config = _CopyableScrollConfig()

    async def fake_compress(actual_agent, context_config):
        assert actual_agent is agent
        mgr.last_compress.update(compress_stats)

    mgr.compress = AsyncMock(side_effect=fake_compress)

    assert isinstance(mgr, ContextManager)
    assert await mgr.recover_from_context_overflow(agent) is expected
    mgr.compress.assert_awaited_once()
    forced_config = mgr.compress.await_args.args[1]
    assert forced_config.trigger_ratio == pytest.approx(1e-6)
    assert forced_config.reserve_ratio == pytest.approx(0.1)
    assert agent.context_config.trigger_ratio == pytest.approx(0.8)


@pytest.mark.parametrize(
    ("before", "remaining"),
    [(600, 400), (900, 200)],
)
async def test_overflow_recovery_preserves_conservative_token_baseline(
    store: HistoryStore,
    before: int,
    remaining: int,
):
    mgr = make_manager(store)
    agent = FakeAgent([user("current")], tokens=[before, 200, 200])
    agent.context_config = _CopyableScrollConfig()

    async def fake_compress(actual_agent, context_config):
        mgr.last_compress["folded"] = 1

    mgr.compress = AsyncMock(side_effect=fake_compress)
    assert await mgr.recover_from_context_overflow(agent)
    # Trigger = 800: a 600-token estimate needs a 200-token correction;
    # a 900-token estimate needs none. Check both sides of the max formula.
    assert await mgr._live_tokens(agent) == remaining


@pytest.mark.parametrize(
    ("model_key", "context_size", "expected"),
    [
        ("provider:model", 1000, 850),
        ("provider:other-model", 1000, 650),
        ("provider:model", 2000, 650),
    ],
)
async def test_overflow_margin_survives_session_restore_for_same_model(
    store: HistoryStore,
    model_key: str,
    context_size: int,
    expected: int,
):
    mgr = make_manager(store)
    agent = FakeAgent([user("current")], tokens=[600, 200])
    agent.model.model_key = "provider:model"
    agent.context_config = _CopyableScrollConfig()

    async def fake_compress(actual_agent, context_config):
        mgr.last_compress["folded"] = 1

    mgr.compress = AsyncMock(side_effect=fake_compress)
    assert await mgr.recover_from_context_overflow(agent)
    checkpoint = json.loads(json.dumps(mgr.to_dict()))

    restored = make_manager(store)
    restored.load_state(checkpoint)
    rebuilt_agent = FakeAgent([user("next request")], tokens=650)
    rebuilt_agent.model.model_key = model_key
    rebuilt_agent.model.context_size = context_size
    assert await restored._live_tokens(rebuilt_agent) == expected


async def test_fold_not_triggered_between_reserve_and_trigger(
    store: HistoryStore,
):
    """With REALISTIC ratios (trigger 0.8, reserve 0.1), an active turn that
    exceeds the reserve but leaves most of the window free must NOT be
    folded — the fold is a last resort gated on the compression trigger,
    not on the soft reserve target. (Pre-fix, a 25k active turn in a 200k
    window was stubbed on every compress round of an ordinary long chat.)"""

    class _RealisticConfig:
        trigger_ratio = 0.8  # trigger at 800 of the 1000-token window
        reserve_ratio = 0.1  # reserve target 100

    old_u = user("older question")
    old_a = assistant("older reply", headline="OLD")
    # Deliberately exceed the former fixed 3 KB threshold. Once eviction has
    # relieved the pressure, size alone must not fold these live results.
    turn = _multi_tool_turn(padding=5000)
    ctx = [old_u, old_a, user("/heartbeat"), turn]
    mgr = make_manager(store)
    # 900 at the trigger check; 300 after eviction — over the reserve (100)
    # but far under the trigger (800).
    agent = FakeAgent(ctx, tokens=[900, 300])
    agent.context_config = _RealisticConfig()
    agent._split_return = (ctx[:2], ctx[2:])
    await mgr.compress(agent)

    rendered = mgr._index.render()
    assert "OLD" in rendered  # normal eviction happened
    # ... but every tool result of the active turn stays verbatim.
    for block in turn.content:
        if getattr(block, "type", None) == "tool_result":
            assert block.output[0].text.startswith("RESULT-")
    assert mgr.last_compress["pre_folded"] == 0


async def test_compress_replaces_old_preview_with_tool_call_pointer(
    store: HistoryStore,
):
    text = "\n".join(f"line {idx}: {'x' * 40}" for idx in range(100))
    preview, metadata = truncate_text_output(
        text,
        start_line=50,
        total_lines=149,
        max_bytes=500,
        file_path="/tmp/full-tool-result.txt",
    )
    turn = assistant_with_tool("call-1", preview)
    turn.content[2].metadata.update(metadata)
    turn.content.extend(
        [
            ToolCallBlock(
                type="tool_call",
                id="call-2",
                name="grep",
                input="{}",
            ),
            ToolResultBlock(
                type="tool_result",
                id="call-2",
                name="grep",
                output=[TextBlock(type="text", text="newest result")],
            ),
        ],
    )
    recent = _completed_tool_history(5, padding=0)
    current = user("current request")
    ctx = [user("inspect old output"), turn, *recent, current]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=[600, 50])
    agent._split_return = (ctx[:-1], [current])

    await mgr.compress(agent)

    compacted = turn.content[2].output[0].text
    assert compacted.startswith("[scroll folded]")
    assert 'recall_history(op="recall_tool"' in compacted
    assert "call-1" in compacted
    assert "read_file" not in compacted
    assert "/tmp/full-tool-result.txt" not in compacted
    assert "covers the next 120 bytes" not in compacted
    assert turn.content[-1].output[0].text == "newest result"
    assert mgr.last_compress["folded"] == 1


async def test_pressure_fold_preserves_complete_active_turn(
    store: HistoryStore,
):
    """Normal pressure never folds results from the complete active turn."""
    turn = _multi_tool_turn(padding=500)
    ctx = [user("/heartbeat"), turn]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=600)  # > trigger (100): sustained pressure
    agent._split_return = (ctx, [])  # split would evict everything
    await mgr.compress(agent)

    # Same live objects — no rebuild happened (nothing was evicted).
    assert agent.state.context == ctx
    assert agent.state.context[-1] is turn

    def out_text(i: int) -> str:
        block = turn.content[3 * i + 2]
        return block.output[0].text

    for index in range(3):
        assert out_text(index) == f"RESULT-{index}" + "x" * 500
    # The durable rows still hold the FULL outputs (persisted before fold).
    for i in range(3):
        row = store._conn.execute(
            "SELECT content FROM conversation_history "
            f"WHERE kind='tool_result' AND tool_call_id='c{i}'",
        ).fetchone()
        assert row["content"] == f"RESULT-{i}" + "x" * 500

    assert mgr.last_compress["folded"] == 0
    assert mgr.last_compress["live_folded"] == 0
    assert mgr.last_compress["active_folded"] == 0

    # Idempotent: a second round still preserves the active results.
    await mgr.compress(agent)
    assert out_text(0).startswith("RESULT-0")
    assert out_text(2) == "RESULT-2" + "x" * 500
    assert mgr.last_compress["folded"] == 0


async def test_parallel_unconsumed_active_results_remain_visible(
    store: HistoryStore,
):
    """Parallel results preceding no later model block are all unread."""
    turn = Msg(
        name="a",
        role="assistant",
        content=[
            ToolCallBlock(type="tool_call", id="p1", name="grep", input="{}"),
            ToolCallBlock(type="tool_call", id="p2", name="grep", input="{}"),
            ToolResultBlock(
                type="tool_result",
                id="p1",
                name="grep",
                output=[TextBlock(type="text", text="FIRST" + "x" * 5000)],
            ),
            ToolResultBlock(
                type="tool_result",
                id="p2",
                name="grep",
                output=[TextBlock(type="text", text="SECOND" + "x" * 5000)],
            ),
        ],
    )
    ctx = [user("run both searches"), turn]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=600)
    agent._split_return = (ctx, [])

    await mgr.compress(agent)

    assert turn.content[2].output[0].text.startswith("FIRST")
    assert turn.content[3].output[0].text.startswith("SECOND")
    assert mgr.last_compress["live_folded"] == 0


async def test_hard_limit_folds_seen_old_active_results(
    store: HistoryStore,
):
    """Hard-limit recovery folds only acknowledged active-turn results."""
    turn = _multi_tool_turn(n=7, padding=5000)
    ctx = [user("run the long tool workflow"), turn]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=[980, 900])
    agent._split_return = (ctx, [])
    mgr.acknowledge_model_input_tool_results({f"c{i}" for i in range(7)})

    await mgr.compress(agent)

    assert turn.content[2].output[0].text.startswith("[scroll folded]")
    assert turn.content[5].output[0].text.startswith("[scroll folded]")
    for index in range(2, 7):
        assert (
            turn.content[3 * index + 2]
            .output[0]
            .text.startswith(
                f"RESULT-{index}",
            )
        )
    durable = store._conn.execute(
        "SELECT content FROM conversation_history "
        "WHERE kind='tool_result' AND tool_call_id='c0'",
    ).fetchone()
    assert durable["content"].startswith("RESULT-0")
    assert mgr.last_compress["active_folded"] == 2
    assert mgr.last_compress["live_folded"] == 0
    assert mgr.last_compress["folded"] == 2
    assert agent.model.calls == 2


async def test_pressure_folds_seen_active_thinking_request_only(
    store: HistoryStore,
):
    """Consumed reasoning leaves the wire but stays live and durable."""
    thought = ThinkingBlock(thinking="private chain " + "x" * 5000)
    turn = Msg(
        name="a",
        role="assistant",
        content=[
            thought,
            ToolCallBlock(type="tool_call", id="c1", name="grep", input="{}"),
        ],
    )
    ctx = [user("run the long workflow"), turn]
    mgr = make_manager(store)
    # Above the pressure target (500), but still below the effective hard
    # limit (950): fold early enough to leave room for the next reasoning step.
    agent = FakeAgent(ctx, tokens=[800, 100])
    agent._split_return = (ctx, [])
    mgr._persist_new(agent)
    captured = mgr.model_input_thinking_block_ids(agent)
    assert captured == {thought.id}
    mgr.acknowledge_model_input_thinking_blocks(captured)

    await mgr.compress(agent)

    assert agent.omitted_thinking_ids == {thought.id}
    assert thought.thinking.startswith("private chain ")
    assert mgr.last_compress["active_thinking_folded"] == 1
    assert mgr.last_compress["active_folded"] == 0
    assert mgr.last_compress["folded"] == 1
    durable = store._conn.execute(
        "SELECT blocks FROM conversation_history "
        "WHERE kind='model_turn' AND dedup_key = ?",
        (turn.id,),
    ).fetchone()
    stored_blocks = json.loads(durable["blocks"])
    assert stored_blocks[0]["thinking"] == thought.thinking


async def test_hard_limit_keeps_unread_active_thinking(
    store: HistoryStore,
):
    """A rejected request cannot make its reasoning eligible for omission."""
    thought = ThinkingBlock(thinking="not consumed " + "x" * 5000)
    turn = Msg(
        name="a",
        role="assistant",
        content=[thought, TextBlock(text="continue")],
    )
    ctx = [user("run it"), turn]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=980)
    agent._split_return = (ctx, [])

    with pytest.raises(ContextWindowUnfitError):
        await mgr.compress(agent)

    assert agent.omitted_thinking_ids == set()
    assert thought.thinking.startswith("not consumed ")
    assert mgr.last_compress["active_thinking_folded"] == 0


async def test_active_thinking_fold_rolls_back_when_recount_fails(
    store: HistoryStore,
):
    """A failed exact recount must not leak request-time omission state."""
    thought = ThinkingBlock(thinking="consumed reasoning " + "x" * 5000)
    ctx = [
        user("run it"),
        Msg(
            name="a",
            role="assistant",
            content=[thought, TextBlock(text="continue")],
        ),
    ]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=800)
    agent._split_return = (ctx, [])
    captured = mgr.model_input_thinking_block_ids(agent)
    mgr.acknowledge_model_input_thinking_blocks(captured)
    agent.model.count_tokens = AsyncMock(
        side_effect=[800, RuntimeError("token recount failed")],
    )

    with pytest.raises(RuntimeError, match="token recount failed"):
        await mgr.compress(agent)

    assert mgr._folded_thinking_block_ids == set()
    assert agent.omitted_thinking_ids == set()
    assert thought.thinking.startswith("consumed reasoning ")


async def test_hard_limit_keeps_unread_active_results_and_fails_closed(
    store: HistoryStore,
):
    """Unread active evidence is never shortened merely to force a fit."""
    turn = _multi_tool_turn(n=7, padding=5000)
    ctx = [user("run the long tool workflow"), turn]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=980)
    agent._split_return = (ctx, [])

    with pytest.raises(ContextWindowUnfitError):
        await mgr.compress(agent)

    for index in range(7):
        assert (
            turn.content[3 * index + 2]
            .output[0]
            .text.startswith(
                f"RESULT-{index}",
            )
        )
    assert mgr.last_compress["active_folded"] == 0
    assert agent.model.calls == 1


async def test_hard_limit_still_unfit_after_safe_active_fold(
    store: HistoryStore,
):
    """No second lossy fallback runs when acknowledged folding is
    insufficient."""
    turn = _multi_tool_turn(n=7, padding=5000)
    ctx = [user("run the long tool workflow"), turn]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=[980, 970])
    agent._split_return = (ctx, [])
    mgr.acknowledge_model_input_tool_results({f"c{i}" for i in range(7)})

    with pytest.raises(ContextWindowUnfitError) as exc:
        await mgr.compress(agent)

    assert exc.value.tokens == 970
    assert mgr.last_compress["active_folded"] == 2
    for index in range(2, 7):
        assert (
            turn.content[3 * index + 2]
            .output[0]
            .text.startswith(
                f"RESULT-{index}",
            )
        )
    assert agent.model.calls == 2


async def test_pending_tool_call_is_preserved_when_context_is_unfit(
    store: HistoryStore,
):
    pending = Msg(
        name="a",
        role="assistant",
        content=[
            ToolCallBlock(
                type="tool_call",
                id="pending",
                name="grep",
                input="{}",
            ),
        ],
    )
    ctx = [user("run it"), pending]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=960)
    agent._split_return = (ctx, [])

    with pytest.raises(ContextWindowUnfitError):
        await mgr.compress(agent)

    assert agent.state.context == ctx
    assert pending.content[0].id == "pending"


async def test_pressure_fold_does_not_replace_small_results_with_larger_stubs(
    store: HistoryStore,
):
    """Only completed results with more than 200 characters are folded."""
    at_limit = assistant_with_tool("at-limit", "x" * 200)
    above_limit = assistant_with_tool("above-limit", "x" * 201)
    recent = _completed_tool_history(5, padding=0)
    current = user("current request")
    ctx = [
        user("limit request"),
        at_limit,
        user("above request"),
        above_limit,
        *recent,
        current,
    ]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=[900, 700])
    agent.context_config = _RealisticScrollConfig()
    agent._split_return = (ctx[:-1], [current])

    await mgr.compress(agent)

    assert at_limit.content[2].output[0].text == "x" * 200
    assert above_limit.content[2].output[0].text.startswith("[scroll folded]")
    assert mgr.last_compress["folded"] == 1
    assert agent.model.calls == 2


async def test_pretrim_folds_all_eligible_results_before_single_recount(
    store: HistoryStore,
):
    """One candidate reaching the trigger cannot stop a batch early."""
    history = _completed_tool_history(8, padding=500)
    tool_turns = history[1::2]
    tool_turns[0].content[2].output[0].text = "LARGEST-" + "x" * 5000
    current = user("current request")
    ctx = [*history, current]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=[900, 750])
    agent.context_config = _RealisticScrollConfig()
    agent._split_return = (history, [current])

    await mgr.compress(agent)

    assert all(
        turn.content[2].output[0].text.startswith("[scroll folded]")
        for turn in tool_turns[:3]
    )
    assert all(
        turn.content[2].output[0].text.startswith("RESULT-")
        for turn in tool_turns[3:]
    )
    assert mgr.last_compress["folded"] == 3
    assert agent.model.calls == 2


async def test_consumed_recall_page_folds_to_next_cursor(
    store: HistoryStore,
):
    recall_turn = Msg(
        name="a",
        role="assistant",
        content=[
            ToolCallBlock(
                type="tool_call",
                id="recall-1",
                name="recall_history",
                input='{"op":"expand","lo":10,"hi":20}',
            ),
            ToolResultBlock(
                type="tool_result",
                id="recall-1",
                name="recall_history",
                output=[TextBlock(type="text", text="history\n" * 100)],
                metadata={
                    RECALL_PAGE_METADATA_KEY: {
                        "cursor": None,
                        "next_cursor": "0:660",
                        "total_rows": 1,
                        "complete": False,
                    },
                },
            ),
            ToolCallBlock(
                type="tool_call",
                id="newer-1",
                name="grep",
                input="{}",
            ),
            ToolResultBlock(
                type="tool_result",
                id="newer-1",
                name="grep",
                output=[TextBlock(type="text", text="newest result")],
            ),
        ],
    )
    recent = _completed_tool_history(5, padding=0)
    current = user("current request")
    ctx = [user("find the old decision"), recall_turn, *recent, current]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=[600, 90])
    agent._split_return = (ctx[:-1], [current])

    await mgr.compress(agent)

    output = recall_turn.content[1].output[0].text
    assert output.startswith("[scroll recall folded]")
    assert '"cursor": "0:660"' in output
    assert recall_turn.content[-1].output[0].text == "newest result"


async def test_single_message_over_hard_limit_fails_closed(
    store: HistoryStore,
):
    mgr = make_manager(store)
    agent = FakeAgent([user("oversized request")], tokens=1200)

    with pytest.raises(ContextWindowUnfitError) as exc:
        await mgr.compress(agent)

    assert exc.value.tokens == 1200
    assert exc.value.hard_limit == 950


async def test_steady_state_counts_once_and_warns_once(
    store: HistoryStore,
    caplog,
):
    """Over the trigger with nothing evictable, compactable, or foldable:
    each compress pays exactly ONE token count (the trigger check — the
    context never changed, so recounting it is waste), and the
    still-over-trigger warning fires once per overflow episode, not once
    per reasoning step."""
    import logging as _logging

    ctx = [
        user("/heartbeat"),
        assistant("step one"),
        assistant("step two"),
    ]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=600)  # > trigger (100), nothing to shrink
    agent._split_return = (ctx, [])
    with caplog.at_level(_logging.WARNING):
        await mgr.compress(agent)
        assert agent.model.calls == 1  # trigger check only
        await mgr.compress(agent)
        assert agent.model.calls == 2
    stuck = [
        r for r in caplog.records if "compression trigger" in r.getMessage()
    ]
    assert len(stuck) == 1


async def test_manual_compact_trigger_does_not_warn_below_reserve(
    store: HistoryStore,
    caplog,
):
    """A manual /compact trigger is intentionally near zero and must not be
    reported as a context overflow when the result fits the reserve target."""
    import logging as _logging

    class _ManualConfig:
        trigger_ratio = 1e-6
        reserve_ratio = 0.1

    ctx = [user("old"), assistant("old reply"), user("current")]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=[200, 80])
    agent._split_return = (ctx[:2], ctx[2:])

    with caplog.at_level(_logging.WARNING):
        await mgr.compress(agent, _ManualConfig())

    assert not any(
        "compression trigger" in record.getMessage()
        for record in caplog.records
    )


async def test_pressure_does_not_compact_index_before_tier_cap(
    store: HistoryStore,
):
    """Context pressure must not roll up index blocks before the tier cap."""
    from qwenpaw.agents.context.scroll.eviction_index import Leaf

    mgr = make_manager(store)
    for i in range(3):  # a multi-block Tier 0 from earlier evictions
        mgr._index.add_eviction(
            [Leaf(seq=i * 10 + 1, headline=f"h{i}")],
            seq_lo=i * 10,
            seq_hi=i * 10 + 9,
        )
    ctx = [user("/heartbeat"), assistant("working", headline="W")]
    mgr._persist_new(FakeAgent(ctx))
    agent = FakeAgent(ctx, tokens=600)  # > reserve: sustained pressure
    agent._split_return = (ctx, [])  # nothing evictable
    before = mgr._index.describe()
    await mgr.compress(agent)
    # All three blocks remain detailed; only the tier cap may roll them up.
    assert mgr._index.describe() == before
    assert (
        len([ln for ln in mgr._index.describe().splitlines() if "[seq" in ln])
        == 3
    )
    # The active turn is still live.
    assert agent.state.context[-1].id == ctx[-1].id


# -- un-headlined evicted spans ---------------------------------------------


async def test_unheadlined_span_keeps_recallable_no_milestone(
    store: HistoryStore,
):
    """Compaction never asks the model to invent a missing headline."""
    ctx = [
        user("old thing"),
        assistant("did old thing"),  # NO headline
        user("next question"),
        assistant("recent"),
    ]
    mgr = make_manager(store)
    agent = FakeAgent(ctx)
    agent._split_return = (ctx[:2], ctx[2:])
    await mgr.compress(agent)
    index = mgr._index.describe()
    assert "(no milestone)" in index
    assert "seq 1–2" in index
    assert mgr.last_compress["evicted"] == 2


def test_seq_by_tcid_round_trips_through_checkpoint(store: HistoryStore):
    mgr = make_manager(store)
    mgr._persist_new(FakeAgent([assistant_with_tool("call-7", "out")]))
    assert "call-7" in mgr._seq_by_tcid
    mgr2 = make_manager(store)
    mgr2.load_state(mgr.to_dict())
    assert mgr2._seq_by_tcid == mgr._seq_by_tcid


# -- degraded durability: no eviction on write failure ----------------------


async def test_compress_does_not_evict_when_persist_fails(
    store: HistoryStore,
    monkeypatch,
):
    import sqlite3

    ctx = [user("task"), assistant("step", headline="s"), assistant("more")]
    mgr = make_manager(store)
    agent = FakeAgent(ctx, tokens=200)

    def boom(*a, **k):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(store, "append", boom)
    await mgr.compress(agent)
    # Persist failed → degraded, and the context was left untouched (no
    # placeholder injected, no rows pointing at nonexistent durable data).
    assert store.degraded is True
    assert [m.id for m in agent.state.context] == [m.id for m in ctx]


def test_on_save_swallows_write_failure(store: HistoryStore, monkeypatch):
    import sqlite3

    mgr = make_manager(store)
    agent = FakeAgent([user("hi")])

    def boom(*a, **k):
        raise sqlite3.OperationalError("io error")

    monkeypatch.setattr(store, "append", boom)
    mgr.on_save(agent, None)  # must not raise
    assert store.degraded is True


def test_on_save_after_close_is_quiet_noop(store: HistoryStore):
    """Teardown race: an on_save after close is skipped quietly, not reported
    as degraded durability."""
    mgr = make_manager(store)
    agent = FakeAgent([user("hi"), assistant("there", headline="h")])
    store.close()
    assert store.closed is True

    mgr.on_save(agent, None)  # must not raise "closed database"
    # Skipped, not failed: durability stays healthy and nothing was persisted.
    assert store.degraded is False
    assert store.write_failures == 0
    assert mgr._persisted_ids == set()


def test_on_save_resets_recall_guard_for_next_real_user_turn(
    store: HistoryStore,
):
    guard = RecallLoopGuard()
    first_user = user("first request")
    agent = FakeAgent([first_user])
    mgr = make_manager(store, recall_loop_guard=guard)

    mgr.on_save(agent, None)
    payload = {"lo": 1, "hi": 3}
    generation, notice = guard.claim("expand", payload)
    assert generation is not None
    assert notice is None
    guard.finish("expand", payload, generation, block=True)
    assert guard.is_blocked("expand", payload) is True

    second_user = user("second request")
    agent.state.context.append(second_user)
    mgr.on_save(agent, None)

    assert guard.turn_id == second_user.id
    assert guard.is_blocked("expand", payload) is False


# -- optional dialog offload (offload_dialog opt-in) ------------------------


class _RecordingOffloader:
    def __init__(self) -> None:
        self.calls: list = []

    async def offload_context(self, session_id, msgs):
        self.calls.append((session_id, [m.id for m in msgs]))
        return "dialog/2026-06-19.jsonl"


def _compactable(store, **kw):
    ctx = [
        user("task"),
        assistant("step", headline="did-step"),
        user("next question"),
        assistant("recent"),
    ]
    mgr = make_manager(store, **kw)
    agent = FakeAgent(ctx, tokens=200)
    agent._split_return = (
        ctx[:2],
        ctx[2:],
    )  # evict [step]; keep task + [next, recent]
    return mgr, agent, ctx


async def test_compress_offloads_evicted_middle_when_configured(store):
    off = _RecordingOffloader()
    mgr, agent, ctx = _compactable(store, offloader=off)
    await mgr.compress(agent)
    assert len(off.calls) == 1
    session_id, ids = off.calls[0]
    assert session_id == "s1"
    assert ids == [ctx[0].id, ctx[1].id]  # exactly the evicted middle


async def test_compress_does_not_offload_without_offloader(store):
    mgr, agent, _ = _compactable(store)  # no offloader wired
    await mgr.compress(agent)  # must work + write nothing to dialog
    assert "memory" in [m.name for m in agent.state.context]


async def test_offload_failure_does_not_abort_eviction(store):
    class _Boom:
        async def offload_context(self, session_id, msgs):
            raise OSError("disk full")

    mgr, agent, _ = _compactable(store, offloader=_Boom())
    await mgr.compress(agent)  # best-effort archive: swallow + keep evicting
    assert "did-step" in mgr._index.render()
    assert "memory" in [m.name for m in agent.state.context]


# -- retention ---------------------------------------------------------------


def test_purge_old_zero_keeps_everything(store: HistoryStore):
    mgr = make_manager(store)
    store.append(
        session_id="s1",
        dedup_key="m1",
        entry=LogEntry(
            kind="model_turn",
            content="x",
            created_at="2000-01-01T00:00:00+00:00",
        ),
    )
    assert mgr.purge_old(0) == 0
    assert store.count("s1") == 1


def test_purge_old_drops_rows_past_window(store: HistoryStore):
    mgr = make_manager(store)
    store.append(
        session_id="s1",
        dedup_key="m1",
        entry=LogEntry(
            kind="model_turn",
            content="ancient",
            created_at="2000-01-01T00:00:00+00:00",
        ),
    )
    assert mgr.purge_old(1) == 1
    assert store.count("s1") == 0


def test_serialize_persists_runtime_tag():
    """The qwenpaw_tag survives into the durable row's metadata, so the
    recall layer's SQL floor can tell continuation stubs from requests."""
    from qwenpaw.agents.context.scroll.serialize import msg_to_entries

    (entry,) = msg_to_entries(continuation_stub())
    assert entry.metadata == {
        QWENPAW_MESSAGE_TAG_KEY: LOOP_CONTINUATION_MESSAGE_TAG,
    }
    (plain,) = msg_to_entries(user("hello"))
    assert not plain.metadata


def test_serialize_persists_tool_call_extras():
    """The exact Scroll archive retains provider tool-call protocol data."""
    from qwenpaw.agents.context.scroll.serialize import msg_to_entries

    msg = assistant_with_tool("call-signed")
    _persist_signature(msg, "call-signed")

    model_turn = next(
        entry for entry in msg_to_entries(msg) if entry.kind == "model_turn"
    )
    assert model_turn.metadata[TOOL_CALL_EXTRAS_METADATA_KEY] == {
        "call-signed": {
            "provider_id": "example",
            "extra_content": {"thought_signature": "signature-abc"},
        },
    }


def test_serialize_captures_tool_input():
    """A tool call's arguments land in the ``tool_input`` column (it used to be
    dropped — only ``blocks`` carried them — so ``recall_tool`` returned None).
    """
    from qwenpaw.agents.context.scroll.serialize import msg_to_entries

    msg = Msg(
        name="a",
        role="assistant",
        content=[
            TextBlock(type="text", text="reading a file"),
            ToolCallBlock(
                type="tool_call",
                id="call-1",
                name="read_file",
                input='{"file_path": "PROFILE.md"}',
            ),
        ],
    )
    entries = msg_to_entries(msg)
    turn = next(e for e in entries if e.kind == "model_turn")
    assert turn.name == "read_file"
    assert turn.tool_call_id == "call-1"
    assert turn.tool_input == '{"file_path": "PROFILE.md"}'


def test_tool_input_round_trips_to_db(store: HistoryStore):
    """End-to-end: the persisted row's ``tool_input`` column is populated."""
    from qwenpaw.agents.context.scroll.serialize import msg_to_entries

    msg = Msg(
        name="a",
        role="assistant",
        content=[
            ToolCallBlock(
                type="tool_call",
                id="call-9",
                name="grep",
                input='{"pattern": "x"}',
            ),
        ],
    )
    (turn,) = msg_to_entries(msg)
    store.append(session_id="s1", dedup_key="m1", entry=turn)
    row = store._conn.execute(
        "SELECT tool_input FROM conversation_history "
        "WHERE tool_call_id='call-9'",
    ).fetchone()
    assert row["tool_input"] == '{"pattern": "x"}'


def test_empty_restore_discards_previous_scroll_state(store):
    """Reset removes live state while keeping the append-only archive."""
    manager = make_manager(store)
    manager._persist_new(FakeAgent([user("keep archived")]))
    assert manager.to_dict() != make_manager(store).to_dict()
    manager._index.add_eviction(
        [Leaf(seq=1, headline="old")],
        seq_lo=1,
        seq_hi=1,
    )
    manager._continuation_summary = ContinuationSummary(
        covered_seq=(1, 1),
        active_task="old",
        status="in_progress",
    )
    count = store.count("s1")
    manager.load_state({})
    assert manager.to_dict() == make_manager(store).to_dict()
    assert store.count("s1") == count
