# -*- coding: utf-8 -*-
"""Tests for the background task id carried by the ContextVars hook.

``POST /console/chat/task`` injects ``_background_task_id`` into the
turn's ``request_context``. The hook turns it into a ContextVar so tools
can attach nested submissions to the task that is actually running.
"""

# pylint: disable=protected-access
from __future__ import annotations

import pytest

from qwenpaw.app import agent_context
from qwenpaw.hooks.request_setup import contextvars_hook as cvh


@pytest.mark.parametrize(
    "request_context",
    [None, [], "task-1", {}, {"_background_task_id": None}],
)
def test_background_task_id_ignores_non_task_context(request_context):
    assert cvh._background_task_id(request_context) is None


def test_background_task_id_reads_and_trims_the_injected_value():
    assert (
        cvh._background_task_id({"_background_task_id": "  task-1 "})
        == "task-1"
    )
    assert cvh._background_task_id({"_background_task_id": "   "}) is None


def test_current_task_id_contextvar_round_trip():
    try:
        agent_context.set_current_task_id("task-1")
        assert agent_context.get_current_task_id() == "task-1"

        agent_context.set_current_task_id(None)
        assert agent_context.get_current_task_id() is None

        agent_context.set_current_task_id("")
        assert agent_context.get_current_task_id() is None
    finally:
        agent_context.set_current_task_id(None)
