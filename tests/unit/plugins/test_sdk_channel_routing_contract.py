# -*- coding: utf-8 -*-
"""Public channel identities and callbacks through the real shared queue."""

import asyncio
from dataclasses import replace

import pytest

from qwenpaw.plugins.channels import ChannelMessage
from qwenpaw.plugins.messages import ContentBlock
from qwenpaw.plugins.testing import PluginTestHost
from qwenpaw.schemas import AgentRequest, Message, TextContent
from qwenpaw.agents.context.scroll.history import HistoryStore

from qwenpaw.runtime.session_input import SessionInput

from .sdk_author_fixture import make_plugin

from .timing import WAIT_TIMEOUT

CHANNEL = "contract-routed-channel"
SOURCE = """
import asyncio
from qwenpaw.plugins.channels import ChannelSpec
from qwenpaw.plugins.providers import (
    ProviderSpec,
    ModelInfo,
    ModelChunk,
)
from qwenpaw.plugins.messages import ContentBlock


class Plugin:
    def register(self, plugin):
        callback_lock = asyncio.Lock()

        def append(key, value):
            rows = plugin.storage.read_json(key, [])
            plugin.storage.write_json(key, [*rows, value])

        def snapshot(ctx, event):
            return {
                "workspace": ctx.workspace_id,
                "phase": event.phase,
                "status": event.status,
                "run_id": event.run_id,
                "message_ids": list(event.message_ids),
                "user_id": event.user_id,
                "sender_id": event.sender_id,
                "acl_sender_id": event.acl_sender_id,
            }

        class Backend:
            async def start(self, ctx):
                pass

            async def stop(self, ctx):
                return True

            async def send(self, ctx, message):
                append(
                    "sent.json",
                    {
                        "target": message.target,
                        "text": "".join(
                            p.text for p in message.content
                        ),
                    },
                )

            async def on_run(self, ctx, event):
                fault = plugin.storage.read_json(
                    "callback-fault.json", ""
                )
                if fault == "gate":
                    async with callback_lock:
                        append("events.json", snapshot(ctx, event))
                        if event.phase == "start":
                            while not plugin.storage.read_json(
                                "callback-release.json", False
                            ):
                                try:
                                    await asyncio.sleep(0.01)
                                except asyncio.CancelledError:
                                    pass
                    return
                append("events.json", snapshot(ctx, event))
                if fault == "raise":
                    raise RuntimeError("callback-only failure")
                if fault == "cancel":
                    raise asyncio.CancelledError()

        async def generate(ctx, request):
            messages = [
                "".join(
                    b.text for b in msg.content if b.type == "text"
                )
                for msg in request.messages
                if msg.role == "user"
            ]
            text = messages[-1]
            append(
                "model.json",
                {
                    "workspace": ctx.workspace_id,
                    "session": ctx.session_id,
                    "text": text,
                    "last_types": [
                        b.type
                        for b in [
                            m
                            for m in request.messages
                            if m.role == "user"
                        ][-1].content
                    ],
                },
            )
            try:
                if "hold-first" in text:
                    while not plugin.storage.read_json(
                        "release.json", False
                    ):
                        await asyncio.sleep(0.01)
                if text == "fail-before-content":
                    raise RuntimeError(
                        "model failure before any output"
                    )
                yield ModelChunk(
                    (
                        ()
                        if text == "empty-output"
                        else (ContentBlock(text="reply:" + text),)
                    ),
                    is_last=True,
                )
            finally:
                append("model-finished.json", text)

        plugin.register_channel(
            ChannelSpec(
                "contract-routed-channel",
                "Routing contract",
                Backend,
            )
        )
        plugin.register_provider(
            ProviderSpec(
                "routing-provider",
                "Routing model",
                generate,
                models=(
                    ModelInfo("routing-model", "Routing model"),
                ),
                require_api_key=False,
            )
        )


plugin = Plugin()
"""


async def wait_for(predicate):
    async with asyncio.timeout(WAIT_TIMEOUT):
        while not predicate():
            await asyncio.sleep(0.01)


async def setup(host, tmp_path, **settings):
    ctx = await host.load(
        make_plugin(tmp_path, SOURCE, ["channels", "providers", "storage"]),
    )
    await host.configure_chat_model("routing-provider", "routing-model")
    await host.start_channel(CHANNEL, settings)
    return ctx


def incoming(
    text,
    identifier,
    *,
    sender="allowed-name",
    acl="allowed-id",
    scope="group",
):
    return ChannelMessage(
        sender,
        (ContentBlock(text=text),),
        session_id="same-session",
        reply_to="target:" + sender,
        is_group=scope == "group",
        mentioned=True,
        message_id=identifier,
        acl_sender_id=acl,
        session_scope=scope,
    )


async def receive_batch(host, monkeypatch, *messages):
    """Submit through the SDK and observe the real queue completing one batch."""
    from qwenpaw.app.channels import manager

    workspace = await host._workspace("test")
    channel = await workspace.channel_manager.get_channel(CHANNEL)
    completed = asyncio.Queue()
    complete = manager._complete_queue_batch

    async def observe(owner, batch, queue):
        result = await complete(owner, batch, queue)
        if owner is channel:
            completed.put_nowait(len(batch))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(manager, "_complete_queue_batch", observe)
        for message in messages:
            channel._sdk_context.receive(message)
        assert await asyncio.wait_for(completed.get(), WAIT_TIMEOUT) == len(
            messages,
        )


async def test_retry_does_not_drop_fresh_message_in_the_same_batch(
    tmp_path,
    monkeypatch,
):
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await setup(host, tmp_path)
        workspace = await host._workspace("test")
        await host.receive_channel(CHANNEL, incoming("already sent", "seen"))
        await wait_for(
            lambda: ctx.storage.read_json("model-finished.json", [])
            == ["already sent"],
        )
        assert await workspace.sessions.wait_all_done(2)
        await receive_batch(
            host,
            monkeypatch,
            incoming("retry", "seen"),
            incoming("new message", "fresh"),
        )
        await wait_for(
            lambda: len(ctx.storage.read_json("sent.json", [])) >= 2,
        )
        assert await workspace.sessions.wait_all_done(2)
        assert ctx.storage.read_json("model-finished.json", []) == [
            "already sent",
            "new message",
        ]


async def test_commands_in_one_group_batch_keep_their_own_bodies_and_routes(
    tmp_path,
    monkeypatch,
):
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await setup(host, tmp_path)
        workspace = await host._workspace("test")
        try:
            stop = incoming("/stop", "idle-stop")
            await receive_batch(host, monkeypatch, stop)
            await receive_batch(
                host,
                monkeypatch,
                incoming("/steer idle", "idle-steer"),
                incoming("hold-first", "first"),
                incoming("  /QUEUE\n/stop", "second"),
                incoming("/sendnow   ", "invalid"),
            )
            await receive_batch(
                host,
                monkeypatch,
                incoming("/steer idle", "idle-steer"),
                incoming("/sendnow   ", "invalid"),
            )
            await receive_batch(host, monkeypatch, stop)
            sent = ctx.storage.read_json("sent.json", [])
            assert [row["text"] for row in sent] == [
                "当前没有正在执行的任务。",
                "当前没有正在执行的任务。",
                "#1 已进入消息队列。\n\n/queue 查看队列 | /sendnow #1 立即处理 | "
                "/cancel #1 取消该条 | /stop 停止当前任务 | "
                "/stop all 停止当前任务并清空队列",
                "请在 /sendnow 后输入消息内容。",
            ]
            assert all(row["target"] == "target:allowed-name" for row in sent)
        finally:
            ctx.storage.write_json("release.json", True)
        assert await workspace.sessions.wait_all_done(2)
        assert ctx.storage.read_json("model-finished.json", []) == [
            "hold-first",
            "/stop",
        ]
        starts = [
            event
            for event in ctx.storage.read_json("events.json", [])
            if event["phase"] == "start"
        ]
        assert [event["message_ids"] for event in starts] == [
            ["first"],
            ["second"],
        ]


async def test_channel_rejects_new_input_during_workspace_shutdown(
    tmp_path,
    monkeypatch,
):
    from types import SimpleNamespace

    async def unavailable(_):
        raise RuntimeError("workspace shutting down")

    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await setup(host, tmp_path)
        workspace = await host._workspace("test")
        manager = SimpleNamespace(wait_workspace_ready=unavailable)
        with monkeypatch.context() as patch:
            patch.setattr(workspace, "_manager", manager)
            await host.receive_channel(CHANNEL, incoming("new input", "new"))
            await wait_for(lambda: ctx.storage.read_json("sent.json", []))
        assert (
            ctx.storage.read_json("sent.json")[-1]["text"]
            == "工作区暂不可用，消息未被接收。请稍后重试。"
        )
        assert not ctx.storage.read_json("model.json", [])
        assert not await workspace.sessions.has_active_tasks()


async def test_serialized_group_input_retains_acl_and_native_reply(tmp_path):
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await setup(host, tmp_path, access_control_group=True)
        await host.set_channel_access(CHANNEL, "member-id", allowed=True)
        workspace = await host._workspace("test")
        channel = await workspace.channel_manager.get_channel(CHANNEL)
        request = channel.build_agent_request_from_native(
            ChannelMessage(
                "participant",
                (ContentBlock(text="group input"),),
                session_id="group-thread",
                session_scope="group",
                is_group=True,
                mentioned=True,
                reply_to="group:thread:7",
                message_id="platform-1",
                acl_sender_id="member-id",
            ),
        )
        chat = await workspace.chat_manager.get_or_create_chat(
            request.session_id,
            request.user_id,
            CHANNEL,
        )
        envelope = SessionInput.from_request(chat.id, request)
        account, generation = channel.session_source()
        envelope.source = envelope.source.model_copy(
            update={"account": account, "generation": generation},
        )
        restored = SessionInput.model_validate_json(envelope.model_dump_json())
        receipt = await workspace.deliver(restored)
        assert (
            receipt.disposition == "started"
            and await workspace.sessions.wait_all_done(5)
        )
        assert (
            ctx.storage.read_json("sent.json", [])[-1]["target"]
            == "group:thread:7"
        )
        denied = restored.model_copy(
            update={
                "input_id": "denied",
                "source": restored.source.model_copy(
                    update={
                        "actor": "denied-member",
                        "event_ids": ("platform-2",),
                    },
                ),
            },
        )
        assert (await workspace.deliver(denied)).reason == "access_denied"
        assert ctx.storage.read_json("model-finished.json", []) == [
            "group input",
        ]
        request.channel_meta["response_handle"] = object()
        unavailable = SessionInput.from_request(chat.id, request)
        unavailable.source = envelope.source
        assert (
            await workspace.deliver(unavailable)
        ).reason == "native_route_unavailable"


@pytest.mark.parametrize("denied_first", [False, True])
async def test_shared_group_filters_each_sender_before_real_queue_batch(
    tmp_path,
    monkeypatch,
    denied_first,
):
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await setup(host, tmp_path, access_control_group=True)
        await host.set_channel_access(CHANNEL, "allowed-id", allowed=True)
        await host.set_channel_access(CHANNEL, "first-id", allowed=True)
        await host.set_channel_access(CHANNEL, "denied-id", allowed=False)
        batch = [
            incoming("permitted-body", "allowed"),
            incoming(
                "FORBIDDEN-BODY",
                "denied",
                sender="blocked-name",
                acl="denied-id",
            ),
        ]
        if denied_first:
            batch.reverse()
        try:
            await host.receive_channel(
                CHANNEL,
                incoming(
                    "hold-first",
                    "first",
                    sender="first-sender",
                    acl="first-id",
                ),
            )
            await wait_for(
                lambda: len(ctx.storage.read_json("model.json", [])) == 1,
            )
            await receive_batch(host, monkeypatch, *batch)
            # Another sender cannot amend the first sender's active run.
            assert len(ctx.storage.read_json("model.json", [])) == 1
        finally:
            ctx.storage.write_json("release.json", True)
        await wait_for(
            lambda: any(
                e["status"] == "rejected"
                for e in ctx.storage.read_json("events.json", [])
            ),
        )
        await wait_for(
            lambda: len(ctx.storage.read_json("model-finished.json", [])) == 2,
        )
        calls = ctx.storage.read_json("model.json")
        assert calls[1]["text"] == "permitted-body"
        assert all("FORBIDDEN-BODY" not in item["text"] for item in calls)
        events = ctx.storage.read_json("events.json")
        starts = [e for e in events if e["phase"] == "start"]
        assert [e["message_ids"] for e in starts] == [["first"], ["allowed"]]
        assert all(e["user_id"] == "group" for e in starts)
        rejected = [e for e in events if e["status"] == "rejected"]
        assert len(rejected) == 1 and rejected[0]["message_ids"] == ["denied"]
        assert rejected[0]["phase"] == "end"
        assert rejected[0]["sender_id"] == "blocked-name"
        assert rejected[0]["acl_sender_id"] == "denied-id"
        await host.stop_channel(CHANNEL)


async def test_shared_group_batch_keeps_each_author_on_the_same_thread(
    tmp_path,
    monkeypatch,
):
    def message(text, identifier, author):
        return replace(
            incoming(text, identifier, sender=author, acl=author),
            thread_id="shared-thread",
            reply_to="group:thread:7",
        )

    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await setup(host, tmp_path)
        await host.receive_channel(
            CHANNEL,
            message("hold-first", "first", "alice"),
        )
        await wait_for(
            lambda: len(ctx.storage.read_json("model.json", [])) == 1,
        )
        try:
            await receive_batch(
                host,
                monkeypatch,
                message("/steer alice correction", "second", "alice"),
                message("bob followup", "third", "bob"),
            )
        finally:
            ctx.storage.write_json("release.json", True)
        workspace = await host._workspace("test")
        assert await workspace.sessions.wait_all_done(2)
        starts = [
            row
            for row in ctx.storage.read_json("events.json", [])
            if row["phase"] == "start"
        ]
        assert [(row["sender_id"], row["message_ids"]) for row in starts] == [
            ("alice", ["first"]),
            ("bob", ["third"]),
        ]
        calls = ctx.storage.read_json("model.json")
        assert calls[-1]["text"] == "bob followup"
        assert all("bob followup" not in call["text"] for call in calls[:-1])


async def test_sender_scope_separates_real_queues_with_same_session(tmp_path):
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await setup(host, tmp_path)
        await host.receive_channel(
            CHANNEL,
            incoming("hold-first", "a", sender="alice", scope="sender"),
        )
        await wait_for(
            lambda: len(ctx.storage.read_json("model.json", [])) == 1,
        )
        try:
            await host.receive_channel(
                CHANNEL,
                incoming("bob-progress", "b", sender="bob", scope="sender"),
            )
            await wait_for(
                lambda: "bob-progress"
                in ctx.storage.read_json("model-finished.json", []),
            )
            assert ctx.storage.read_json("model-finished.json") == [
                "bob-progress",
            ]
        finally:
            ctx.storage.write_json("release.json", True)
        await wait_for(
            lambda: len(ctx.storage.read_json("model-finished.json", [])) == 2,
        )
        await host.stop_channel(CHANNEL)


@pytest.mark.parametrize(
    "message,status",
    [(f"empty-output", f"failed"), (f"fail-before-content", f"failed")],
)
async def test_run_terminal_without_content(tmp_path, message, status):
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await setup(host, tmp_path)
        await host.receive_channel(CHANNEL, incoming(message, "one"))
        await wait_for(
            lambda: any(
                e["phase"] == "end"
                for e in ctx.storage.read_json("events.json", [])
            ),
        )
        events = ctx.storage.read_json("events.json")
        assert [(e["phase"], e["status"]) for e in events] == [
            ("start", "running"),
            ("end", status),
        ]
        assert events[0]["run_id"] == events[1]["run_id"]
        assert all(e["message_ids"] == ["one"] for e in events)
        await host.stop_channel(CHANNEL)


@pytest.mark.parametrize("fault", ["raise", "cancel"])
async def test_run_callback_fault_does_not_cancel_real_reply(tmp_path, fault):
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await setup(host, tmp_path)
        ctx.storage.write_json("callback-fault.json", fault)
        await host.receive_channel(CHANNEL, incoming("ordinary", "one"))
        await wait_for(lambda: bool(ctx.storage.read_json("sent.json", [])))
        assert ctx.storage.read_json("sent.json") == [
            {"target": "target:allowed-name", "text": "reply:ordinary"},
        ]
        await wait_for(
            lambda: len(ctx.storage.read_json("events.json", [])) == 2,
        )
        assert (
            ctx.storage.read_json("events.json")[-1]["status"] == "completed"
        )
        await host.stop_channel(CHANNEL)


async def test_late_start_callback_retains_exactly_one_terminal_notification(
    tmp_path,
):
    from qwenpaw.plugins import PluginBusyError

    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await setup(host, tmp_path)
        ctx.storage.write_json("callback-fault.json", "gate")
        await host.receive_channel(CHANNEL, incoming("ordinary", "one"))
        try:
            # The first callback outlives its real five-second budget. Business
            # output proceeds, but the live callback remains generation-owned.
            async with asyncio.timeout(WAIT_TIMEOUT):
                while not ctx.storage.read_json("model-finished.json", []):
                    await asyncio.sleep(0.01)
            assert ctx.storage.read_json("events.json")[0]["phase"] == "start"
            with pytest.raises(PluginBusyError):
                await host.reload("extension-contract")
            # The terminal callback also meets the same held author lock.
            await asyncio.sleep(5.1)
        finally:
            ctx.storage.write_json("callback-release.json", True)
        await wait_for(
            lambda: len(ctx.storage.read_json("events.json", [])) == 2,
        )
        events = ctx.storage.read_json("events.json")
        assert [(e["phase"], e["status"]) for e in events] == [
            ("start", "running"),
            ("end", "completed"),
        ]
        assert events[0]["run_id"] == events[1]["run_id"]
        await host.stop_channel(CHANNEL)


async def test_sender_image_buffer_does_not_leak_into_same_session_peer(
    tmp_path,
):
    from PIL import Image
    from qwenpaw.plugins.messages import Attachment

    image_path = tmp_path / "alice.png"
    Image.new("RGB", (1, 1), "blue").save(image_path)
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await setup(host, tmp_path)
        await host.receive_channel(
            CHANNEL,
            ChannelMessage(
                "alice",
                (
                    ContentBlock(
                        type="image",
                        attachment=Attachment(
                            image_path.as_uri(),
                            "image/png",
                        ),
                    ),
                ),
                session_id="same-session",
                reply_to="target:alice",
                message_id="alice-image",
                session_scope="sender",
            ),
        )
        workspace = await host._workspace("test")
        assert await workspace.channel_manager._queue_manager.drain(
            CHANNEL,
            timeout=2,
        )
        assert ctx.storage.read_json("model.json", []) == []
        await host.receive_channel(
            CHANNEL,
            incoming(
                "bob-text",
                "bob-text",
                sender="alice",
                acl="bob",
                scope="sender",
            ),
        )
        await wait_for(
            lambda: len(ctx.storage.read_json("model-finished.json", [])) == 1,
        )
        await host.receive_channel(
            CHANNEL,
            incoming(
                "alice-text",
                "alice-text",
                sender="alice",
                acl="alice",
                scope="sender",
            ),
        )
        await wait_for(
            lambda: len(ctx.storage.read_json("model-finished.json", [])) == 2,
        )
        calls = ctx.storage.read_json("model.json")
        assert (
            calls[0]["text"] == "bob-text"
            and "image" not in calls[0]["last_types"]
        )
        assert (
            calls[1]["text"] == "alice-text"
            and calls[1]["last_types"].count("image") == 1
        )
        await wait_for(
            lambda: len(
                [
                    e
                    for e in ctx.storage.read_json("events.json", [])
                    if e["phase"] == "end"
                ],
            )
            == 2,
        )
        starts = [
            e
            for e in ctx.storage.read_json("events.json")
            if e["phase"] == "start"
        ]
        assert starts[0]["message_ids"] == ["bob-text"]
        assert starts[1]["message_ids"] == ["alice-image", "alice-text"]
        await host.stop_channel(CHANNEL)


async def test_channel_boolean_config_survives_registry_and_start(
    tmp_path,
):
    source = SOURCE.replace(
        "async def start(self, ctx):\n                pass",
        (
            "async def start(self, ctx):\n                "
            "plugin.storage.write_json('boolean.json',ctx.config."
            "get('feature_enabled'))"
        ),
    )
    source = source.replace(
        (
            "ChannelSpec(\n                "
            '"contract-routed-channel",\n                "Routing '
            'contract",\n                Backend,\n            )'
        ),
        (
            "ChannelSpec('contract-routed-channel','Routing "
            "contract',Backend,config_fields=({'name':'feature_en"
            "abled','type':'boolean','label':'Feature','default':"
            "False},))"
        ),
    )
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await host.load(
            make_plugin(
                tmp_path,
                source,
                ["channels", "providers", "storage"],
            ),
        )
        await host.start_channel(CHANNEL, {"feature_enabled": True})
        assert ctx.storage.read_json("boolean.json") is True
        await host.stop_channel(CHANNEL)
        await host.start_channel(CHANNEL, {"feature_enabled": False})
        assert ctx.storage.read_json("boolean.json") is False
        await host.stop_channel(CHANNEL)


async def test_same_session_senders_keep_stream_terminal_and_run_ids(
    tmp_path,
):
    source = SOURCE.replace(
        "            async def on_run(self, ctx, event):",
        """            async def on_stream(self,ctx,event):
                append('streams.json', {
                    'phase':event.phase, 'status':event.event.status,
                    'target':event.target, 'text':event.text,
                    'run_id':event.run_id})
            async def on_run(self, ctx, event):""",
    )
    source = source.replace(
        '                if "hold-first" in text:',
        (
            "                yield ModelChunk((ContentBlock(text="
            "'begin:'+text+';'),))\n                if "
            "'hold-first' in text:"
        ),
    )
    source = source.replace(
        (
            "ChannelSpec(\n                "
            '"contract-routed-channel",\n                "Routing '
            'contract",\n                Backend,\n            )'
        ),
        (
            "ChannelSpec('contract-routed-channel','Routing "
            "contract',Backend,streaming=True)"
        ),
    )
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await host.load(
            make_plugin(
                tmp_path,
                source,
                ["channels", "providers", "storage"],
            ),
        )
        await host.configure_chat_model("routing-provider", "routing-model")
        await host.start_channel(CHANNEL)
        await host.receive_channel(
            CHANNEL,
            incoming("hold-first", "alice", sender="alice", scope="sender"),
        )
        try:
            await wait_for(
                lambda: any(
                    e["phase"] == "delta"
                    for e in ctx.storage.read_json("streams.json", [])
                ),
            )
            await host.receive_channel(
                CHANNEL,
                incoming("bob", "bob", sender="bob", scope="sender"),
            )
            await wait_for(
                lambda: any(
                    e["phase"] == "end" and e["target"] == "target:bob"
                    for e in ctx.storage.read_json("streams.json", [])
                ),
            )
            assert not any(
                e["phase"] == "end" and e["target"] == "target:alice"
                for e in ctx.storage.read_json("streams.json", [])
            )
        finally:
            ctx.storage.write_json("release.json", True)
        await wait_for(
            lambda: len(
                [
                    e
                    for e in ctx.storage.read_json("events.json", [])
                    if e["phase"] == "end"
                ],
            )
            == 2,
        )
        events = ctx.storage.read_json("events.json")
        ids = {
            e["sender_id"]: e["run_id"]
            for e in events
            if e["phase"] == "start"
        }
        assert len(set(ids.values())) == 2
        streams = ctx.storage.read_json("streams.json")
        for sender in ("alice", "bob"):
            rows = [e for e in streams if e["target"] == "target:" + sender]
            assert {e["run_id"] for e in rows} == {ids[sender]}
            assert len([e for e in rows if e["phase"] == "start"]) == 1
            assert len([e for e in rows if e["phase"] == "end"]) == 1
            assert rows[-1]["status"] == "completed"
        await host.stop_channel(CHANNEL)


async def test_channel_stop_retains_provider_tail_and_other_run(
    tmp_path,
):
    from qwenpaw.plugins import SDKError, PluginBusyError

    source = SOURCE.replace(
        "import asyncio\n",
        "import asyncio\nfrom pathlib import Path\n",
        1,
    )
    start_index = source.index("        async def generate(")
    end_index = source.index("        plugin.register_channel", start_index)
    source = (
        source[:start_index]
        + """
        async def generate(ctx, request):
            text = "".join(
                b.text
                for m in request.messages
                if m.role == "user"
                for b in m.content
                if b.type == "text"
            )
            if text == "independent":
                yield ModelChunk(
                    (ContentBlock(text="independent completed"),),
                    is_last=True,
                )
                return
            try:
                yield ModelChunk(
                    (ContentBlock(text="owned content"),), is_last=True
                )
            finally:
                plugin.storage.write_json("tail-entered.json", True)
                while not (
                    Path(plugin.config.get("directory")) / "release-tail"
                ).exists():
                    try:
                        await asyncio.sleep(0.01)
                    except asyncio.CancelledError:
                        pass
                plugin.storage.write_json("tail-finished.json", True)
"""
        + source[end_index:]
    )
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await host.load(
            make_plugin(
                tmp_path,
                source,
                ["channels", "providers", "storage", "config"],
            ),
            config={"directory": str(tmp_path)},
        )
        await host.configure_chat_model("routing-provider", "routing-model")
        await host.start_channel(CHANNEL)
        await host.receive_channel(CHANNEL, incoming("owned", "one"))
        try:
            await wait_for(
                lambda: ctx.storage.read_json("tail-entered.json", False),
            )
            with pytest.raises(SDKError):
                await host.stop_channel(CHANNEL)
            assert ctx.storage.read_json("tail-finished.json", False) is False
            with pytest.raises(PluginBusyError):
                await host.reload("extension-contract")
            async with asyncio.timeout(WAIT_TIMEOUT):
                events = [
                    event
                    async for event in host.stream_chat(
                        "independent",
                        session_id="independent",
                    )
                ]
            assert any(
                block.text == "independent completed"
                for event in events
                for block in event.content
            )
            assert ctx.storage.read_json("tail-finished.json", False) is False
        finally:
            (tmp_path / "release-tail").touch()
        await wait_for(
            lambda: ctx.storage.read_json("tail-finished.json", False),
        )
        await host.stop_channel(CHANNEL)
        assert (await host.reload("extension-contract")).ok


@pytest.mark.parametrize("kind", ["text", "image", "file"])
async def test_streaming_channel_delivers_command_single_terminal_content(
    tmp_path,
    kind,
):
    source = """
import io
from collections.abc import Mapping
from PIL import Image


def plain(value):
    if isinstance(value, Mapping):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [plain(item) for item in value]
    return value


from qwenpaw.plugins.channels import ChannelSpec
from qwenpaw.plugins.commands import CommandSpec, CommandResult
from qwenpaw.plugins.messages import ContentBlock, Message


class Plugin:
    def register(self, plugin):
        class Backend:
            async def start(self, ctx):
                pass

            async def stop(self, ctx):
                return True

            async def send(self, ctx, message):
                plugin.storage.write_json(
                    "out.json",
                    {
                        "count": plugin.storage.read_json(
                            "out.json", {}
                        ).get("count", 0)
                        + 1,
                        "target": message.target,
                        "content": [
                            {
                                "type": b.type,
                                "text": b.text,
                                "attributes": plain(b.attributes),
                            }
                            for b in message.content
                        ],
                    },
                )

            async def on_stream(self, ctx, event):
                rows = plugin.storage.read_json(
                    "raw-stream.json", []
                )
                plugin.storage.write_json(
                    "raw-stream.json",
                    [
                        *rows,
                        {
                            "phase": event.phase,
                            "status": event.event.status,
                            "type": event.event.type,
                            "content": [
                                {
                                    "type": b.type,
                                    "text": b.text,
                                    "data": plain(b.data),
                                    "attributes": plain(
                                        b.attributes
                                    ),
                                }
                                for b in event.event.content
                            ],
                        },
                    ],
                )
                if event.phase == "end":
                    plugin.storage.write_json(
                        "out.json",
                        {
                            "count": plugin.storage.read_json(
                                "out.json", {}
                            ).get("count", 0)
                            + 1,
                            "target": event.target,
                            "content": [
                                {
                                    "type": b.type,
                                    "text": b.text,
                                    "attributes": plain(
                                        b.attributes
                                    ),
                                }
                                for b in event.event.content
                            ],
                        },
                    )

        async def command(ctx, args):
            if args == "text":
                block = ContentBlock(text="single terminal text")
            else:
                buffer = io.BytesIO()
                if args == "image":
                    Image.new("RGB", (1, 1), "red").save(
                        buffer, format="PNG"
                    )
                else:
                    buffer.write(b"file body")
                attachment = ctx.media.write(
                    "single."
                    + ("png" if args == "image" else "txt"),
                    buffer.getvalue(),
                    mime_type=(
                        "image/png"
                        if args == "image"
                        else "text/plain"
                    ),
                )
                block = ContentBlock(
                    type=args, attachment=attachment
                )
            plugin.storage.write_json(
                "command-count.json",
                plugin.storage.read_json("command-count.json", 0)
                + 1,
            )
            return CommandResult(
                "reply", Message("assistant", (block,))
            )

        plugin.register_command(
            CommandSpec("singleterminal", command)
        )
        plugin.register_channel(
            ChannelSpec(
                "contract-routed-channel",
                "Terminal content",
                Backend,
                streaming=True,
            )
        )


plugin = Plugin()
"""
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await host.load(
            make_plugin(tmp_path, source, ["channels", "commands", "storage"]),
        )
        await host.start_channel(CHANNEL)
        await host.receive_channel(
            CHANNEL,
            incoming("/singleterminal " + kind, "one", scope="sender"),
        )
        await wait_for(lambda: bool(ctx.storage.read_json("out.json", None)))
        result = ctx.storage.read_json("out.json")
        assert ctx.storage.read_json("command-count.json") == 1
        assert result["count"] == 1
        assert (
            result["target"] == "target:allowed-name"
            and len(result["content"]) == 1
        )
        block = result["content"][0]
        assert block["type"] == kind
        if kind == "text":
            assert block["text"] == "single terminal text"
        else:
            assert block["attributes"][kind + "_url"]
        await host.stop_channel(CHANNEL)


@pytest.mark.parametrize("timeout_then_retry", [False, True])
async def test_stop_preserves_entered_terminal_callback_and_transport(
    tmp_path,
    timeout_then_retry,
):
    from qwenpaw.plugins import PluginBusyError, SDKError

    source = """
import asyncio
from qwenpaw.plugins.channels import ChannelSpec
from qwenpaw.plugins.providers import (
    ProviderSpec,
    ModelInfo,
    ModelChunk,
)


class Plugin:
    def register(self, plugin):
        class Backend:
            async def start(self, ctx):
                pass

            async def stop(self, ctx):
                plugin.storage.write_json(
                    "transport-stopped.json", True
                )
                return True

            async def send(self, ctx, message):
                pass

            async def on_run(self, ctx, event):
                if event.phase != "end":
                    return
                plugin.storage.write_json(
                    "terminal-entered.json",
                    {
                        "status": event.status,
                        "run_id": event.run_id,
                    },
                )
                try:
                    while not plugin.storage.read_json(
                        "release-terminal.json", False
                    ):
                        await asyncio.sleep(0.01)
                    plugin.storage.write_json(
                        "terminal-delivered.json", True
                    )
                except asyncio.CancelledError:
                    plugin.storage.write_json(
                        "terminal-cancelled.json", True
                    )
                    raise
                finally:
                    plugin.storage.write_json(
                        "terminal-finished.json", True
                    )

        async def generate(ctx, request):
            yield ModelChunk((), is_last=True)

        plugin.register_channel(
            ChannelSpec(
                "contract-routed-channel",
                "Terminal custody",
                Backend,
            )
        )
        plugin.register_provider(
            ProviderSpec(
                "routing-provider",
                "Routing model",
                generate,
                models=(
                    ModelInfo("routing-model", "Routing model"),
                ),
                require_api_key=False,
            )
        )


plugin = Plugin()
"""
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await host.load(
            make_plugin(
                tmp_path,
                source,
                ["channels", "providers", "storage"],
            ),
        )
        await host.configure_chat_model("routing-provider", "routing-model")
        await host.start_channel(CHANNEL)
        await host.receive_channel(
            CHANNEL,
            incoming("empty-output", "terminal"),
        )
        await wait_for(lambda: ctx.storage.read_json("terminal-entered.json"))
        stopping = asyncio.create_task(host.stop_channel(CHANNEL))
        try:
            if timeout_then_retry:
                with pytest.raises(SDKError):
                    await asyncio.wait_for(
                        asyncio.shield(stopping),
                        WAIT_TIMEOUT,
                    )
                assert (
                    host.resource_snapshot("extension-contract")[
                        "active_calls"
                    ]
                    > 0
                )
                with pytest.raises(PluginBusyError):
                    await host.reload("extension-contract")
            else:
                await asyncio.sleep(0.05)
                assert (
                    not stopping.done()
                ), "Stop must await the accepted terminal callback"
            assert not ctx.storage.read_json("terminal-cancelled.json", False)
            assert not ctx.storage.read_json("terminal-finished.json", False)
            assert not ctx.storage.read_json("transport-stopped.json", False)
        finally:
            ctx.storage.write_json("release-terminal.json", True)
            results = await asyncio.gather(stopping, return_exceptions=True)
            if isinstance(results[0], BaseException):
                await host.stop_channel(CHANNEL)
        assert ctx.storage.read_json("terminal-delivered.json") is True
        assert ctx.storage.read_json("terminal-finished.json") is True
        assert ctx.storage.read_json("transport-stopped.json") is True
        assert not ctx.storage.read_json("terminal-cancelled.json", False)


@pytest.mark.parametrize("operation", ["stop", "reload", "unload"])
async def test_lifecycle_interrupt_delivers_cancelled_terminal_once(
    tmp_path,
    operation,
):
    import json

    root = tmp_path / "host"
    async with PluginTestHost(root) as host:
        ctx = await setup(host, tmp_path)
        await host.receive_channel(
            CHANNEL,
            incoming("hold-first", "interrupted"),
        )
        await wait_for(lambda: bool(ctx.storage.read_json("model.json", [])))
        before = ctx.storage.read_json("events.json")
        assert [(item["phase"], item["status"]) for item in before] == [
            ("start", "running"),
        ]
        if operation == "stop":
            await host.stop_channel(CHANNEL)
        elif operation == "reload":
            assert (
                await host.reload("extension-contract", interrupt_tasks=True)
            ).ok
        else:
            assert (
                await host.unload("extension-contract", interrupt_tasks=True)
            ).clean
        # Old contexts are correctly stale after replacement/unload. Read the
        # persisted callback evidence, not a newly fabricated callback context.
        data = root / "plugin-data/extension-contract"
        assert json.loads((data / "model-finished.json").read_text()) == [
            "hold-first",
        ]
        events = json.loads((data / "events.json").read_text())
        assert [(item["phase"], item["status"]) for item in events] == [
            ("start", "running"),
            ("end", "cancelled"),
        ]
        assert events[0]["run_id"] == events[1]["run_id"]
        assert events[1]["message_ids"] == ["interrupted"]


@pytest.mark.parametrize("operation", ["reload", "unload"])
async def test_lifecycle_terminal_callback_cannot_start_new_model_work(
    tmp_path,
    operation,
):
    import json

    source = SOURCE.replace(
        "from qwenpaw.plugins.messages import ContentBlock",
        (
            "from qwenpaw.plugins.messages import ContentBlock, "
            "Message\nfrom qwenpaw.plugins import SDKError, "
            "PluginBusyError"
        ),
    ).replace(
        '                if fault == "raise":',
        """                if event.phase=='end':
                    try:
                        await ctx.models.complete((Message(
                            'user', (
                                ContentBlock(text='forbidden-new-work'),
                            ),
                        ),))
                    except (SDKError, PluginBusyError):
                        append('new-work.json','rejected')
                    else:
                        append('new-work.json','accepted')
                if fault=='raise':""",
    )
    root = tmp_path / "host"
    async with PluginTestHost(root) as host:
        ctx = await host.load(
            make_plugin(
                tmp_path,
                source,
                ["channels", "providers", "storage"],
            ),
        )
        await host.configure_chat_model("routing-provider", "routing-model")
        await host.start_channel(CHANNEL, {})
        await host.receive_channel(
            CHANNEL,
            incoming("hold-first", "terminal-guard"),
        )
        await wait_for(lambda: bool(ctx.storage.read_json("model.json", [])))
        if operation == "reload":
            assert (
                await host.reload("extension-contract", interrupt_tasks=True)
            ).ok
        else:
            assert (
                await host.unload("extension-contract", interrupt_tasks=True)
            ).clean
        data = root / "plugin-data/extension-contract"
        events = json.loads((data / "events.json").read_text())
        assert [(event["phase"], event["status"]) for event in events] == [
            ("start", "running"),
            ("end", "cancelled"),
        ]
        assert json.loads((data / "new-work.json").read_text()) == ["rejected"]
        assert len(json.loads((data / "model.json").read_text())) == 1


async def test_interrupt_reload_retains_blocked_terminal_until_public_retry(
    tmp_path,
    monkeypatch,
    bounded_dependency_environment,
):
    from qwenpaw.plugins import PluginBusyError, activity

    terminal_entered, terminal_release = asyncio.Event(), asyncio.Event()
    terminal_cancelled, terminal_finished = asyncio.Event(), asyncio.Event()
    owner_waiting, owner_release = asyncio.Event(), asyncio.Event()
    retry_waiting, transport_stopped = asyncio.Event(), asyncio.Event()
    owner_task = None
    retry = None
    original_wait = asyncio.wait

    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await setup(host, tmp_path)
        workspace = await host._workspace("test")
        channel = await workspace.channel_manager.get_channel(CHANNEL)
        on_run, stop = channel._backend.on_run, channel._backend.stop
        end_run = channel._end_run

        async def hold_terminal(context, event):
            await on_run(context, event)
            if event.phase == "end":
                terminal_entered.set()
                try:
                    await terminal_release.wait()
                except asyncio.CancelledError:
                    terminal_cancelled.set()
                    raise
                terminal_finished.set()

        async def record_stop(context):
            transport_stopped.set()
            return await stop(context)

        async def hold_owner(request):
            nonlocal owner_task
            owner_task = asyncio.current_task()
            try:
                await end_run(request)
            finally:
                owner_waiting.set()
                await owner_release.wait()

        async def observe_wait(tasks, *args, **kwargs):
            if asyncio.current_task() is retry and owner_task in tasks:
                retry_waiting.set()
            return await original_wait(tasks, *args, **kwargs)

        monkeypatch.setattr(channel._backend, "on_run", hold_terminal)
        monkeypatch.setattr(channel._backend, "stop", record_stop)
        monkeypatch.setattr(channel, "_end_run", hold_owner)
        monkeypatch.setattr(asyncio, "wait", observe_wait)
        try:
            await host.receive_channel(
                CHANNEL,
                incoming("hold-first", "terminal-wait"),
            )
            await wait_for(lambda: ctx.storage.read_json("model.json", []))
            with monkeypatch.context() as short_timeout:
                short_timeout.setattr(activity, "INTERRUPT_TIMEOUT_SECONDS", 1)
                reload = asyncio.create_task(
                    host.reload("extension-contract", interrupt_tasks=True),
                )
                try:
                    await asyncio.wait_for(
                        terminal_entered.wait(),
                        WAIT_TIMEOUT,
                    )
                    with pytest.raises(PluginBusyError):
                        await asyncio.wait_for(
                            asyncio.shield(reload),
                            WAIT_TIMEOUT,
                        )
                    assert not terminal_cancelled.is_set()
                    assert not terminal_finished.is_set()
                    assert not transport_stopped.is_set()
                finally:
                    terminal_release.set()
                    if not reload.done():
                        owner_release.set()
                        reload.cancel()
                    await asyncio.wait_for(
                        asyncio.gather(reload, return_exceptions=True),
                        WAIT_TIMEOUT,
                    )
            await asyncio.wait_for(owner_waiting.wait(), WAIT_TIMEOUT)
            assert terminal_finished.is_set()
            events = ctx.storage.read_json("events.json")
            assert [(event["phase"], event["status"]) for event in events] == [
                ("start", "running"),
                ("end", "cancelled"),
            ]
            assert events[0]["run_id"] == events[1]["run_id"]
            retry = asyncio.create_task(host.reload("extension-contract"))
            try:
                await wait_for(lambda: retry.done() or retry_waiting.is_set())
                if retry.done():
                    await retry
                    pytest.fail("Reload finished before the channel call")
                assert owner_task is not None and not owner_task.done()
                assert not transport_stopped.is_set()
                assert not terminal_cancelled.is_set()
            finally:
                owner_release.set()
                await asyncio.wait_for(
                    asyncio.gather(retry, return_exceptions=True),
                    WAIT_TIMEOUT,
                )
            assert (await retry).ok
            assert transport_stopped.is_set()
        finally:
            terminal_release.set()
            owner_release.set()


@pytest.mark.parametrize("operation", ["stop", "reload", "unload"])
async def test_lifecycle_interrupt_closes_started_stream_once(
    tmp_path,
    operation,
):
    import json

    source = (
        SOURCE.replace(
            "            async def on_run(self, ctx, event):",
            """            async def on_stream(self, ctx, event):
                append('stream.json', {
                    'phase':event.phase, 'status':event.event.status,
                    'run_id':event.run_id,'text':event.text})
            async def on_run(self, ctx, event):""",
        )
        .replace(
            '                if "hold-first" in text:',
            """                yield ModelChunk(
                    (ContentBlock(text='visible-prefix'),), id='answer',
                )
                if 'hold-first' in text:""",
        )
        .replace(
            '"Routing contract",\n                Backend,\n            )',
            (
                '"Routing contract",\n                Backend, '
                "streaming=True,\n            )"
            ),
        )
    )
    root = tmp_path / "host"
    async with PluginTestHost(root) as host:
        ctx = await host.load(
            make_plugin(
                tmp_path,
                source,
                ["channels", "providers", "storage"],
            ),
        )
        await host.configure_chat_model("routing-provider", "routing-model")
        await host.start_channel(CHANNEL, {})
        await host.receive_channel(
            CHANNEL,
            incoming("hold-first", "stream-interrupt"),
        )
        await wait_for(
            lambda: any(
                row["phase"] == "delta"
                for row in ctx.storage.read_json("stream.json", [])
            ),
        )
        if operation == "stop":
            await host.stop_channel(CHANNEL)
        elif operation == "reload":
            assert (
                await host.reload("extension-contract", interrupt_tasks=True)
            ).ok
        else:
            assert (
                await host.unload("extension-contract", interrupt_tasks=True)
            ).clean
        data = root / "plugin-data/extension-contract"
        rows = json.loads((data / "stream.json").read_text())
        assert rows[0]["phase"] == "start"
        assert rows[-1]["phase"] == "end"
        assert [row["status"] for row in rows if row["phase"] == "end"] == [
            "cancelled",
        ]
        assert rows[-1]["text"] == "visible-prefix"
        events = json.loads((data / "events.json").read_text())
        assert [(event["phase"], event["status"]) for event in events] == [
            ("start", "running"),
            ("end", "cancelled"),
        ]
        assert {row["run_id"] for row in rows} == {events[0]["run_id"]}


@pytest.mark.parametrize("flag", [True, "true", "1", "yes"])
@pytest.mark.parametrize("cancel", [False, True])
async def test_temporary_runtime_keeps_recall_without_session(
    tmp_path,
    flag,
    cancel,
):
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await setup(host, tmp_path)
        workspace = await host._workspace("test")
        request = AgentRequest(
            session_id="temporary",
            user_id="user",
            channel="console",
            request_context={"qwenpaw.ephemeral": flag},
            input=[
                Message(
                    role="user",
                    content=[
                        TextContent(
                            text=(
                                "hold-first" if cancel else "temporary marker"
                            ),
                        ),
                    ],
                ),
            ],
        )

        async def consume():
            return [event async for event in workspace.stream_query(request)]

        task = asyncio.create_task(consume())
        if cancel:
            await wait_for(lambda: ctx.storage.read_json("model.json", []))
            assert not task.done()
            task.cancel()
            try:
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(asyncio.shield(task), WAIT_TIMEOUT)
            finally:
                if not task.done():
                    ctx.storage.write_json("release.json", True)
                    producers = await workspace.sessions.snapshot_active_tasks(
                        owner=workspace,
                    )
                    for producer in producers.values():
                        producer.cancel()
                    await asyncio.wait({task}, timeout=WAIT_TIMEOUT)
            assert ctx.storage.read_json("model-finished.json", []) == [
                "hold-first",
            ]
        else:
            await task
        catalog = workspace.transcript_store
        assert not catalog.has_session(
            session_id="temporary",
            user_id="user",
            channel="console",
        )
        history = HistoryStore(workspace.workspace_dir / "history.db")
        try:
            assert history.count("temporary") >= 1
        finally:
            history.close()
