"""Fault injection through a local ACP peer and the production ACP transport."""

import asyncio
import json
import sys

import pytest

from plugins.harness.acp.adapter import ACPBackend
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
for line in sys.stdin:
    req = json.loads(line)
    method = req.get("method")
    with open("methods.log", "a") as log:
        print(method or "permission-response", file=log)
    if method == "initialize":
        reply(req, {"protocolVersion": 1, "agentCapabilities": {}})
    elif method == "session/new":
        # Some agents emit existing session content before returning an ID.
        emit({"method": "session/update", "params": {"sessionId": sid,
              "update": {"sessionUpdate": "agent_message_chunk",
                         "content": {"type": "text", "text": "earlier reply"}}}})
        emit({"id": "old", "method": "session/request_permission", "params": {
              "sessionId": sid, "toolCall": {"toolCallId": "old", "title": "Old write"},
              "options": [{"optionId": "once", "name": "Once", "kind": "allow_once"}]}})
        reply(req, {"sessionId": sid})
    elif req.get("id") == "old":
        assert req["result"]["outcome"]["outcome"] == "cancelled"
    elif method == "session/prompt":
        assert req["params"]["sessionId"] == sid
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
        "test", {"command": sys.executable, "args": json.dumps([str(script)])}
    )


@pytest.mark.parametrize("approved", [False, True])
async def test_permission_and_text_on_prepared_session(
    backend, tmp_path, approved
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
                context, HarnessRunRequest("marker", prepared=target)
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


async def test_eof_never_completes_or_retries_a_dispatched_prompt(
    backend, tmp_path
):
    context = HarnessCallContext(
        "r", "chat", "owner", "console", tmp_path, {}, None, None
    )
    with pytest.raises(Exception) as caught:
        async with asyncio.timeout(10):
            async for event in backend.run_turn(
                context, HarnessRunRequest("disconnect")
            ):
                assert event.kind != HarnessEventKind.COMPLETED
    assert not isinstance(caught.value, (AssertionError, TimeoutError))
    assert (tmp_path / "methods.log").read_text().splitlines().count(
        "session/prompt"
    ) == 1
