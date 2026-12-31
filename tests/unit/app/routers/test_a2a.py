# -*- coding: utf-8 -*-
"""A2A over the host task store, real session admission and bounded streams."""

import asyncio
import json

import pytest
from click.testing import CliRunner
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from qwenpaw.app import auth, task_artifacts, task_runtime, task_store
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.app.routers import a2a
from qwenpaw.cli import a2a_cmd

pytestmark = pytest.mark.usefixtures("isolated_task_store")


@pytest.fixture
def app(console_workspace, monkeypatch, tmp_path):
    data = {"user": {"username": "alice"}, "jwt_secret": "test"}
    monkeypatch.setattr(auth, "_load_auth_data", lambda: data)
    monkeypatch.setattr(auth, "_save_auth_data", lambda data: None)
    console_workspace.chat_manager = ChatManager(
        repo=JsonChatRepository(tmp_path / "chats.json"),
        shell_targets_dir=tmp_path / "targets",
    )
    console_workspace.channel_manager = None
    console_workspace.console_channel = None

    async def workspace(request):
        return console_workspace

    monkeypatch.setattr(a2a, "get_agent_for_request", workspace)
    app = FastAPI()
    app.include_router(a2a.router)
    return app


@pytest.fixture
async def client(app, console_workspace):
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="https://host/api/a2a",
        headers={
            "A2A-Version": "1.0",
            "Authorization": f"Bearer {auth.create_token('alice')}",
            "Content-Type": "application/a2a+json",
        },
    ) as api:
        try:
            yield api
        finally:
            for runner in task_runtime.snapshot().values():
                runner.asyncio_task.cancel()
            assert await console_workspace.sessions.wait_all_done(3)


def _body(text="analyze", **fields):
    return {
        "message": {
            "messageId": "job-1",
            "role": "ROLE_USER",
            "parts": [{"text": text}],
            **fields,
        },
    }


def _reply(text):
    payload = {
        "object": "response",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "text", "text": text}],
            },
            {"type": "function_call_output", "role": "tool", "content": []},
        ],
    }
    return payload


async def test_send_retry_and_continue_in_the_authenticated_context(
    client,
    console_workspace,
    monkeypatch,
):
    seen = []

    async def stream(payload):
        seen.append(payload)
        yield _reply("passed\n⟦ internal ⟧")

    console_workspace.stream_query = stream
    monkeypatch.setattr(task_artifacts, "MAX_INLINE_RESULT_BYTES", 8)
    body = _body()
    body["metadata"] = {"approval_level": "off", "caller_session_id": "x"}
    async with asyncio.timeout(5):
        response, retry = await asyncio.gather(
            client.post("/message:send", json=body),
            client.post("/message:send", json=body),
        )
        assert response.status_code == 200, response.text
        assert retry.json() == response.json()
        assert len(await console_workspace.chat_manager.list_chats()) == 1
        task = response.json()["task"]
        assert task["status"]["state"] == "TASK_STATE_COMPLETED"
        assert task["artifacts"][0]["parts"] == [{"text": "passed"}]
        path = f"tasks/{task['id']}"
        assert (await client.get(path)).json() == task
        assert (await client.post("/message:send", json=body)).json() == {
            "task": task,
        }
        conflict = await client.post("/message:send", json=_body("changed"))
        assert conflict.status_code == 409
        assert (await client.post(path + ":cancel")).status_code == 400
        assert len(seen) == 1
        record = await task_store.get_task(task["id"])
        assert record["source"] == "external"
        assert not any(
            record[key] for key in ("notify", "follow_up", "inject")
        )
        assert not await task_store.list_notifiable()
        assert seen[0].channel == "a2a"
        assert seen[0].request_context["approval_level"] == "strict"
        assert "External A2A agent" in seen[0].input[0].text_content
        followup = _body(
            "next",
            messageId="job-2",
            contextId=task["contextId"],
        )
        result, retry = await asyncio.gather(
            client.post("/message:send", json=followup),
            client.post("/message:send", json=followup),
        )
        assert retry.json() == result.json()
        assert len(seen) == 2
        assert result.json()["task"]["contextId"] == task["contextId"]
        assert seen[1].session_id == seen[0].session_id
        page = (await client.get("tasks?pageSize=1")).json()
        assert page["totalSize"] == 2
        assert "artifacts" not in page["tasks"][0]
        page = await client.get(
            "tasks",
            params={
                "pageToken": page["nextPageToken"],
                "includeArtifacts": True,
            },
        )
        assert page.json()["tasks"] == [task]


async def test_pagination_survives_a_task_leaving_the_filter(
    client,
    console_workspace,
):
    async def stream(_payload):
        await asyncio.Event().wait()
        yield _reply("unexpected")

    console_workspace.stream_query = stream
    async with asyncio.timeout(5):
        for message_id in ("first", "second"):
            body = _body(messageId=message_id)
            body["configuration"] = {"returnImmediately": True}
            result = await client.post("/message:send", json=body)
            assert result.status_code == 200, result.text
        params = {"status": "TASK_STATE_WORKING", "pageSize": 1}
        page = (await client.get("tasks", params=params)).json()
        assert page["totalSize"] == 2
        task_id = page["tasks"][0]["id"]
        cancelled = await client.post(f"tasks/{task_id}:cancel")
        assert cancelled.status_code == 200
        params["pageToken"] = page["nextPageToken"]
        result = await client.get("tasks", params=params)
        assert result.status_code == 200, result.text
        remaining = result.json()
        assert remaining["totalSize"] == 1
        assert remaining["tasks"][0]["id"] != task_id
        assert not remaining["nextPageToken"]
        params["pageToken"] = "invalid"
        assert (await client.get("tasks", params=params)).status_code == 400


async def test_cancellation_and_task_access_are_bound_to_one_credential(
    client,
    console_workspace,
):
    entered = asyncio.Event()
    stopped = asyncio.Event()

    async def stream(_payload):
        entered.set()
        try:
            await asyncio.Event().wait()
            yield _reply("unexpected")
        finally:
            stopped.set()

    console_workspace.stream_query = stream
    body = _body()
    body["configuration"] = {"returnImmediately": True}
    async with asyncio.timeout(5):
        task = (await client.post("/message:send", json=body)).json()["task"]
        await entered.wait()
        assert task["status"]["state"] == "TASK_STATE_WORKING"
        path = f"tasks/{task['id']}"
        other = {"Authorization": f"Bearer {auth.create_token('alice')}"}
        assert (await client.get(path, headers=other)).status_code == 404
        assert (await client.get("tasks", headers=other)).json()["tasks"] == []
        for action in (":cancel", ":subscribe"):
            denied = await client.post(path + action, headers=other)
            assert denied.status_code == 404
            reason = denied.json()["error"]["details"][0]["reason"]
            assert reason == "TASK_NOT_FOUND"
        denied = await client.post(
            "/message:send",
            headers=other,
            json=_body(contextId=task["contextId"]),
        )
        assert denied.status_code == 404
        assert not stopped.is_set()
        result = await client.post(path + ":cancel")
        assert result.json()["status"]["state"] == "TASK_STATE_CANCELED"
        await stopped.wait()
        token = client.headers["Authorization"].split()[1]
        assert auth.revoke_token(token)
        assert (await client.get(path)).status_code == 401


async def test_stream_and_protocol_errors(client, console_workspace):
    card = await client.get("https://host/.well-known/agent-card.json")
    [interface] = card.json()["supportedInterfaces"]
    assert interface == {
        "url": "https://host/api/a2a",
        "protocolBinding": "HTTP+JSON",
        "protocolVersion": "1.0",
    }
    unsupported = await client.post(
        "/message:send",
        json=_body(),
        headers={"A2A-Version": "0.3"},
    )
    assert unsupported.status_code == 400
    for body in (
        _body(parts=[{"url": "https://example.org"}]),
        _body(role="ROLE_AGENT"),
        _body(taskId="another"),
        {**_body(), "configuration": {"taskPushNotificationConfig": {}}},
    ):
        invalid = await client.post("/message:send", json=body)
        assert invalid.status_code == 400
    assert (await client.get("tasks")).json()["totalSize"] == 0

    async def stream(_payload):
        yield _reply("done")

    console_workspace.stream_query = stream
    async with asyncio.timeout(5):
        response = await client.post("/message:stream", json=_body())
        events = [
            json.loads(line[5:])
            for line in response.iter_lines()
            if line.startswith("data:")
        ]
        task = events[0]["task"]
        if task["status"]["state"] == "TASK_STATE_WORKING":
            assert events[1]["artifactUpdate"]["taskId"] == task["id"]
            assert events[1]["artifactUpdate"]["artifact"]["parts"] == [
                {"text": "done"},
            ]
            assert events[2]["statusUpdate"]["status"]["state"] == (
                "TASK_STATE_COMPLETED"
            )
        else:
            assert task["status"]["state"] == "TASK_STATE_COMPLETED"
            assert task["artifacts"][0]["parts"] == [{"text": "done"}]


def test_cli_submits_and_finds_the_same_task(
    app,
    console_workspace,
    monkeypatch,
):
    async def stream(_payload):
        yield _reply("done")

    console_workspace.stream_query = stream
    monkeypatch.setenv("QWENPAW_A2A_TOKEN", auth.create_token("alice"))
    monkeypatch.setattr(
        a2a_cmd,
        "api_client",
        lambda url: TestClient(app, base_url=url),
    )
    runner = CliRunner()

    def run(*args):
        result = runner.invoke(
            a2a_cmd.a2a_group,
            ["--url", "https://host/api/a2a", *args],
        )
        assert result.exit_code == 0, result.output
        return json.loads(result.output)

    assert run("card")["capabilities"]["streaming"]
    task = run("send", "hello", "--wait")["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert run("get", task["id"]) == task
    assert task.pop("artifacts")[0]["parts"] == [{"text": "done"}]
    assert run("list")["tasks"] == [task]
