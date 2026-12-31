# -*- coding: utf-8 -*-
"""Submit, withdraw, pause and resume input through the Console HTTP API."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentscope.message import Msg, TextBlock
from agentscope.state import AgentState
from fastapi import BackgroundTasks, FastAPI
from httpx import ASGITransport, AsyncClient, HTTPStatusError

from qwenpaw.app.chats import api as chats_api
from qwenpaw.app.chats.api import get_chat
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import SessionSource
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.app.routers import console
from qwenpaw.app.sessions import SessionRegistry
from qwenpaw.app.workspace.workspace import Workspace
from tests.unit.runtime.steering_support import consume_steer_events

from qwenpaw.runtime.console_turn_state import CLIENT_ID
from qwenpaw.runtime.steering_history import authored_corrections

from qwenpaw.schemas import AgentResponse, Event, RunStatus

DONE = Event(object="response", status=RunStatus.Completed)


@asynccontextmanager
async def console_chat(
    tmp_path,
    monkeypatch,
    stream,
    cancel_tools=None,
    source=SessionSource.chat,
):
    manager = ChatManager(repo=JsonChatRepository(tmp_path / "chats.json"))
    chat = await manager.get_or_create_chat(
        "chat",
        "user",
        "console",
        source=source,
    )
    channel = SimpleNamespace(channel="console", stream_one=stream)
    workspace = SimpleNamespace(
        workspace_dir=tmp_path,
        agent_id="test",
        _manager=None,
        sessions=SessionRegistry(),
        chat_manager=manager,
        config=SimpleNamespace(backend="qwenpaw"),
        chat_harness=AsyncMock(return_value="qwenpaw"),
        backend_runtime=SimpleNamespace(approval_capabilities=lambda _: None),
        channel_manager=SimpleNamespace(
            get_channel=AsyncMock(return_value=channel),
        ),
    )
    workspace.deliver = Workspace.deliver.__get__(workspace)
    monkeypatch.setattr(
        console,
        "get_agent_for_request",
        AsyncMock(return_value=workspace),
    )
    app = FastAPI()
    app.include_router(console.router)
    app.include_router(chats_api.router)
    app.dependency_overrides[chats_api.get_workspace] = lambda: workspace
    app.dependency_overrides[chats_api.get_chat_manager] = lambda: manager
    if cancel_tools is not None:
        app.state.app_services = SimpleNamespace(
            tool_coordinator=SimpleNamespace(
                cancel_running_for_session=cancel_tools,
            ),
        )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        try:
            async with asyncio.timeout(5):
                yield client, workspace, chat
        finally:
            await asyncio.wait_for(
                Workspace.cancel_active_requests(workspace),
                2,
            )


@pytest.mark.asyncio
async def test_console_operator_owns_subscriptions(tmp_path, monkeypatch):
    from qwenpaw.app.subscriptions import EventService
    from qwenpaw.plugins.events import EventSpec

    async with console_chat(tmp_path, monkeypatch, None) as (
        client,
        workspace,
        chat,
    ):
        service = EventService(tmp_path / "events.db")
        service.register("plugin:feed", EventSpec("market.alert", {}))
        workspace.app_services = SimpleNamespace(events=service)
        path = f"/console/chat/{chat.id}/subscriptions"
        spec = {
            "source": "plugin:feed",
            "topic": "market.alert",
            "mode": "follow_up",
        }
        response = await client.post(
            path,
            json=spec,
            headers={"X-QwenPaw-Task-Caller": "untrusted"},
        )
        assert response.status_code == 403
        created = await client.post(path, json=spec)
        created.raise_for_status()
        assert (await client.get(path)).json()["subscriptions"] == [
            created.json(),
        ]
        key = created.json()["id"]
        assert (await client.delete(f"{path}/{key}")).is_success
        assert (await client.get(path)).json()["subscriptions"] == []


async def submit(client, chat_id, text, input_id, **options):
    response = await client.post(
        "/console/chat/input",
        json={
            "chat_id": chat_id,
            "input_id": input_id,
            "input": [
                {"role": "user", "content": [{"type": "text", "text": text}]},
            ],
            **options,
        },
    )
    response.raise_for_status()
    return response.json()


async def read_receipt(client, chat_id, input_id):
    response = await client.post(
        f"/console/chat/queue/{chat_id}/receipts",
        json=[input_id],
    )
    response.raise_for_status()
    [receipt] = response.json()
    return receipt


@pytest.mark.parametrize(
    ("next_level", "source"),
    [
        ("off", SessionSource.chat),
        ("STRICT", SessionSource.chat),
        (None, SessionSource.chat),
        ("off", SessionSource.subagent),
    ],
)
async def test_console_steering_preserves_run_approval(
    tmp_path,
    monkeypatch,
    next_level,
    source,
):
    finish = asyncio.Event()
    executed = []

    async def stream(request):
        executed.append(request.request_context.get("approval_level"))
        await finish.wait()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream, source=source) as (
        client,
        workspace,
        chat,
    ):
        first = await submit(
            client,
            chat.id,
            "check",
            "a",
            approval_level="OFF",
        )
        second = await submit(
            client,
            chat.id,
            "run a tool",
            "b",
            approval_level=next_level,
        )
        assert second["disposition"] == (
            "steer_accepted" if next_level == "off" else "followup_queued"
        )
        if next_level == "off":
            assert second["run_id"] == first["run_id"]
        finish.set()
        assert await workspace.sessions.wait_all_done(1)
        assert executed == ["OFF", next_level]


async def test_console_inject_waits_for_a_turn_and_rechecks_access(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.app.chats.transcript import TranscriptStore

    release = asyncio.Event()

    async def stream(request):
        await release.wait()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream) as (
        client,
        workspace,
        chat,
    ):

        async def inject(text, event="build", **options):
            return await submit(
                client,
                chat.id,
                text,
                event,
                intent="inject",
                **options,
            )

        first = await inject("build passed")
        assert first["status"] == "pending" and first["run_id"] is None
        assert await inject("build passed") == first
        assert workspace.sessions.active_run(chat.id) is None
        assert not (await client.get(f"/console/chat/queue/{chat.id}")).json()
        with pytest.raises(HTTPStatusError) as changed:
            await inject("changed")
        assert changed.value.response.status_code == 409
        for option in ({"approval_level": "off"}, {"expected_run_id": "x"}):
            with pytest.raises(HTTPStatusError) as denied:
                await inject("blocked", **option)
            assert denied.value.response.status_code == 422

        await submit(client, chat.id, "inspect", "question")
        run = workspace.sessions.active_run(chat.id)
        store = TranscriptStore(tmp_path / "chat.db")
        try:
            inbox = await start_recording(run, store)
            inbox.agent.model = SimpleNamespace(context_size=65536)
            assert await inbox.apply_context()
            assert len(inbox.agent.state.context) == 1
            assert "build passed" in str(inbox.agent.state.context)
            assert not inbox.envelope.response.output
            await inject("revoked", "late")
            await workspace.chat_manager.archive_chat(chat.id)
            assert not await inbox.apply_context()
            assert "revoked" not in str(inbox.agent.state.context)
            with pytest.raises(HTTPStatusError) as archived:
                await inject("another", "archived")
            assert archived.value.response.status_code == 404
        finally:
            release.set()
            await workspace.sessions.wait_all_done(1)
            store.close()


async def test_console_input_id_retries_require_same_submission(
    tmp_path,
    monkeypatch,
):
    release = asyncio.Event()
    executed = []

    async def stream(request):
        executed.append(request.input[0].content[0].text)
        await release.wait()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream) as (
        client,
        workspace,
        chat,
    ):
        await submit(client, chat.id, "working", "a")
        first = await submit(client, chat.id, "original", "b")
        assert first["disposition"] == "steer_accepted"
        assert await submit(client, chat.id, "original", "b") == first
        for text, approval in [("changed", None), ("original", "STRICT")]:
            with pytest.raises(HTTPStatusError) as conflict:
                await submit(
                    client,
                    chat.id,
                    text,
                    "b",
                    approval_level=approval,
                )
            assert conflict.value.response.status_code == 409
            assert conflict.value.response.json() == {
                "detail": "idempotency_conflict",
            }
        release.set()
        assert await workspace.sessions.wait_all_done(1)
        assert executed == ["working", "original"]
        receipt = await submit(client, chat.id, "original", "b")
        assert receipt["status"] == "completed"
        assert await workspace.sessions.wait_all_done(1)
        assert executed == ["working", "original"]


@pytest.mark.parametrize("batch", [False, True])
async def test_delete_chat_cancels_reserved_send_now(
    tmp_path,
    monkeypatch,
    batch,
):
    entered, cleanup, finish = (asyncio.Event() for _ in range(3))
    finish_tools, removing, finish_removal = (
        asyncio.Event() for _ in range(3)
    )
    executed = []

    async def stream(request):
        text = request.input[0].content[0].text
        executed.append(text)
        if text == "old":
            try:
                entered.set()
                await asyncio.Event().wait()
            finally:
                cleanup.set()
                await finish.wait()
        yield DONE

    async def cancel_tools(*args, **kwargs):
        await finish_tools.wait()
        return 0

    async with console_chat(tmp_path, monkeypatch, stream, cancel_tools) as (
        client,
        workspace,
        chat,
    ):
        manager = workspace.chat_manager
        remove = manager.delete_chats

        async def hold_removal(chat_ids):
            removing.set()
            await finish_removal.wait()
            return await remove(chat_ids)

        monkeypatch.setattr(manager, "delete_chats", hold_removal)
        monkeypatch.setattr(
            chats_api.CHECKPOINT_RUNTIME,
            "delete_session_checkpoints",
            AsyncMock(),
        )
        await submit(client, chat.id, "old", "old")
        await entered.wait()
        old_run = workspace.sessions.active_run(chat.id)
        cancel = old_run.cancel
        deletion_requested = asyncio.Event()

        def observe_cancel(reason):
            cancel(reason)
            if reason == "agent":
                deletion_requested.set()

        monkeypatch.setattr(old_run, "cancel", observe_cancel)
        await submit(
            client,
            chat.id,
            "selected",
            "selected",
            intent="follow_up",
        )
        async with asyncio.TaskGroup() as group:
            sending = group.create_task(
                client.post(
                    f"/console/chat/queue/{chat.id}/resume?input_id=selected&scope=input",
                ),
            )
            await cleanup.wait()
            delete = (
                chats_api.batch_delete_chats([chat.id], manager, workspace)
                if batch
                else chats_api.delete_chat(chat.id, manager, workspace)
            )
            deleting = group.create_task(delete)
            try:
                await asyncio.wait_for(deletion_requested.wait(), 2)
                assert not removing.is_set()
                finish.set()
                finish_tools.set()
                await removing.wait()
                late = await submit(client, chat.id, "after delete", "late")
                assert (late["disposition"], late["reason"]) == (
                    "rejected",
                    "unknown_session",
                )
                finish_removal.set()
                assert await deleting == {"deleted": True}
            finally:
                finish.set()
                finish_tools.set()
                finish_removal.set()

        assert sending.result().status_code == 200
        assert (
            workspace.sessions.console_receipt(chat, "selected").status
            == "cancelled"
        )
        assert await manager.get_chat(chat.id) is None
        assert not workspace.sessions.active_payloads(chat.id)
        assert executed == ["old"]


@pytest.mark.parametrize("intent", ["auto", "follow_up"])
async def test_late_console_input_stays_parked_after_stop_and_reappears_on_reload(
    tmp_path,
    monkeypatch,
    intent,
):
    old_entered, resumed, release = (asyncio.Event() for _ in range(3))
    executed = []

    async def stream(request):
        text = request.input[0].content[0].text
        executed.append(text)
        if text == "price":
            old_entered.set()
            await asyncio.Event().wait()
        elif text == "warranty":
            resumed.set()
            await release.wait()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream) as (
        client,
        workspace,
        chat,
    ):
        first = await submit(client, chat.id, "price", "price")
        await old_entered.wait()
        stop = await client.post(
            "/console/chat/stop",
            params={"chat_id": chat.id},
        )
        assert stop.json()["stopped"]
        late = await submit(
            client,
            chat.id,
            "warranty",
            "late",
            intent=intent,
            submitted_during_run_id=first["run_id"],
        )
        assert (
            await submit(
                client,
                chat.id,
                "warranty",
                "late",
                intent=intent,
                submitted_during_run_id=first["run_id"],
            )
            == late
        )
        assert late["status"] == "paused"
        assert workspace.sessions.active_run(chat.id) is None
        assert (await submit(client, chat.id, "new question", "new"))[
            "disposition"
        ] == "started"
        assert await workspace.sessions.wait_all_done(1)
        assert executed == ["price", "new question"]

        endpoint = (
            f"/console/chat/queue/{chat.id}/resume?input_id=late&scope=queue"
        )
        response = await client.post(endpoint)
        response.raise_for_status()
        await resumed.wait()
        try:
            monkeypatch.setattr(
                "qwenpaw.config.config.load_agent_config_async",
                AsyncMock(return_value=SimpleNamespace(backend="qwenpaw")),
            )
            persisted = {
                "agent": {"state": AgentState(context=[]).model_dump()},
            }
            session = SimpleNamespace(
                get_session_state_dict=AsyncMock(return_value=persisted),
            )

            async def history():
                return await get_chat(
                    chat.id,
                    background_tasks=BackgroundTasks(),
                    mgr=workspace.chat_manager,
                    session=session,
                    workspace=workspace,
                )

            def questions(result):
                return [
                    message.content[0].text
                    for message in result.messages
                    if message.role == "user"
                ]

            result = await history()
            assert result.status == "running"
            assert questions(result) == ["warranty"]
            persisted["agent"]["state"] = AgentState(
                context=[
                    Msg(
                        name="user",
                        content=[TextBlock(text="warranty")],
                        role="user",
                        metadata={CLIENT_ID: "late"},
                    ),
                ],
            ).model_dump()
            assert questions(await history()) == ["warranty"]
        finally:
            release.set()
        assert await workspace.sessions.wait_all_done(1)
        assert executed == ["price", "new question", "warranty"]


@pytest.mark.parametrize(
    "action",
    ["resume_all", "resume_next", "send_selected", "shutdown"],
)
async def test_stop_preserves_queued_input_until_user_action(
    tmp_path,
    monkeypatch,
    action,
):
    executed = []
    entered, release = asyncio.Event(), asyncio.Event()
    new_turn = asyncio.Event()

    async def stream(request):
        text = request.input[0].content[0].text
        executed.append(text)
        if text == "price":
            entered.set()
            await asyncio.Event().wait()  # Stop cancels this answer.
        if text == "new question":
            new_turn.set()
            await release.wait()
        if text == "delivery" and action == "send_selected":
            await release.wait()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream) as (
        client,
        workspace,
        chat,
    ):
        sessions = workspace.sessions
        for text in ("price", "remove", "warranty", "delivery", "returns"):
            await submit(client, chat.id, text, text, intent="follow_up")
        await entered.wait()
        stop = await client.post(
            "/console/chat/stop",
            params={"chat_id": chat.id},
        )
        assert stop.json()["stopped"]
        assert executed == ["price"]
        assert await sessions.snapshot_active_tasks() == {}
        assert (await sessions.get_global_status())["running_task_count"] == 0
        assert await sessions.wait_all_done(1)
        assert (await read_receipt(client, chat.id, "warranty"))[
            "status"
        ] == "paused"
        assert (
            await client.delete(
                f"/console/chat/input/{chat.id}?input_id=remove&discard=true",
            )
        ).json()["status"] == "deleted"

        if action == "shutdown":
            await Workspace.cancel_active_requests(workspace)
            assert (await read_receipt(client, chat.id, "warranty"))[
                "status"
            ] == "cancelled"
            assert not sessions.active_payloads(chat.id)
            assert (
                await client.post(
                    f"/console/chat/queue/{chat.id}/resume?input_id=warranty",
                )
            ).status_code == 409
            assert executed == ["price"]
            return

        if action == "send_selected":
            url = f"/console/chat/queue/{chat.id}/resume?input_id=delivery&scope=input"
            async with asyncio.TaskGroup() as group:
                first = group.create_task(client.post(url))
                retry = group.create_task(client.post(url))
            assert (
                first.result().status_code == retry.result().status_code == 200
            )
            assert (
                first.result().json()["run_id"]
                == retry.result().json()["run_id"]
            )
            release.set()
            assert await sessions.wait_all_done(2)
            for key in ("warranty", "returns"):
                receipt = await read_receipt(client, chat.id, key)
                assert (receipt["input_id"], receipt["status"]) == (
                    key,
                    "paused",
                )

            expected, remaining = ["price", "delivery"], "warranty"
        else:
            current = await submit(client, chat.id, "new question", "new")
            await asyncio.wait_for(new_turn.wait(), 2)
            assert executed == ["price", "new question"]
            assert (await read_receipt(client, chat.id, "warranty"))[
                "status"
            ] == "paused"
            scope = "next" if action == "resume_next" else "queue"
            url = f"/console/chat/queue/{chat.id}/resume?input_id=warranty&scope={scope}"
            assert (await client.post(url)).json()["status"] == "pending"
            if scope == "next":
                assert (await client.post(url)).json()["status"] == "pending"
                assert (await read_receipt(client, chat.id, "delivery"))[
                    "status"
                ] == "paused"
            assert sessions.active_run(chat.id).run_id == current["run_id"]
            release.set()
            assert await sessions.wait_all_done(2)
            expected, remaining = [
                "price",
                "new question",
                "warranty",
            ], "delivery"
            if action == "resume_all":
                assert executed == [*expected, remaining, "returns"]
                return

        assert executed == expected
        assert (
            await client.post(
                f"/console/chat/queue/{chat.id}/resume?input_id={remaining}",
            )
        ).status_code == 200
        assert await sessions.wait_all_done(2)
        assert executed == [*expected, remaining, "returns"]
        assert (
            await client.post(
                f"/console/chat/queue/{chat.id}/resume?input_id=warranty",
            )
        ).status_code == 409


async def test_paused_inputs_follow_the_chat_to_a_replacement_workspace(
    tmp_path,
    monkeypatch,
):
    entered = asyncio.Event()
    original = []
    resumed = []

    async def original_stream(request):
        original.append(request.input[0].content[0].text)
        entered.set()
        await asyncio.Event().wait()
        yield DONE

    async def replacement_stream(request):
        resumed.append(request.input[0].content[0].text)
        yield DONE

    async with console_chat(tmp_path, monkeypatch, original_stream) as (
        client,
        workspace,
        chat,
    ):
        queued = ["warranty", "delivery"]
        await submit(client, chat.id, "compare prices", "current")
        await entered.wait()
        expected = {
            text: await submit(client, chat.id, text, text, intent="follow_up")
            for text in queued
        }
        replacement = SimpleNamespace(**vars(workspace))
        replacement.channel_manager = SimpleNamespace(
            get_channel=AsyncMock(
                return_value=SimpleNamespace(
                    channel="console",
                    stream_one=replacement_stream,
                ),
            ),
        )
        replacement.deliver = Workspace.deliver.__get__(replacement)
        replacement._manager = workspace._manager = SimpleNamespace(
            get_loaded_agent=lambda _agent_id: replacement,
        )
        monkeypatch.setattr(
            console,
            "get_agent_for_request",
            AsyncMock(return_value=replacement),
        )
        pause = await client.post(f"/console/chat/queue/{chat.id}/pause")
        assert pause.json() == queued
        assert (
            workspace.sessions.active_run(chat.id).request.owner is workspace
        )
        stop = await client.post(
            "/console/chat/stop",
            params={"chat_id": chat.id},
        )
        assert stop.json()["stopped"]

        await Workspace.cancel_active_requests(workspace)

        try:
            for text in queued:
                receipt = await read_receipt(client, chat.id, text)
                assert receipt["status"] == "paused"
                assert receipt["input_id"] == expected[text]["input_id"]
                assert receipt["sequence"] == expected[text]["sequence"]
            assert resumed == []
            response = await client.post(
                f"/console/chat/queue/{chat.id}/resume?input_id=warranty&scope=queue",
            )
            assert response.status_code == 200
            assert await replacement.sessions.wait_all_done(2)
            assert original == ["compare prices"]
            assert resumed == queued
        finally:
            await asyncio.wait_for(
                Workspace.cancel_active_requests(replacement),
                2,
            )


async def start_recording(run, store):
    """Connect the HTTP test stream to the real recorder and output envelope."""
    from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
    from qwenpaw.runtime.envelope import Envelope

    control = run.inbox
    request = run.request.payload
    control.recorder = TranscriptRecorder(store=store, request=request)
    await control.recorder.start()
    control.agent = SimpleNamespace(
        name="test",
        state=AgentState(),
        react_config=SimpleNamespace(max_iters=10),
    )
    control.envelope = Envelope(request.session_id)
    return control


@pytest.fixture
def reasoning_boundary(tmp_path, monkeypatch):
    """Expose the interval between reading an input and committing it."""
    from qwenpaw.app.chats.transcript import TranscriptStore

    from qwenpaw.runtime import steer

    store = TranscriptStore(tmp_path / "inputs.db")

    @asynccontextmanager
    async def open_boundary(run):
        control = await start_recording(run, store)

        entered, release = asyncio.Event(), asyncio.Event()
        prepare = steer._context_messages

        async def blocked(*args):
            entered.set()
            await release.wait()
            return await prepare(*args)

        monkeypatch.setattr(steer, "_context_messages", blocked)
        task = asyncio.create_task(consume_steer_events(control))

        async def commit():
            release.set()
            return await asyncio.wait_for(task, 2)

        try:
            await asyncio.wait_for(entered.wait(), 2)
            yield commit
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    yield open_boundary
    store.close()


async def test_pause_parks_waiting_inputs_without_stopping_the_current_reply(
    reasoning_boundary,
    tmp_path,
    monkeypatch,
):
    executed = []
    release = asyncio.Event()

    async def stream(request):
        text = request.input[0].content[0].text
        executed.append(text)
        if text == "compare":
            await release.wait()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream) as (
        client,
        workspace,
        chat,
    ):
        queue = f"/console/chat/queue/{chat.id}"
        pause = f"{queue}/pause"
        sessions = workspace.sessions
        assert (await client.post(pause)).json() == []
        await submit(client, chat.id, "compare", "first")
        run = sessions.active_run(chat.id)
        input_id = "provider/price"
        resume = f"/console/chat/queue/{chat.id}/resume"
        auto = await submit(
            client,
            chat.id,
            "price",
            input_id,
            input=[
                {
                    "role": "user",
                    "metadata": {"private": "never project"},
                    "content": [
                        {"type": "text", "text": "price"},
                        {"type": "image", "image_url": "/chart.png"},
                        {
                            "type": "file",
                            "file_url": "/bill.pdf",
                            "file_name": "bill.pdf",
                        },
                    ],
                },
            ],
        )
        assert auto["disposition"] == "steer_accepted"
        await submit(
            client,
            chat.id,
            "delivery",
            "delivery",
            intent="follow_up",
        )
        await submit(
            client,
            chat.id,
            "pinned",
            "pinned",
            expected_run_id=run.run_id,
        )

        rows = (await client.get(queue)).json()
        assert [row["input_id"] for row in rows] == [input_id, "delivery"]
        assert rows[0]["text"] == "price"
        assert "never project" not in json.dumps(rows)
        assert rows[0]["attachments"] == [
            {"url": "/chart.png", "type": "image/*", "name": None},
            {"url": "/bill.pdf", "type": None, "name": "bill.pdf"},
        ]
        assert rows[0]["status"] == "pending"
        assert (await client.post(pause)).json() == [input_id, "delivery"]
        async with reasoning_boundary(run):
            pinned = await read_receipt(client, chat.id, "pinned")
            assert pinned["status"] == "claimed"
            assert sessions.active_run(chat.id) is run and not run.stopping
            assert (
                await client.post(
                    resume,
                    params={"input_id": input_id, "scope": "next"},
                )
            ).json()["status"] == "pending"
            assert (await client.post(pause)).json() == [input_id, "delivery"]
        release.set()
        assert await sessions.wait_all_done(2)
        assert executed == ["compare"]
        assert (await client.post(pause)).json() == [input_id, "delivery"]
        # A different browser saw only the second row. Its Resume must
        # not release either row until the user sees the actual queue.
        stale = await client.post(
            resume,
            params={"input_id": "delivery"},
            json=["delivery"],
        )
        assert stale.status_code == 412
        assert not sessions.active_run(chat.id)
        rows = (await client.get(queue)).json()
        assert [(row["input_id"], row["status"]) for row in rows] == [
            (input_id, "paused"),
            ("delivery", "paused"),
        ]
        assert (
            await client.post(
                resume,
                params={"input_id": input_id},
                json=[input_id, "delivery"],
            )
        ).status_code == 200
        assert await sessions.wait_all_done(2)
        assert executed == ["compare", "price", "delivery"]
        assert (await client.get(queue)).json() == []
        assert (await client.post(pause)).json() == []


async def test_pausing_one_chat_does_not_delay_another_chats_followup(
    tmp_path,
    monkeypatch,
):
    executed = []
    release_a = asyncio.Event()
    release_b = asyncio.Event()
    followed_up_b = asyncio.Event()

    async def stream(request):
        text = request.input[0].content[0].text
        executed.append(text)
        if text == "start A":
            await release_a.wait()
        elif text == "start B":
            await release_b.wait()
        elif text == "follow up B":
            followed_up_b.set()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream) as (
        client,
        workspace,
        first,
    ):
        second = await workspace.chat_manager.get_or_create_chat(
            "other-chat",
            "user",
            "console",
        )
        for chat, label in ((first, "A"), (second, "B")):
            await submit(client, chat.id, f"start {label}", "start")
            await submit(
                client,
                chat.id,
                f"follow up {label}",
                "same-id",
                intent="follow_up",
            )
        assert len(await workspace.sessions.snapshot_active_tasks()) == 2
        pause = await client.post(f"/console/chat/queue/{first.id}/pause")
        pause.raise_for_status()
        assert pause.json() == ["same-id"]
        retry = await submit(
            client,
            second.id,
            "follow up B",
            "same-id",
            intent="follow_up",
        )
        assert retry["status"] == "pending"

        release_b.set()
        await followed_up_b.wait()
        assert workspace.sessions.active_run(first.id) is not None
        release_a.set()
        assert await workspace.sessions.wait_all_done(2)
        assert set(executed[:-1]) == {"start A", "start B"}
        assert executed[-1:] == ["follow up B"]
        resumed = await client.post(
            f"/console/chat/queue/{first.id}/resume?input_id=same-id",
        )
        assert resumed.status_code == 200
        assert await workspace.sessions.wait_all_done(2)
        assert executed[2:] == ["follow up B", "follow up A"]


async def test_withdraw_before_model_read_and_retry_after_run_ends(
    reasoning_boundary,
    tmp_path,
    monkeypatch,
):
    executed = []
    entered, release = asyncio.Event(), asyncio.Event()
    following, finish = asyncio.Event(), asyncio.Event()

    async def stream(request):
        text = request.input[0].content[0].text
        executed.append(text)
        if text == "compare":
            entered.set()
            await release.wait()
        elif text == "maximum budget":
            following.set()
            await finish.wait()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream) as (
        client,
        workspace,
        chat,
    ):
        sessions = workspace.sessions
        endpoint = f"/console/chat/input/{chat.id}"
        first = await submit(client, chat.id, "compare", "first")
        await entered.wait()
        run_id = first["run_id"]
        run = sessions.active_run(chat.id)
        correction = await submit(
            client,
            chat.id,
            "maximum budget",
            "correction",
        )
        assert (correction["disposition"], correction["run_id"]) == (
            "steer_accepted",
            run_id,
        )
        await submit(client, chat.id, "include tax", "tax")
        target = {"intent": "steer", "expected_run_id": run_id}
        await submit(
            client,
            chat.id,
            "only in this reply",
            "targeted",
            **target,
        )
        withdrawn_id = "provider/42"
        await submit(client, chat.id, "old warranty request", withdrawn_id)
        for _ in range(2):
            response = await client.delete(
                endpoint,
                params={"input_id": withdrawn_id},
            )
            assert response.status_code == 200
            assert response.json()["status"] == "withdrawn"

        async with reasoning_boundary(run):
            assert (
                await client.post(f"/console/chat/queue/{chat.id}/pause")
            ).json() == []
            assert (
                await client.delete(f"{endpoint}?input_id=correction")
            ).status_code == 409
            receipts = await client.post(
                f"/console/chat/queue/{chat.id}/receipts",
                json=[
                    "correction",
                    "tax",
                    withdrawn_id,
                    "missing",
                    "targeted",
                ],
            )
            assert [r["status"] if r else None for r in receipts.json()] == [
                "claimed",
                "claimed",
                "withdrawn",
                None,
                "claimed",
            ]
            assert not run.stopping
        await run.inbox.close()
        # The HTTP reader may poll while this reply is still closing.
        assert (await read_receipt(client, chat.id, "correction"))[
            "status"
        ] == "pending"
        assert (await read_receipt(client, chat.id, "targeted"))[
            "status"
        ] == "pending"
        assert executed == ["compare"]
        release.set()
        await following.wait()
        # Uncommitted ordinary inputs can run independently. The targeted
        # input must stay with its original run.
        queue = f"/console/chat/queue/{chat.id}"
        assert [r["input_id"] for r in (await client.get(queue)).json()] == [
            "tax",
        ]
        tax = await read_receipt(client, chat.id, "tax")
        assert tax["disposition"] == "followup_queued"
        assert tax["status"] == "pending" and tax["run_id"] is None
        inbox = sessions.active_run(chat.id).inbox
        assert inbox.has_follow_up()
        withdrawn = await client.delete(f"{endpoint}?input_id=tax")
        assert withdrawn.json()["status"] == "withdrawn"
        assert not inbox.has_follow_up()
        finish.set()
        assert await sessions.wait_all_done(2)

        settled = await read_receipt(client, chat.id, "correction")
        assert (
            settled["status"],
            settled["disposition"],
        ) == ("completed", "followup_queued")
        assert settled["run_id"] and settled["run_id"] != run_id
        assert (await read_receipt(client, chat.id, withdrawn_id))[
            "status"
        ] == "withdrawn"
        targeted = await read_receipt(client, chat.id, "targeted")
        assert (targeted["status"], targeted["run_id"]) == (
            "unconsumed",
            run_id,
        )
        assert (
            await submit(client, chat.id, "maximum budget", "correction")
            == settled
        )
        stale = await submit(
            client,
            chat.id,
            "late correction",
            "late",
            **target,
        )
        assert stale["reason"] == "stale_run"
        assert executed == ["compare", "maximum budget"]

        late_auto = await submit(
            client,
            chat.id,
            "price too",
            "late-auto",
            submitted_during_run_id=run_id,
        )
        assert late_auto["disposition"] == "started"
        assert await sessions.wait_all_done(1)
        assert executed == ["compare", "maximum budget", "price too"]


@pytest.mark.parametrize("intent", ["auto", "follow_up", "steer"])
async def test_send_now_reserves_the_selected_waiting_input(
    tmp_path,
    monkeypatch,
    intent,
):
    executed = []
    partial = 'data: {"object":"content","text":"old partial"}\n\n'
    entered, selected_started, release = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )

    async def stream(request):
        text = request.input[0].content[0].text
        executed.append(text)
        if text == "price":
            yield partial
            entered.set()
            await asyncio.Event().wait()
        elif text == "delivery":
            selected_started.set()
            await release.wait()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream) as (
        client,
        workspace,
        chat,
    ):
        original = await submit(client, chat.id, "price", "price")
        await entered.wait()
        prefix, previous_stream = await workspace.sessions.attach_materialized(
            chat.id,
        )
        await submit(client, chat.id, "warranty", "warranty")
        receipt = await submit(
            client,
            chat.id,
            "delivery",
            "delivery",
            intent=intent,
            expected_run_id=original["run_id"] if intent == "steer" else None,
        )
        assert receipt["status"] == "pending"
        url = f"/console/chat/queue/{chat.id}/resume?input_id=delivery&scope=input"
        stale = await client.post(
            url,
            params={
                "input_id": "delivery",
                "scope": "input",
                "expected_run_id": "previous",
            },
        )
        assert stale.status_code == 412
        assert (
            workspace.sessions.active_run(chat.id).run_id == original["run_id"]
        )
        url += f"&expected_run_id={original['run_id']}"
        async with asyncio.TaskGroup() as group:
            first = group.create_task(client.post(url))
            repeated = group.create_task(client.post(url))
        assert (
            first.result().status_code == repeated.result().status_code == 200
        )
        accepted = first.result().json()
        assert accepted["disposition"] == "started"
        assert accepted["run_id"] != original["run_id"]
        previous_events = [
            event async for event in previous_stream.events(prefix)
        ]
        assert previous_events[0] == partial
        assert json.loads(previous_events[-1].removeprefix("data: ")) == {
            "object": "response",
            "status": "cancelled",
            "metadata": {"cancel_reason": "send_now"},
        }
        await selected_started.wait()
        assert executed == ["price", "delivery"]
        assert (await read_receipt(client, chat.id, "warranty"))[
            "status"
        ] == "paused"
        release.set()
        assert await workspace.sessions.wait_all_done(2)
        assert (await read_receipt(client, chat.id, "delivery"))[
            "status"
        ] == "completed"
        assert (await client.post(url)).json() == (
            await read_receipt(client, chat.id, "delivery")
        )
        assert (
            await client.post(
                f"/console/chat/queue/{chat.id}/resume?input_id=warranty",
            )
        ).status_code == 200
        assert await workspace.sessions.wait_all_done(2)
        assert executed == ["price", "delivery", "warranty"]


@pytest.mark.parametrize("target", ["original", "starting"])
async def test_second_send_now_joins_the_selected_run(
    target,
    tmp_path,
    monkeypatch,
    reasoning_boundary,
):
    entered, finish = asyncio.Event(), asyncio.Event()
    started = []

    async def stream(request):
        started.append(request.input[0].content[0].text)
        entered.set()
        await finish.wait()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream) as (
        client,
        workspace,
        chat,
    ):
        original = await submit(client, chat.id, "stock", "a")
        await entered.wait()
        entered.clear()
        for key, text in [
            ("b", "dinner"),
            ("c", "vegetarian"),
            ("d", "for two"),
        ]:
            await submit(client, chat.id, text, key, intent="follow_up")

        expected = original["run_id"]

        async def select(key):
            response = await client.post(
                f"/console/chat/queue/{chat.id}/resume",
                params={
                    "input_id": key,
                    "scope": "input",
                    "expected_run_id": expected,
                },
            )
            response.raise_for_status()
            return response.json()

        first = await select("b")
        await entered.wait()
        if target == "starting":
            expected = first["run_id"]
        second = await select("c")
        assert first["run_id"] == second["run_id"]
        assert second["disposition"] == "steer_accepted"
        assert (await select("d"))["run_id"] == first["run_id"]
        # A lost response can cause a retry before either offer is claimed.
        assert await select("c") == second
        run = workspace.sessions.active_run(chat.id)
        async with reasoning_boundary(run) as commit:
            messages = await commit()
        assert [m.content[0].text for m in messages] == [
            "vegetarian",
            "for two",
        ]
        assert (await select("c"))["status"] == "applied"
        finish.set()
        assert await workspace.sessions.wait_all_done(2)
        assert started == ["stock", "dinner"]


@pytest.mark.parametrize(
    "held, source",
    [
        ("pending", SessionSource.chat),
        ("paused", SessionSource.chat),
        # A chat that no user opened in the Console is compared as on main.
        ("pending", SessionSource.subagent),
    ],
)
async def test_send_now_keeps_an_input_whose_chat_changed_its_permission(
    held,
    source,
    tmp_path,
    monkeypatch,
):
    """It is not refused for the permission it was written with.

    The reply it would join runs with another one by now, so the input
    waits for a turn of its own, where the chat decides again.
    """
    entered, finish = asyncio.Event(), asyncio.Event()
    started = []

    async def stream(request):
        started.append(request.input[0].content[0].text)
        # The chat's saved permission decides as each run starts.
        context = {**request.request_context, "approval_level": "OFF"}
        request.request_context = context
        entered.set()
        await finish.wait()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream, source=source) as (
        client,
        workspace,
        chat,
    ):
        own = source == SessionSource.chat
        queue = f"/console/chat/queue/{chat.id}"
        strict = {"approval_level": "STRICT"}
        original = await submit(client, chat.id, "stock", "a", **strict)
        await entered.wait()
        entered.clear()
        for key in ("b", "c"):
            await submit(
                client,
                chat.id,
                key,
                key,
                intent="follow_up",
                **strict,
            )
        # A page that restores an input keeps what it was written for.
        written = {
            "expected_session_backend": "qwenpaw",
            "expected_approval": "inherited",
        }
        [row, _] = (await client.get(queue)).json()
        assert {key: row.get(key) for key in written} == (
            written if own else dict.fromkeys(written)
        )
        if held == "paused":
            assert (await client.post(f"{queue}/pause")).json() == ["b", "c"]

        async def select(key):
            return await client.post(
                f"{queue}/resume",
                params={
                    "input_id": key,
                    "scope": "input",
                    "expected_run_id": original["run_id"],
                },
            )

        first = (await select("b")).json()
        await entered.wait()
        second = await select("c")
        if not own:
            assert second.status_code == 412
            finish.set()
            return
        assert second.json()["disposition"] == "followup_queued"
        assert second.json()["run_id"] != first["run_id"]
        finish.set()
        assert await workspace.sessions.wait_all_done(2)
        assert started == ["stock", "b", "c"]


async def test_send_now_keeps_ownership_when_the_old_run_finishes_during_stop(
    tmp_path,
    monkeypatch,
):
    old_entered, finish_old = asyncio.Event(), asyncio.Event()
    cancelling, finish_tools = asyncio.Event(), asyncio.Event()
    selected_entered, finish_selected = asyncio.Event(), asyncio.Event()
    executed = []
    tool_cancellations = []
    saved = [
        Msg(name="user", content=[TextBlock(text="old")], role="user"),
        Msg(
            name="assistant",
            content=[TextBlock(text="partial answer")],
            role="assistant",
        ),
    ]

    async def stream(request):
        text = request.input[0].content[0].text
        executed.append(text)
        if text == "old":
            yield 'data: {"object":"content","text":"partial answer"}\n\n'
            old_entered.set()
            await finish_old.wait()
            saved[1].content[0].text += " late old text"
            yield 'data: {"object":"content","text":"late old text"}\n\n'
        if text == "selected":
            selected_entered.set()
            await finish_selected.wait()
        yield DONE

    async def cancel_tools(session_id, **kwargs):
        tool_cancellations.append(session_id)
        cancelling.set()
        await finish_tools.wait()
        return 0

    async with console_chat(tmp_path, monkeypatch, stream, cancel_tools) as (
        client,
        workspace,
        chat,
    ):
        sessions = workspace.sessions
        await submit(client, chat.id, "old", "old")
        await old_entered.wait()
        old_run = sessions.active_run(chat.id)
        prefix, old_stream = await sessions.attach_materialized(chat.id)
        await submit(
            client,
            chat.id,
            "selected",
            "selected",
            intent="follow_up",
        )
        url = f"/console/chat/queue/{chat.id}/resume?input_id=selected&scope=input"
        async with asyncio.TaskGroup() as group:
            sending = group.create_task(client.post(url))
            try:
                await cancelling.wait()
                finish_old.set()
                # The old run still owns cleanup; the replacement input already
                # has a reservation and cannot be claimed a second time.
                assert sessions.active_run(chat.id) is old_run
                assert not selected_entered.is_set()
                retry = await client.post(url)
                assert retry.status_code == 200
                assert retry.json()["status"] == "claimed"
                assert retry.json()["run_id"] is None
                # A new submission cannot claim a gap between the two runs.
                later = await submit(
                    client,
                    chat.id,
                    "later",
                    "later",
                    intent="follow_up",
                )
                assert later["disposition"] == "followup_queued"
            finally:
                finish_old.set()
                finish_tools.set()

        assert sending.result().status_code == 200
        assert sending.result().json()["run_id"] != old_run.run_id
        assert (
            sending.result().json()["run_id"]
            == sessions.active_run(chat.id).run_id
        )
        assert tool_cancellations == [chat.session_id]
        old_events = [
            json.loads(event.removeprefix("data: "))
            async for event in old_stream.events(prefix)
        ]
        assert [event["text"] for event in old_events if "text" in event] == [
            "partial answer",
        ]
        assert old_events[-1] == {
            "object": "response",
            "status": "cancelled",
            "metadata": {"cancel_reason": "send_now"},
        }
        await selected_entered.wait()
        assert executed == ["old", "selected"]

        monkeypatch.setattr(
            "qwenpaw.config.config.load_agent_config_async",
            AsyncMock(return_value=SimpleNamespace(backend="qwenpaw")),
        )

        async def get_state(*args):
            return {"agent": {"state": AgentState(context=saved).model_dump()}}

        async def history():
            result = await get_chat(
                chat.id,
                background_tasks=BackgroundTasks(),
                mgr=workspace.chat_manager,
                session=SimpleNamespace(get_session_state_dict=get_state),
                workspace=workspace,
            )
            return [
                (message.role, message.content[0].text)
                for message in result.messages
            ]

        expected_history = [
            ("user", "old"),
            ("assistant", "partial answer"),
            ("user", "selected"),
        ]
        assert await history() == expected_history
        saved.append(
            Msg(
                name="user",
                content=[TextBlock(text="selected")],
                role="user",
                metadata={CLIENT_ID: "selected"},
            ),
        )
        assert await history() == expected_history
        finish_selected.set()
        assert await sessions.wait_all_done(2)
        assert executed == ["old", "selected", "later"]


async def test_send_now_keeps_new_input_out_of_model_if_tool_stop_fails(
    tmp_path,
    monkeypatch,
):
    entered = asyncio.Event()
    executed = []

    async def stream(request):
        executed.append(request.input[0].content[0].text)
        entered.set()
        await asyncio.Event().wait()
        yield DONE

    async def cancel_tools(*args, **kwargs):
        raise RuntimeError("tool stop failed")

    async with console_chat(tmp_path, monkeypatch, stream, cancel_tools) as (
        client,
        workspace,
        chat,
    ):
        await submit(client, chat.id, "old", "old")
        await entered.wait()
        await submit(client, chat.id, "next", "next", intent="follow_up")
        response = await client.post(
            f"/console/chat/queue/{chat.id}/resume?input_id=next&scope=input",
        )
        assert response.status_code == 200
        assert response.json()["reason"] == "previous_stop_failed"
        assert await workspace.sessions.wait_all_done(2)
        receipt = await read_receipt(client, chat.id, "next")
        assert receipt["status"] == "failed"
        assert receipt["reason"] == "previous_stop_failed"
        assert executed == ["old"]


async def test_console_receives_authored_steering_while_the_run_is_active(
    reasoning_boundary,
    tmp_path,
    monkeypatch,
):
    entered, release = asyncio.Event(), asyncio.Event()

    async def stream(request):
        entered.set()
        await release.wait()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream) as (
        client,
        workspace,
        chat,
    ):
        await submit(client, chat.id, "compare stock", "first")
        await entered.wait()
        run = workspace.sessions.active_run(chat.id)
        live = run.events.subscribe()
        await submit(client, chat.id, "only A shares", "correction")
        assert live.empty()
        async with reasoning_boundary(run) as commit:
            assert live.empty()
            response = await client.post(
                f"/console/chat/queue/{chat.id}/resume?input_id=correction&scope=input",
            )
            assert response.status_code == 200
            assert response.json()["status"] == "claimed"
            assert response.json()["run_id"] == run.run_id
            assert not run.stopping
            applied = await commit()
        assert len(applied) == 1
        message = applied[0]
        assert message.role == "user"
        assert message.content[0].text == "only A shares"
        assert message.metadata["input_id"] == "correction"
        assert message.metadata["run_id"] == run.run_id
        saved = run.inbox.agent.state.context[-1]
        assert (
            authored_corrections(saved.metadata)[saved.content[-1].id]["id"]
            == message.id
        )
        assert not run.task.done()
        await run.events.publish_native(message)
        event = json.loads((await live.get()).removeprefix("data: "))
        assert event["object"] == "message" and event["id"] == message.id
        prefix, replay = await workspace.sessions.attach_materialized(chat.id)
        reader = replay.events(prefix)
        assert (
            json.loads((await anext(reader)).removeprefix("data: ")) == event
        )
        await reader.aclose()
        release.set()
        assert await workspace.sessions.wait_all_done(2)


@asynccontextmanager
async def recorded_console_chat(tmp_path, monkeypatch, initial_id="first"):
    from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog

    gate = asyncio.Event()

    async def stream(request):
        try:
            await gate.wait()
            yield DONE
        finally:
            await request._run_inbox.close()

    store = TranscriptCatalog(tmp_path)
    try:
        async with console_chat(tmp_path, monkeypatch, stream) as (
            client,
            workspace,
            chat,
        ):
            workspace.transcript_store = store
            await submit(client, chat.id, "inspect login", initial_id)
            run = workspace.sessions.active_run(chat.id)
            control = await start_recording(run, store)
            yield client, workspace, chat, control, gate
    finally:
        gate.set()
        store.close()


async def test_chat_deleted_during_receipt_lookup_cannot_restart(
    tmp_path,
    monkeypatch,
):
    async def stream(_):
        pytest.fail("Deleted chat executed")
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream) as (
        client,
        workspace,
        chat,
    ):
        from qwenpaw.app.sessions import registry

        workspace.transcript_store = SimpleNamespace(
            has_applied_input=lambda **kwargs: False,
        )

        async def lookup_during_delete(find, **kwargs):
            async with workspace.sessions.close_chats([chat.id]):
                assert await workspace.chat_manager.delete_chats([chat.id])
            return find(**kwargs)

        monkeypatch.setattr(registry, "run_sync_io", lookup_during_delete)
        late = await submit(client, chat.id, "late", "late")
        assert late["reason"] == "unknown_session"
        assert workspace.sessions.active_run(chat.id) is None


async def test_applied_input_cannot_enter_another_turn_after_restart(
    tmp_path,
    monkeypatch,
):
    async with recorded_console_chat(tmp_path, monkeypatch) as (
        client,
        workspace,
        chat,
        control,
        gate,
    ):
        await submit(client, chat.id, "keep the API", "edit")
        applied = await consume_steer_events(control)
        assert [m.content[0].text for m in applied] == ["keep the API"]
        await control.recorder.observe(
            AgentResponse(status=RunStatus.Completed),
        )
        gate.set()
        assert await workspace.sessions.wait_all_done(2)

    async with recorded_console_chat(tmp_path, monkeypatch, "second") as (
        client,
        _,
        chat,
        control,
        _,
    ):
        for text in ("keep the API", "different"):
            with pytest.raises(HTTPStatusError) as conflict:
                await submit(client, chat.id, text, "edit")
            assert conflict.value.response.status_code == 409
            assert conflict.value.response.json() == {
                "detail": "idempotency_conflict",
            }
        await submit(client, chat.id, "run tests", "fresh")
        applied = await consume_steer_events(control)
        assert [m.content[0].text for m in applied] == ["run tests"]


async def test_console_batch_and_targeted_input_keep_distinct_retry_ids(
    tmp_path,
    monkeypatch,
):
    async with recorded_console_chat(tmp_path, monkeypatch) as (
        client,
        workspace,
        chat,
        control,
        gate,
    ):
        body = {
            "chat_id": chat.id,
            "input_id": "batch",
            "input": [
                {
                    "id": "source-42",
                    "role": "user",
                    "content": [{"type": "text", "text": text}],
                }
                for text in ["edit login", "keep tests"]
            ],
        }
        batch = await client.post("/console/chat/input", json=body)
        assert batch.json()["disposition"] == "steer_accepted"
        retry = await client.post("/console/chat/input", json=body)
        assert retry.json() == batch.json()
        text = "keep the public API"
        target = {"intent": "steer", "expected_run_id": batch.json()["run_id"]}
        exact = await submit(client, chat.id, text, "batch:1", **target)
        assert exact["disposition"] == "steer_accepted"
        with pytest.raises(HTTPStatusError) as conflict:
            await submit(client, chat.id, text, "batch:1")
        assert conflict.value.response.status_code == 409
        applied = await consume_steer_events(control)
        assert [m.content[0].text for m in applied] == [
            "edit login",
            "keep tests",
            text,
        ]
        assert [m.metadata["source_message_id"] for m in applied[:2]] == [
            "source-42",
            "source-42",
        ]
        expected_ids = [m.id for m in applied]
        assert len(set(expected_ids)) == 3
        assert applied[-1].metadata["input_id"] == "batch:1"
        saved = control.agent.state.context[-1]
        records = authored_corrections(saved.metadata)
        assert [records[b.id]["id"] for b in saved.content] == expected_ids
        page = workspace.transcript_store.get_page(
            session_id=chat.session_id,
            user_id=chat.user_id,
            channel=chat.channel,
        )
        assert [m.id for m in page.messages[-3:]] == expected_ids
        gate.set()
        assert await workspace.sessions.wait_all_done(2)
        settled = await submit(client, chat.id, text, "batch:1", **target)
        assert settled["status"] == "applied"
        assert settled["run_id"] == exact["run_id"]
        assert workspace.sessions.active_run(chat.id) is None


@pytest.mark.parametrize("stop", [False, True])
async def test_clear_console_queue_is_bound_to_observed_run(
    tmp_path,
    monkeypatch,
    stop,
    reasoning_boundary,
):
    release = asyncio.Event()
    executed = []

    async def stream(request):
        executed.append(request.input[0].content[0].text)
        await release.wait()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream) as (
        client,
        workspace,
        chat,
    ):
        sessions = workspace.sessions
        first = await submit(client, chat.id, "first", "first")
        await submit(client, chat.id, "park", "park", intent="follow_up")
        await client.post(f"/console/chat/queue/{chat.id}/pause")
        await submit(client, chat.id, "next", "next", intent="follow_up")
        await submit(client, chat.id, "edit", "edit")
        url = f"/console/chat/queue/{chat.id}/cancel"
        assert (await client.post(url)).status_code == 422
        params = {"stop": stop}
        for target in ({}, {"expected_run_id": "stale"}):
            response = await client.post(url, params={**params, **target})
            assert response.status_code == 409
        params["expected_run_id"] = first["run_id"]
        if stop:
            # Stop returns a claimed, uncommitted correction to the queue.
            async with reasoning_boundary(sessions.active_run(chat.id)):
                response = await client.post(url, params=params)
        else:
            response = await client.post(url, params=params)
        assert response.json() == {
            "stopped": stop,
            "cleared_input_ids": ["park", "next", "edit"],
        }
        assert (sessions.active_run(chat.id) is None) == stop
        assert not sessions.console_queue(chat)
        release.set()
        assert await sessions.wait_all_done(1)
        assert executed == ["first"]
        if stop:
            late = await submit(
                client,
                chat.id,
                "late",
                "late",
                submitted_during_run_id=first["run_id"],
            )
            # A second tab may still be observing the stopped run. The
            # original clear cannot delete a later submission from that tab.
            assert late["status"] == "paused"
            assert [
                item.receipt.input_id for item in sessions.console_queue(chat)
            ] == ["late"]


@pytest.mark.parametrize("clear", [False, True])
async def test_interrupt_reserves_only_the_observed_run(
    tmp_path,
    monkeypatch,
    clear,
):
    entered, cancelling, finish = (asyncio.Event() for _ in range(3))
    executed = []

    async def stream(request):
        text = request.input[0].content[0].text
        executed.append(text)
        if text == "first":
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelling.set()
                await finish.wait()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream) as (
        client,
        workspace,
        chat,
    ):
        first = await submit(client, chat.id, "first", "first")
        await entered.wait()

        async def interrupt(target):
            return await submit(
                client,
                chat.id,
                "now",
                "now",
                intent="interrupt",
                expected_run_id=target,
            )

        with pytest.raises(HTTPStatusError) as error:
            await interrupt(None)
        assert error.value.response.status_code == 422
        assert (await interrupt("stale"))["reason"] == "stale_run"
        await submit(client, chat.id, "later", "later", intent="follow_up")
        try:
            receipt = await interrupt(first["run_id"])
            assert receipt["disposition"] == "interrupt_accepted"
            await cancelling.wait()
            assert (await read_receipt(client, chat.id, "later"))[
                "status"
            ] == "paused"
            if clear:
                response = await client.post(
                    f"/console/chat/queue/{chat.id}/cancel",
                    params={
                        "stop": False,
                        "expected_run_id": first["run_id"],
                    },
                )
                assert response.json() == {
                    "stopped": False,
                    "cleared_input_ids": ["later", "now"],
                }
        finally:
            finish.set()
        assert await workspace.sessions.wait_all_done(1)
        assert executed == (["first"] if clear else ["first", "now"])


async def test_queue_labels_are_lazy_and_shared_across_browsers(
    tmp_path,
    monkeypatch,
):
    async def stream(request):
        await asyncio.Event().wait()
        yield DONE

    async with console_chat(tmp_path, monkeypatch, stream) as (
        client,
        workspace,
        chat,
    ):
        await submit(client, chat.id, "first", "first")
        await submit(client, chat.id, "queued", "q", intent="follow_up")
        queue = f"/console/chat/queue/{chat.id}"
        assert "queue_label" not in (await client.get(queue)).json()[0]
        assert not (tmp_path / ".queue-sequences.sqlite3").exists()
        responses = await asyncio.gather(
            *(
                client.post(f"{queue}/labels", json=["q", "q"])
                for _ in range(2)
            ),
        )
        assert [r.json() for r in responses] == [{"q": "1"}, {"q": "1"}]
        await client.post(f"{queue}/pause")
        assert (await client.get(queue)).json()[0]["queue_label"] == "1"
        labels = await client.post(
            f"{queue}/labels",
            json=["local", "q", "draft"],
        )
        assert labels.json() == {"q": "1", "local": "2", "draft": "3"}
        im = await workspace.chat_manager.get_or_create_chat(
            "room",
            "alice",
            "im",
        )
        labels = await client.post(
            f"/console/chat/queue/{im.id}/labels",
            json=["local"],
        )
        assert labels.json() == {"local": "1"}
