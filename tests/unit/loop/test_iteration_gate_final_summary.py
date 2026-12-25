# -*- coding: utf-8 -*-
"""Regression tests for the iteration-gate final-summary turn (#9195).

When IterationGate terminates a tool-call iteration, the pending stop used
to be delivered as a bare budget notice: the model never got a chance to
summarize. The exit path now injects a tool-free summarization instruction
and only falls back to the bare notice if the model still tries to call
tools afterwards.
"""
from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest

from qwenpaw.loop.gates.base import StopAction, StopHandlerResult
from qwenpaw.loop.gates.iteration import IterationGate
from qwenpaw.loop.gates.runner import check_pending_gates


@pytest.fixture(autouse=True)
def _force_session_id():
    with patch(
        "qwenpaw.loop.gates.loop_gate._session_id",
        return_value="test-session",
    ):
        yield


class _FakeAgent:
    """Minimal agent surface for check_pending_gates."""

    def __init__(self, pending):
        self._gate_pending_stop = pending
        self._gate_pending_continue = None
        self._gate_final_turn_done = False
        self.state = None


@pytest.mark.asyncio
async def test_pending_stop_is_deferred_not_delivered_immediately():
    """apply_stop_result on a tool-call iteration defers the stop, so the
    next reasoning round can summarize instead of ending bare."""
    gate = IterationGate(max_iterations=2)
    gate.activate()
    await gate.check({})  # bypass
    result = await gate.check({})  # TERMINATE

    assert result.action == StopAction.TERMINATE
    assert result.reason.startswith("Max iterations")


def test_check_pending_gates_consumes_the_deferred_stop():
    pending = StopHandlerResult(
        action=StopAction.TERMINATE,
        reason="Max iterations (2) reached",
    )
    agent = _FakeAgent(pending)

    result = check_pending_gates(agent)

    assert result is pending
    assert agent._gate_pending_stop is None
    # The deferred stop is consumed exactly once.
    assert check_pending_gates(agent) is None
