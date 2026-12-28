# -*- coding: utf-8 -*-
"""Spawned workers follow the model selected for the parent conversation.

A Mission controller dispatches its workers with ``spawn_subagent``. After
the user switches models, the workers must run on the new model too, or they
keep calling a provider that the user moved away from.

The mock LLM records which model each turn requests, so the assertions check
the model that is really called and not an intermediate payload.

API endpoints:
  - POST /api/console/chat  (drives a full agent turn)
  - PUT  /api/chats/{chat_id}/model
"""
from __future__ import annotations

import json
import threading
from http.server import HTTPServer

import pytest
from helpers import (
    MOCK_LLM_PROVIDER_ID,
    MockLLMHandler,
    default_http_timeout,
    register_mock_provider,
    unregister_mock_provider,
)

_HTTP_TIMEOUT = default_http_timeout(60.0)
_SWITCHED = {"provider_id": MOCK_LLM_PROVIDER_ID, "model": "switched-model"}

# Each marker names one turn. A turn spawns the turn that follows it.
_CONTROLLER = "INTEG-MODEL-CONTROLLER"
_WORKER = "INTEG-MODEL-WORKER"
_HELPER = "INTEG-MODEL-HELPER"
_SPAWNS = {_CONTROLLER: _WORKER, _WORKER: _HELPER, _HELPER: None}


class _RecordingHandler(MockLLMHandler):
    """Record the model of each marked turn and chain the spawns."""

    def _stream_completion(self):
        body = self._read_body()
        messages = body.get("messages", [])
        turn, position = None, -1
        for index, message in enumerate(messages):
            if message.get("role") != "user":
                continue
            for marker in _SPAWNS:
                if marker in str(message.get("content", "")):
                    turn, position = marker, index
        # Background title requests repeat the prompt but carry no tools.
        if turn is None or not body.get("tools"):
            self._stream_text("ok")
            return
        self.server.models.setdefault(turn, set()).add(body.get("model"))
        spawned = any(m.get("role") == "tool" for m in messages[position:])
        if _SPAWNS[turn] is None or spawned:
            self._stream_text("done")
            return
        self.server.tool_call_name = "spawn_subagent"
        self.server.tool_call_arguments = json.dumps(
            {"task": _SPAWNS[turn], "timeout": 120},
        )
        self._stream_tool_call()


@pytest.fixture
def models(app_server):
    """Register two mock models; yield the models seen for each turn."""
    srv = HTTPServer(("127.0.0.1", 0), _RecordingHandler)
    srv.models = {}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    unregister_mock_provider(app_server, MOCK_LLM_PROVIDER_ID)
    register_mock_provider(
        app_server,
        f"http://127.0.0.1:{srv.server_address[1]}/v1",
    )
    added = app_server.api_request(
        "POST",
        f"/api/models/{MOCK_LLM_PROVIDER_ID}/models",
        json={"id": _SWITCHED["model"], "name": "Switched Model"},
        timeout=_HTTP_TIMEOUT,
    )
    assert added.status_code in (200, 201), added.text
    yield srv.models
    unregister_mock_provider(app_server, MOCK_LLM_PROVIDER_ID)
    srv.shutdown()
    srv.server_close()


def _run_turn(app_server, user_id: str, prompt: str, **extra) -> None:
    # The streaming endpoint returns when the turn ends. Unlike /chat/task, it
    # does not wake the conversation again with a completion notification.
    response = app_server.api_request(
        "POST",
        "/api/console/chat",
        json={
            "channel": "console",
            "user_id": user_id,
            "session_id": f"console:{user_id}",
            "input": [
                {
                    "role": "user",
                    "type": "message",
                    "content": [{"type": "text", "text": prompt}],
                },
            ],
            "request_context": {"approval_level": "off"},
            **extra,
        },
        timeout=default_http_timeout(240.0),
    )
    assert response.status_code == 200, app_server.logs_tail()[-2000:]


@pytest.mark.integration
@pytest.mark.p1
@pytest.mark.parametrize("selection", ["request", "chat"])
def test_workers_follow_model_switch(
    app_server,
    models,  # pylint: disable=redefined-outer-name
    selection,
):
    """Every worker level calls the model selected after a switch.

    Test purpose:
      - Cover a switch made for one request (cron jobs, API and ACP
        clients) and a switch stored on the chat (console selector).

    Test flow:
      1. Run one turn on the default model.
      2. Select the second model for the request or for the chat.
      3. Run a controller turn that spawns a worker, which spawns a helper.
      4. Assert that all three turns requested the second model only.
    """
    user_id = f"integ-worker-model-{selection}"
    _run_turn(app_server, user_id, "hello")

    extra = {}
    if selection == "request":
        extra["model_slot_override"] = _SWITCHED
    else:
        chats = app_server.api_request(
            "GET",
            "/api/chats",
            params={"user_id": user_id, "channel": "console"},
            timeout=_HTTP_TIMEOUT,
        ).json()
        assert len(chats) == 1, chats
        switched = app_server.api_request(
            "PUT",
            f"/api/chats/{chats[0]['id']}/model",
            json=_SWITCHED,
            timeout=_HTTP_TIMEOUT,
        )
        assert switched.status_code == 200, switched.text

    _run_turn(app_server, user_id, _CONTROLLER, **extra)

    assert models == {turn: {_SWITCHED["model"]} for turn in _SPAWNS}
