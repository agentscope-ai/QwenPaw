# -*- coding: utf-8 -*-
"""Core PawLive behavior with the desktop selection and IPC stubbed."""

import asyncio
import importlib
import json
from pathlib import Path

import pytest

from qwenpaw.app.desktop_media import get_clip, set_turn_id


@pytest.fixture
def pawlive(monkeypatch):
    plugin = Path(__file__).parents[4] / "plugins/bundle/pawlive"
    monkeypatch.syspath_prepend(str(plugin))
    module = importlib.import_module("pawlive")
    monkeypatch.setattr(module, "get_current_channel", lambda: "console")
    set_turn_id("pawlive-test")
    try:
        yield module
    finally:
        set_turn_id(None)


@pytest.mark.asyncio
async def test_console_reports_old_backend_without_a_turn_id(pawlive):
    set_turn_id(None)
    result = await pawlive.pawlive("attach", app="TextEdit")
    assert json.loads(result.content[0].text)["error"] == (
        "pawlive_request_context_missing"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [False, True])
async def test_pawlive_approval_feedback_and_stop(
    pawlive,
    monkeypatch,
    approved,
):
    calls = []
    in_flight = asyncio.Event()

    class Native:
        closed = False

        async def start(self):
            pass

        async def request(self, method, **params):
            calls.append(method)
            if method == "resolve":
                return {"candidates": [{"app": "Test", "title": "A", "id": 3}]}
            if method == "bind":
                assert params["window"] == 3
                return {
                    "active_target": "w1",
                    "window": {"app": "Test", "title": "A", "id": 3},
                    "visual": {"kind": "video", "id": "f1"},
                    "video_b64": "YWJj",
                }
            if method == "act" and params.get("action") == "type":
                return {
                    "dispatch": "sent",
                    "effect": "verified",
                    "visual": {"available": False},
                }
            in_flight.set()
            await asyncio.Future()

        async def close(self):
            self.closed = True

    async def approve(candidate):
        assert candidate["title"] == "A"
        return approved

    native = Native()
    Turn = pawlive.Turn
    monkeypatch.setattr(pawlive, "Turn", lambda: Turn(client=native))
    monkeypatch.setattr(
        importlib.import_module("pawlive.session"),
        "approve_window",
        approve,
    )
    turn_id = "pawlive-test"
    attached = await pawlive.pawlive("attach", app="Test")
    if not approved:
        assert calls == ["resolve"]
        assert (
            json.loads(attached.content[0].text)["error"]
            == "window_access_denied"
        )
        assert not native.closed and get_clip(turn_id) is None
        await pawlive.close_turn(turn_id)
        return

    assert get_clip(turn_id).target_id == "f1"
    assert "YWJj" not in attached.content[0].text
    wrong = await pawlive.pawlive(
        "type",
        target="w2",
        element="1.0",
        text="wrong",
    )
    assert json.loads(wrong.content[0].text)["error"] == "target_not_active"
    applied = await pawlive.pawlive(
        "type",
        target="w1",
        element="1.0",
        text="PawLive",
        frame="f1",
    )
    assert json.loads(applied.content[0].text)["effect"] == "verified"
    assert get_clip(turn_id) is None
    task = asyncio.create_task(pawlive.pawlive("click", element="2.1"))
    await asyncio.wait_for(in_flight.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls == ["resolve", "bind", "act", "act"]
    assert native.closed and turn_id not in pawlive._turns


@pytest.mark.asyncio
async def test_launch_and_switch_require_independent_window_approval(
    pawlive,
    monkeypatch,
):
    a = {"app": "New App", "title": "A", "bundle": "test.new", "id": 3}
    b = {**a, "title": "B", "id": 4}
    approvals = iter([True, True, False, True, False])
    calls = []
    active = None
    known = {}

    class Native:
        closed = False

        async def start(self):
            pass

        async def close(self):
            self.closed = True

        async def request(self, method, **params):
            nonlocal active
            calls.append((method, params))
            if method == "prepare_open":
                return {**a, "launch_only": True}
            if method in {"resolve", "open_and_bind"}:
                return {"candidates": [a, b]}
            if method == "bind":
                active = f"w{params['window']}"
                known[active] = a if params["window"] == 3 else b
            if method == "switch":
                if params["target"] == "w4" and stale_b:
                    return {"active_target": active, "error": "target_changed"}
                active = params["target"]
            return {"window": known[active], "active_target": active}

    async def approve(candidate):
        calls.append(("approve", candidate))
        return next(approvals)

    native = Native()
    turn = pawlive.Turn(client=native)
    monkeypatch.setattr(pawlive, "Turn", lambda: turn)
    monkeypatch.setattr(
        importlib.import_module("pawlive.session"),
        "approve_window",
        approve,
    )
    stale_b = False

    async def use(action, **params):
        result = await pawlive.pawlive(action, **params)
        return json.loads(result.content[0].text)

    assert (await use("launch", app="test.new"))["error"] == "ambiguous_window"
    assert [name for name, _ in calls] == [
        "prepare_open",
        "approve",
        "open_and_bind",
    ]
    assert (await use("attach", app="test.new", window=3))[
        "active_target"
    ] == "w3"
    rejected = await use("attach", app="test.new", window=-1)
    assert (rejected["error"], rejected["active_target"]) == (
        "invalid_action",
        "w3",
    )
    refused = await use("attach", app="test.new", window=4)
    assert (refused["error"], refused["active_target"]) == (
        "window_access_denied",
        "w3",
    )
    assert (await use("attach", app="test.new", window=4))[
        "active_target"
    ] == "w4"
    assert (await use("switch", target="w3"))["active_target"] == "w3"
    stale_b = True
    assert (await use("attach", app="test.new", window=4))[
        "error"
    ] == "window_access_denied"
    assert [params["window"] for name, params in calls if name == "bind"] == [
        3,
        4,
    ]
    await pawlive.close_turn("pawlive-test")


@pytest.mark.asyncio
async def test_pawlive_only_turn():
    from types import SimpleNamespace

    from agentscope.tool import FunctionTool

    from qwenpaw.app.routers.console import _extract_session_and_payload
    from qwenpaw.runtime.builder import AgentBuilder

    def execute_shell_command():
        """Unrelated tool."""

    def pawlive():
        """Desktop tool."""

    tools = [
        FunctionTool(func=tool) for tool in (execute_shell_command, pawlive)
    ]
    config = SimpleNamespace(coding_mode=SimpleNamespace(enabled=True))
    payload = {
        "channel": "console",
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "只用 PawLive，在系统设置中将亮度调到最低"},
                ],
            },
        ],
    }
    request_context = _extract_session_and_payload(payload)["meta"][
        "request_context"
    ]
    toolkit = await AgentBuilder().build_toolkit(
        config,
        request_context=request_context,
        extra_tools=tools,
    )
    assert {
        entry["function"]["name"] for entry in await toolkit.get_tool_schemas()
    } == {"pawlive"}
    assert await toolkit.get_tool("execute_shell_command") is None
    assert await toolkit.get_tool("run_code") is None
