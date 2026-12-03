# -*- coding: utf-8 -*-
# pylint: disable=redefined-outer-name,protected-access
"""Tests for DoomLoopGate reset behaviour."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from qwenpaw.config.config import DoomLoopStageConfig
from qwenpaw.loop.catalog import get_gate_catalog
from qwenpaw.loop.gates.base import StopAction
from qwenpaw.loop.gates.doom_loop import DoomLoopGate


def _stage(after, action="stop", prompt="stop"):
    return DoomLoopStageConfig(
        after=after,
        action=action,
        prompt=prompt,
    )


def test_catalog_create_passes_validated_stage_objects():
    """Catalog factory must hand DoomLoopStageConfig objects to the gate,
    preserving the gate's object-based contract (no dict representation)."""
    gate = get_gate_catalog().create("doom_loop", {})
    assert isinstance(gate, DoomLoopGate)
    assert len(gate._stages) == 2
    for stage in gate._stages:
        assert isinstance(stage, DoomLoopStageConfig)
    # Sorted by .after ascending (catalog default: 3 then 4).
    assert [s.after for s in gate._stages] == [3, 4]


@pytest.mark.asyncio
async def test_catalog_stop_stage_uses_stage_prompt():
    """Catalog-constructed gate drives stop with stage prompt."""
    gate = get_gate_catalog().create("doom_loop", {})
    gate.activate(None)
    gate._ensure_state()

    stop_stage = next(s for s in gate._stages if s.action == "stop")

    # First window of repeated calls triggers the warning stage
    # (consecutive_hits is seeded with window_size on first detection).
    for _ in range(gate._window_size):
        gate.record("tool_a", "hash1")
    warning = await gate.check({"iteration": 0})
    assert warning.action == StopAction.INTERRUPT_AND_CONTINUE

    # Second window escalates to the stop stage (consecutive_hits += 1).
    for _ in range(gate._window_size):
        gate.record("tool_a", "hash1")
    terminal = await gate.check({"iteration": 1})

    assert terminal.action == StopAction.TERMINATE
    assert terminal.reason == stop_stage.prompt


@pytest.fixture(autouse=True)
def _force_session_id():
    with patch(
        "qwenpaw.loop.gates.loop_gate._session_id",
        return_value="test-session",
    ):
        yield


@pytest.fixture()
def gate():
    g = DoomLoopGate(
        window_size=3,
        similarity_threshold=1.0,
        stages=[
            _stage(3, "modify_prompt", "warning"),
            _stage(6, "stop", "doom stop"),
        ],
    )
    g.activate(None)
    g._ensure_state()
    return g


def test_reset_clears_history(gate):
    """reset() empties the history deque."""
    gate.record("tool_a", "hash1")
    gate.record("tool_a", "hash1")
    assert len(gate._ensure_state().history) == 2
    gate.reset_turn()
    assert len(gate._ensure_state().history) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_window", [True, False])
@pytest.mark.parametrize(
    ("views", "final_action"),
    [
        (["page1", "page2", "page3", "page4"], StopAction.BYPASS),
        (
            ["page1", "page2", "page1", "page2"],
            StopAction.INTERRUPT_AND_CONTINUE,
        ),
        (["same"] * 4, StopAction.INTERRUPT_AND_CONTINUE),
    ],
)
async def test_computer_use_checks_the_observation_that_owned_the_id(
    gate,
    views,
    final_action,
    explicit_window,
):
    msg = SimpleNamespace(content=[])
    ctx = {"agent": SimpleNamespace(state=SimpleNamespace(context=[msg]))}
    args = {"action": "press_key", "key": "UP"}
    if explicit_window:
        args["window_id"] = "42"
    for i, view in enumerate(views):
        msg.content.extend(
            [
                SimpleNamespace(
                    type="tool_result",
                    id=f"prev-{i}",
                    name="computer_use",
                    metadata={
                        "computer_use_view": {
                            "window_id": "42",
                            "signature": view,
                        }
                    },
                ),
                {
                    "type": "tool_call",
                    "name": "computer_use",
                    "id": f"click-{i}",
                    "input": json.dumps(args),
                },
            ]
        )
        result = await gate.check(ctx)
    assert result.action == final_action


@pytest.mark.asyncio
async def test_new_action_on_a_previously_visited_view(gate):
    gate.record("computer_use", "next", "two")
    for view in ("four", "three", "two"):
        gate.record("computer_use", "back", view)
        result = await gate.check({})
        assert result.action == StopAction.BYPASS


def test_reset_clears_counters(gate):
    """reset() zeroes consecutive_hits and prompt."""
    state = gate._ensure_state()
    state.consecutive_hits = 5
    state.prompt = "some warning"
    state.recorded_tool_call_ids.add(f"call-{state.consecutive_hits}")
    state.history_dirty = True
    gate.reset_turn()
    state = gate._ensure_state()
    assert state.consecutive_hits == 0
    assert state.prompt == ""
    assert state.recorded_tool_call_ids == set()
    assert state.history_dirty is False


def test_reset_keeps_gate_active(gate):
    """reset() does NOT deactivate the gate."""
    gate.reset_turn()
    assert gate._state() is not None


@pytest.mark.asyncio
async def test_no_false_positive_after_reset(gate):
    """After reset, fresh calls don't trigger doom loop."""
    for _ in range(3):
        gate.record("tool_a", "hash1")
    gate.reset_turn()
    gate.record("tool_b", "hash2")
    result = await gate.check({"iteration": 0})
    assert result.action == StopAction.BYPASS


@pytest.mark.asyncio
async def test_cross_request_no_bleed(gate):
    """Simulates two user requests: reset prevents bleed."""
    for _ in range(3):
        gate.record("search", "abc")

    result = await gate.check({"iteration": 3})
    assert result is not None

    gate.reset_turn()
    gate.record("search", "abc")
    result = await gate.check({"iteration": 1})
    assert result.action == StopAction.BYPASS


def test_reset_when_no_state():
    """reset_turn() is a no-op when gate has no state."""
    g = DoomLoopGate(
        window_size=3,
        similarity_threshold=1.0,
        stages=[],
    )
    g.reset_turn()


@pytest.mark.asyncio
async def test_session_isolation():
    """reset() only affects current session."""
    g = DoomLoopGate(
        window_size=3,
        similarity_threshold=1.0,
        stages=[
            _stage(3, "stop", "doom"),
        ],
    )
    with patch(
        "qwenpaw.loop.gates.loop_gate._session_id",
        return_value="s1",
    ):
        g._ensure_state()
        g.record("t", "h")
        g.record("t", "h")

    with patch(
        "qwenpaw.loop.gates.loop_gate._session_id",
        return_value="s2",
    ):
        g._ensure_state()
        g.record("t", "h")

    with patch(
        "qwenpaw.loop.gates.loop_gate._session_id",
        return_value="s1",
    ):
        g.reset_turn()
        assert len(g._state().history) == 0

    with patch(
        "qwenpaw.loop.gates.loop_gate._session_id",
        return_value="s2",
    ):
        assert len(g._state().history) == 1


@pytest.mark.asyncio
async def test_auto_record_consumes_blocks_appended_to_one_message():
    """A reply keeps one assistant message and appends blocks to it.

    agentscope uses ``reply_id`` as the message id and appends every
    iteration's tool call to that same message, so the gate must consume
    the new tail of the content instead of treating the message id as a
    per-iteration cursor.
    """
    g = DoomLoopGate(
        window_size=3,
        similarity_threshold=1.0,
        stages=[
            _stage(3, "modify_prompt", "warning"),
            _stage(4, "stop", "doom stop"),
        ],
    )
    g.activate(None)
    g._ensure_state()

    message = SimpleNamespace(id="reply-1", role="assistant", content=[])
    agent = SimpleNamespace(state=SimpleNamespace(context=[message]))
    ctx = {
        "agent": agent,
        "final_msg": None,
        "iteration": 0,
        "has_tool_calls": True,
    }

    actions = []
    for index in range(4):
        message.content.append(
            {
                "type": "tool_call",
                "id": f"call-{index}",
                "name": "execute_readonly_sql",
                "input": {"sql": "SELECT 1"},
            },
        )
        actions.append((await g.check(ctx)).action)

    assert actions == [
        StopAction.BYPASS,
        StopAction.BYPASS,
        StopAction.INTERRUPT_AND_CONTINUE,
        StopAction.TERMINATE,
    ]
    assert g._ensure_state().history[-1].tool_name == "execute_readonly_sql"


@pytest.mark.asyncio
async def test_auto_record_ignores_snapshot_without_new_calls():
    """Re-checking the same snapshot must not record the same call twice."""
    g = DoomLoopGate(
        window_size=3,
        similarity_threshold=1.0,
        stages=[_stage(3, "modify_prompt", "warning")],
    )
    g.activate(None)
    g._ensure_state()

    message = SimpleNamespace(
        id="reply-1",
        role="assistant",
        content=[
            {
                "type": "tool_call",
                "id": "call-1",
                "name": "tool_a",
                "input": {"q": "x"},
            },
        ],
    )
    agent = SimpleNamespace(state=SimpleNamespace(context=[message]))
    ctx = {
        "agent": agent,
        "final_msg": None,
        "iteration": 0,
        "has_tool_calls": True,
    }

    assert (await g.check(ctx)).action == StopAction.BYPASS
    assert len(g._ensure_state().history) == 1
    assert (await g.check(ctx)).action == StopAction.BYPASS
    assert len(g._ensure_state().history) == 1


@pytest.mark.asyncio
async def test_auto_record_survives_injected_continuation_message():
    """Warning injection splits a reply into two messages sharing one id.

    ``check_pending_gates`` appends a user continuation message, then the
    next reasoning step opens a new assistant message whose id is the same
    ``reply_id``. The tool call in that new segment must still be recorded,
    otherwise the stop stage is never reached.
    """
    g = DoomLoopGate(
        window_size=3,
        similarity_threshold=1.0,
        stages=[
            _stage(3, "modify_prompt", "warning"),
            _stage(4, "stop", "doom stop"),
        ],
    )
    g.activate(None)
    g._ensure_state()

    reply_id = "reply-1"
    first = SimpleNamespace(id=reply_id, role="assistant", content=[])
    context = [first]
    agent = SimpleNamespace(state=SimpleNamespace(context=context))
    ctx = {
        "agent": agent,
        "final_msg": None,
        "iteration": 0,
        "has_tool_calls": True,
    }

    actions = []
    for index in range(3):
        first.content.append(
            {
                "type": "tool_call",
                "id": f"call-{index}",
                "name": "execute_readonly_sql",
                "input": {"sql": "SELECT 1"},
            },
        )
        actions.append((await g.check(ctx)).action)

    assert actions == [
        StopAction.BYPASS,
        StopAction.BYPASS,
        StopAction.INTERRUPT_AND_CONTINUE,
    ]

    context.append(
        SimpleNamespace(
            id="user-continuation",
            role="user",
            content=[{"type": "text", "text": "warning"}],
        ),
    )
    second = SimpleNamespace(id=reply_id, role="assistant", content=[])
    context.append(second)
    second.content.append(
        {
            "type": "tool_call",
            "id": "call-3",
            "name": "execute_readonly_sql",
            "input": {"sql": "SELECT 1"},
        },
    )

    terminal = await g.check(ctx)
    assert terminal.action == StopAction.TERMINATE
    assert terminal.reason == "doom stop"
    assert len(g._ensure_state().history) == 4
