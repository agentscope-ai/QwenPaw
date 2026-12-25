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


@pytest.mark.parametrize(
    ("request_context", "expected"),
    [
        (None, False),
        ([], False),
        ({}, False),
        ({"_spawn_subagent": False}, False),
        ({"_spawn_subagent": True}, True),
        ({"_caller_is_subagent": True}, True),
        ({"_caller_is_subagent": "true"}, False),
    ],
)
def test_is_subagent_turn_detects_spawned_and_inherited_identity(
    request_context,
    expected,
):
    assert cvh._is_subagent_turn(request_context) is expected


def test_current_is_subagent_contextvar_round_trip():
    try:
        agent_context.set_current_is_subagent(True)
        assert agent_context.is_current_subagent() is True

        agent_context.set_current_is_subagent(False)
        assert agent_context.is_current_subagent() is False
    finally:
        agent_context.set_current_is_subagent(False)


@pytest.mark.parametrize(
    ("request_context", "expected"),
    [
        (None, False),
        ([], False),
        ({}, False),
        ({"_background_task_id": "task-1"}, True),
        ({"_background_task_id": "   "}, False),
        ({"_caller_in_background_task": True}, True),
        ({"_caller_in_background_task": "true"}, False),
        ({"_caller_is_subagent": True}, False),
    ],
)
def test_in_background_task_context_detects_own_and_inherited_background(
    request_context,
    expected,
):
    assert cvh._in_background_task_context(request_context) is expected


def test_inherited_background_context_does_not_claim_task_ownership():
    request_context = {"_caller_in_background_task": True}

    assert cvh._in_background_task_context(request_context) is True
    assert cvh._background_task_id(request_context) is None


def test_current_in_background_task_contextvar_round_trip():
    try:
        agent_context.set_current_in_background_task(True)
        assert agent_context.is_current_in_background_task() is True

        agent_context.set_current_in_background_task(False)
        assert agent_context.is_current_in_background_task() is False
    finally:
        agent_context.set_current_in_background_task(False)
