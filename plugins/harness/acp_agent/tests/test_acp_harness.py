# -*- coding: utf-8 -*-
"""Fault injection through a local ACP peer and the production ACP transport."""

import asyncio
import sys
from pathlib import Path

import pytest

from plugins.harness.acp_agent.adapter import ACPBackend
from qwenpaw.plugins.harnesses import (
    HarnessCallContext,
    HarnessEventKind,
    HarnessRunRequest,
)


PEER = """
import json, os, sys
from pathlib import Path

def emit(payload):
    print(json.dumps({"jsonrpc": "2.0", **payload}), flush=True)

def reply(request, result):
    emit({"id": request["id"], "result": result})

sid = str(os.getpid())
def modes(current):
    opts = [{"name": "Read", "value": "inspect",
             "_meta": {"qwenpaw.io/approvalMode": "read-only"}},
            {"name": "Auto", "value": "other"}]
    return {"configOptions": [{"type": "select", "category": "mode",
            "id": "policy", "name": "Access", "currentValue": current,
            "options": [{"group": "m", "name": "Modes", "options": opts}]}]}
for line in sys.stdin:
    req = json.loads(line)
    method = req.get("method")
    with open("methods.log", "a") as log:
        print(method or "permission-response", file=log)
    if method == "initialize":
        reply(req, {"protocolVersion": 1, "agentCapabilities": {}})
    elif method == "session/new":
        if sys.argv[1:] == ["login"]:
            emit({"id": req["id"], "error": {"code": -32000, "message": "Sign in"}})
            continue
        # Some agents emit existing session content before returning an ID.
        emit({"method": "session/update", "params": {"sessionId": sid,
              "update": {"sessionUpdate": "agent_message_chunk",
                         "content": {"type": "text", "text": "earlier reply"}}}})
        emit({"id": "old", "method": "session/request_permission", "params": {
              "sessionId": sid, "toolCall": {"toolCallId": "old", "title": "Old write"},
              "options": [{"optionId": "once", "name": "Once", "kind": "allow_once"}]}})
        state = {}
        if Path("modern").exists():
            state = modes("other")
        elif Path("legacy").exists():
            state = {"modes":{"currentModeId":"other", "availableModes":[
                {"name":"Read", "id":"inspect"}, {"name":"Auto", "id":"other"}]}}
        reply(req, {"sessionId": sid, **state})
    elif method == "session/set_config_option":
        assert req["params"]["configId"] == "policy"
        assert req["params"]["value"] == "inspect"
        reply(req, modes("other" if Path("ignore").exists() else "inspect"))
    elif method == "session/set_mode":
        assert req["params"]["modeId"] == "inspect"
        reply(req, {})
    elif req.get("id") == "old":
        assert req["result"]["outcome"]["outcome"] == "cancelled"
    elif method == "session/prompt":
        assert req["params"]["sessionId"] == sid
        if len(sys.argv) == 3:
            prompt = req["params"]["prompt"][0]["text"]
            Path(sys.argv[2]).write_text(prompt)
            emit({"method": "session/update", "params": {"sessionId": sid,
                  "update": {"sessionUpdate": "agent_message_chunk",
                             "content": {"type": "text", "text": sys.argv[1]}}}})
            reply(req, {"stopReason": "end_turn"})
            continue
        active = req
        if req["params"]["prompt"][0]["text"] == "disconnect":
            break
        for session, text in [("other", "private"), (sid, "ha"), (sid, "ha")]:
            emit({"method": "session/update", "params": {"sessionId": session,
                  "update": {"sessionUpdate": "agent_message_chunk",
                             "content": {"type": "text", "text": text}}}})
        emit({"id": "p", "method": "session/request_permission", "params": {
              "sessionId": sid, "toolCall": {"toolCallId": "write", "title": "Write marker"},
              "options": [{"optionId": "once", "name": "Once", "kind": "allow_once"}]}})
    elif req.get("id") == "p":
        if req.get("result", {}).get("outcome", {}).get("optionId") == "once":
            Path("approved.txt").write_text("once")
        emit({"method": "session/update", "params": {"sessionId": sid,
              "update": {"sessionUpdate": "agent_message_chunk",
                         "content": {"type": "text", "text": "!"}}}})
        reply(active, {"stopReason": "end_turn"})
    elif method == "session/close":
        reply(req, {})
"""


@pytest.fixture
def backend(tmp_path, monkeypatch):
    script = tmp_path / "peer.py"
    script.write_text(PEER)
    from qwenpaw.app.mcp import feature_gate

    monkeypatch.setattr(feature_gate, "is_mcp_ready", lambda *args: True)
    return ACPBackend(
        "test",
        {"command": sys.executable, "args": [str(script)]},
    )


@pytest.mark.parametrize("approved", [False, True])
async def test_permission_and_text_on_prepared_session(
    backend,
    tmp_path,
    approved,
):
    decisions = []

    async def decide(summary, *, timeout):
        decisions.append(summary.title)
        return "approved" if approved else "rejected"

    context = HarnessCallContext(
        "request",
        "chat",
        "owner",
        "console",
        tmp_path,
        {},
        None,
        None,
        _request_approval=decide,
    )
    async with backend.prepare_turn(context, None) as target:
        assert (tmp_path / "methods.log").read_text().splitlines()[:2] == [
            "initialize",
            "session/new",
        ]
        events = [
            e
            async for e in backend.run_turn(
                context,
                HarnessRunRequest("marker", prepared=target),
            )
        ]
    assert (
        len(decisions) == 1
        and (tmp_path / "approved.txt").exists() is approved
    )
    assert [
        e.text for e in events if e.kind == HarnessEventKind.TEXT_DELTA
    ] == ["ha", "ha", "!"]
    assert events[-1].kind == HarnessEventKind.COMPLETED
    operations = (tmp_path / "methods.log").read_text().splitlines()
    assert operations.count("session/prompt") == 1
    assert "session/load" not in operations


@pytest.mark.parametrize(
    "selector,method",
    [("modern", "session/set_config_option"), ("legacy", "session/set_mode")],
)
async def test_apply_live_mode_before_each_prompt(
    backend,
    tmp_path,
    selector,
    method,
):
    from qwenpaw.plugins.errors import SDKError

    (tmp_path / selector).touch()
    context = HarnessCallContext(
        "r",
        "chat",
        "owner",
        "console",
        tmp_path,
        {"check_connection": True},
        None,
        None,
    )
    read, other = (await backend.status(context)).session_modes
    assert read.mode == ("read-only" if selector == "modern" else None)
    assert other.mode is None  # A display name of Auto grants nothing.
    context.settings["session_mode"] = {
        "id": read.id,
        "name": read.name,
        "mode": read.mode,
    }
    for _ in range(2):
        async with backend.prepare_turn(context, None):
            pass
    methods = (tmp_path / "methods.log").read_text().splitlines()
    assert methods.count(method) == 2
    if selector == "modern":
        (tmp_path / "ignore").touch()
        with pytest.raises(SDKError, match="could not be applied"):
            async with backend.prepare_turn(context, None):
                pytest.fail("Unconfirmed mode")
    (tmp_path / selector).unlink()
    with pytest.raises(SDKError, match="could not be applied"):
        async with backend.prepare_turn(context, None):
            pytest.fail("Missing mode")
    assert "session/prompt" not in (tmp_path / "methods.log").read_text()


async def test_eof_never_completes_or_retries_a_dispatched_prompt(
    backend,
    tmp_path,
):
    context = HarnessCallContext(
        "r",
        "chat",
        "owner",
        "console",
        tmp_path,
        {},
        None,
        None,
    )
    with pytest.raises(Exception) as caught:
        async with asyncio.timeout(10):
            async for event in backend.run_turn(
                context,
                HarnessRunRequest("disconnect"),
            ):
                assert event.kind != HarnessEventKind.COMPLETED
    assert not isinstance(caught.value, (AssertionError, TimeoutError))
    assert (tmp_path / "methods.log").read_text().splitlines().count(
        "session/prompt",
    ) == 1


async def test_acp_devices_register_isolated_chat_choices(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.app.mcp import feature_gate
    from qwenpaw.plugins.errors import SDKError
    from qwenpaw.plugins.testing import PluginTestHost
    from tests.unit.app.harness_chat import choose_harness

    monkeypatch.setattr(feature_gate, "is_mcp_ready", lambda *args: True)
    script = tmp_path / "respond.py"
    # Two programs using the same ACP transport, without a model or credentials.
    script.write_text(PEER)
    first, second = [
        {
            "id": "acp-" + key * 32,
            "name": name,
            "command": sys.executable,
            "args": [str(script), name, str(tmp_path / name)],
        }
        for key, name in (("a", "One"), ("b", "Two"))
    ]
    url = "/api/harnesses/acp/device-settings"
    async with PluginTestHost(tmp_path / "host") as host:
        package = Path(__file__).resolve().parents[1]
        assert (await host.install(package)).ok
        assert host.list_harnesses()[0]["settings_only"]
        assert (await host.request("GET", url)).json()["settings"] == {
            "instances": [],
        }

        async def save(before, after):
            return await host.request(
                "PATCH",
                url,
                json={
                    "settings": {"instances": after},
                    "expected_instances": before,
                },
            )

        both = [first, second]
        saved = await save([], both)
        assert saved.status == 200, saved.text
        assert (await save([], [])).status == 409
        rows = [
            row
            for row in host.list_harnesses()
            if row.get("instance_of") == "acp"
        ]
        assert [row["label"] for row in rows] == ["One", "Two"]
        assert all(row["capabilities"]["session_handoff"] for row in rows)
        assert str(script) not in str(rows)
        assert (await host.request("GET", url)).json()["settings"][
            "instances"
        ] == both
        workspace = await host._workspace("default")
        runtime = workspace.backend_runtime
        with pytest.raises(SDKError):
            runtime.require_session_handoff("acp")
        assert not (tmp_path / "One").exists()
        with monkeypatch.context() as offline:
            offline.setattr(feature_gate, "is_mcp_ready", lambda *args: False)
            failure = await host.request(
                "POST",
                f"/api/harnesses/{first['id']}/status",
                json={"settings": {"check_connection": True}},
            )
            assert failure.json()["error"] == "mcp_unavailable"
        probe = await host.request(
            "POST",
            f"/api/harnesses/{first['id']}/status",
            json={
                "settings": {
                    "check_connection": True,
                    "command": "/no/such/file",
                },
            },
        )
        assert probe.status == 200 and probe.json()["installed"], probe.text
        assert not probe.json()["error"]
        (managed,) = probe.json()["session_modes"]
        assert managed["id"] and not managed["name"] and not managed["mode"]
        assert not (tmp_path / "One").exists()

        async def ask(row, text, chat="same"):
            # A Console chat must select the mode offered by this program.
            manager = workspace.chat_manager
            saved = await manager.get_or_create_chat(chat, "test", "console")
            status = await runtime.call(
                row["id"],
                "status",
                {"check_connection": True},
            )
            (mode,) = status.session_modes
            selected = {"id": mode.id, "name": mode.name, "mode": mode.mode}
            await choose_harness(
                manager,
                saved.id,
                row["id"],
                {"session_mode": selected},
            )
            events = [
                event
                async for event in host.run_harness(
                    row["id"],
                    HarnessRunRequest(text),
                    workspace_id="default",
                    session_id=chat,
                )
            ]
            assert events[-1].status == "completed", events
            return (tmp_path / row["name"]).read_text()

        assert await ask(first, "marker-298") == "marker-298"
        prompt = await ask(second, "continue")
        assert (
            "marker-298" in prompt
            and "One" in prompt
            and prompt.endswith("continue")
        )
        prompt = await ask(first, "again")
        assert "Two" in prompt and prompt.endswith("again")
        assert await ask(second, "new question", "other") == "new question"

        renamed = dict(first, name="Renamed")
        saved = await save(both, [renamed])
        assert saved.status == 200, saved.text
        rows = {row["id"]: row["label"] for row in host.list_harnesses()}
        assert rows[first["id"]] == "Renamed" and second["id"] not in rows
        with pytest.raises(SDKError):
            runtime.require_session_handoff(second["id"])
        assert (await save([renamed], [renamed, renamed])).status != 200
        assert (await host.request("GET", url)).json()["settings"][
            "instances"
        ] == [renamed]
        assert (await host.set_enabled("qwenpaw-harness-acp", False)).ok
        assert not any(row.get("instance_of") for row in host.list_harnesses())
        assert (await host.set_enabled("qwenpaw-harness-acp", True)).ok
        assert host.list_harnesses()[-1]["label"] == "Renamed"
        login = dict(renamed, args=[str(script), "login"])
        assert (await save([renamed], [login])).status == 200
        probe = await host.request(
            "POST",
            f"/api/harnesses/{login['id']}/status",
            json={"settings": {"check_connection": True}},
        )
        assert probe.json()["error"] == "authentication_required"
        assert (await save([login], [])).status == 200
        assert [row["id"] for row in host.list_harnesses()] == ["acp"]
