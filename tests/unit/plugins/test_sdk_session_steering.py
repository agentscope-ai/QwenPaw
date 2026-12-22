# -*- coding: utf-8 -*-
"""Native session input through the SDK, model, tools, delivery and history."""

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi import BackgroundTasks
from PIL import Image

from qwenpaw.app.chats.api import ChatForkRequest, fork_chat_at_turn, get_chat
from qwenpaw.plugins.messages import Attachment, ContentBlock
from qwenpaw.plugins.testing import PluginTestHost
from qwenpaw.plugins.tools import ToolResult
from qwenpaw.runtime.session_input import (
    ExternalNotice,
    InputRoute,
    InputSource,
    SessionInput,
)
from qwenpaw.tool_calls import ToolCallStatus

from .sdk_author_fixture import make_plugin
from .test_sdk_channel_routing_contract import incoming

# These SDK plugins declare no third-party dependencies. Keep admission and
# reload real without scanning every package installed on the test machine.
pytestmark = pytest.mark.usefixtures("bounded_dependency_environment")

CHANNEL = "steering-channel"
SOURCE = """
from qwenpaw.plugins.channels import ChannelSpec
from qwenpaw.plugins.messages import ContentBlock
from qwenpaw.plugins.providers import ModelChunk, ModelInfo, ProviderSpec
from qwenpaw.plugins.tools import ToolSpec


class Plugin:
    def register(self, plugin):
        class Backend:
            async def start(self, ctx):
                pass

            async def stop(self, ctx):
                return True

            async def on_run(self, ctx, event):
                if hasattr(plugin, "observe_run"):
                    plugin.observe_run(event)

            async def send(self, ctx, message):
                sent = plugin.storage.read_json("sent.json", [])
                reply = {
                    "target": message.target,
                    "text": "".join(block.text for block in message.content),
                }
                plugin.storage.write_json("sent.json", [*sent, reply])

        async def read_sales(call, args):
            return await plugin.read_sales(call)

        async def generate(ctx, request):
            blocks = [
                block for message in request.messages for block in message.content
            ]
            call = {
                "tools": [t["function"]["name"] for t in request.tools],
                "texts": [block.text for block in blocks if block.type == "text"],
                "results": [(b.id, str(b.output)) for b in blocks if b.type == "tool_result"],
                "hints": [
                    [m.role, b.text or " ".join(p.text for p in b.output)]
                    for m in request.messages for b in m.content if b.type == "hint"
                ],
                "corrections": [
                    [m.attributes["id"], m.metadata["client_message_id"], m.name]
                    for m in request.messages
                    if m.role == "user" and m.metadata.get("input_kind") == "steer"
                ],
                "images": [
                    block.attachment.url for block in blocks if block.type == "image"
                ],
            }
            requests = plugin.storage.read_json("requests.json", [])
            plugin.storage.write_json("requests.json", [*requests, call])
            if hasattr(plugin, "choose_output"):
                block = await plugin.choose_output(call, len(requests))
            elif len(requests) in (0, 1):
                block = ContentBlock(
                    "tool_call", id=f"sales-{len(requests) + 1}", name="read_sales", arguments="{}"
                )
            else:
                block = ContentBlock(text="sorted")
            yield ModelChunk((block,), is_last=True)

        plugin.register_channel(ChannelSpec("steering-channel", "Steering channel", Backend))
        plugin.register_tool(ToolSpec(
            "read_sales", "Read sales", {"type": "object"}, read_sales, enabled=True,
        ))
        plugin.register_provider(ProviderSpec(
            "steering-provider", "Steering provider", generate,
            models=(ModelInfo("steering-model", "Steering model", supports_image=True),),
            require_api_key=False,
        ))


plugin = Plugin()
"""


@asynccontextmanager
async def sdk_channel(tmp_path):
    async with PluginTestHost(tmp_path / "host") as host:
        plugin = await host.load(
            make_plugin(
                tmp_path,
                SOURCE,
                ["channels", "providers", "tools", "storage"],
            ),
        )
        await host.configure_chat_model("steering-provider", "steering-model")
        await host.start_channel(CHANNEL, {})
        yield host, plugin, await host._workspace("test")


async def test_blocked_tool_accepts_channel_inputs_before_release(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.app.channels import manager
    from qwenpaw.app.channels.base import BaseChannel
    from qwenpaw.app.sessions.runtime import SessionRuntime

    monkeypatch.setattr(manager, "_CHANNEL_QUEUE_MAXSIZE", 3)
    monkeypatch.setattr(SessionRuntime, "max_pending", 3)

    first_tool_entered, release_first = asyncio.Event(), asyncio.Event()
    second_tool_entered, release_second = asyncio.Event(), asyncio.Event()
    handoffs = asyncio.Queue()
    finish_handoff = asyncio.Event()
    image_path = tmp_path / "sales.png"
    Image.new("RGB", (1, 1), "blue").save(image_path)
    image_url = "data:image/png;base64," + base64.b64encode(
        image_path.read_bytes(),
    ).decode("ascii")
    original = BaseChannel._deliver_session_input

    async def observe(channel, request, payload):
        receipt = await original(channel, request, payload)
        handoffs.put_nowait(receipt)
        if (
            receipt.disposition == "followup_queued"
            and not finish_handoff.is_set()
        ):
            await finish_handoff.wait()
            # A cancelled confirmation cannot return a waiting input's slot.
            raise asyncio.CancelledError
        return receipt

    monkeypatch.setattr(BaseChannel, "_deliver_session_input", observe)

    def in_thread(text, event_id, thread, *attachments):
        message = incoming(text, event_id)
        return replace(
            message,
            content=(*message.content, *attachments),
            thread_id=thread,
            reply_to=f"{thread}:message:{event_id}",
        )

    image = ContentBlock(
        "image",
        attachment=Attachment(image_path.as_uri(), "image/png"),
    )
    async with PluginTestHost(tmp_path / "host") as host:
        ctx = await host.load(
            make_plugin(
                tmp_path,
                SOURCE,
                ["channels", "providers", "tools", "storage"],
            ),
        )

        tool_calls = []

        async def read_sales(call):
            tool_calls.append(call)
            if call.tool_call_id == "sales-1":
                first_tool_entered.set()
                await release_first.wait()
            else:
                second_tool_entered.set()
                await release_second.wait()
            return ToolResult.text("sales table")

        # Bind the barrier to the registered tool using the loaded plugin instance.
        monkeypatch.setattr(ctx, "read_sales", read_sales, raising=False)
        await host.configure_chat_model("steering-provider", "steering-model")
        await host.start_channel(CHANNEL, {})
        workspace = await host._workspace("test")
        async with asyncio.timeout(20):
            try:
                await host.receive_channel(
                    CHANNEL,
                    in_thread("analyze-sales", "a", "sales"),
                )
                first = await handoffs.get()
                await first_tool_entered.wait()
                subscription = await workspace.sessions.attach(
                    first.session_id,
                )
                # Some channels deliver an upload before its caption.
                upload = in_thread("", "photo", "sales")
                await host.receive_channel(
                    CHANNEL,
                    replace(upload, content=(image,)),
                )
                corrections = []
                for message in (
                    in_thread("/steer east-only", "b", "sales"),
                    in_thread("/steer sort-by-total", "c", "sales"),
                ):
                    await host.receive_channel(CHANNEL, message)
                    receipt = await handoffs.get()
                    assert (receipt.run_id, receipt.disposition) == (
                        first.run_id,
                        "steer_accepted",
                    )
                    corrections.append(receipt)
                await host.receive_channel(
                    CHANNEL,
                    in_thread("different-thread", "d", "other"),
                )
                followup = await handoffs.get()
                assert followup.disposition == "followup_queued"

                queues = workspace.channel_manager._queue_manager
                channel = await workspace.channel_manager.get_channel(CHANNEL)
                last = channel.build_agent_request_from_native(
                    in_thread("fresh-message", "e", "last"),
                )
                lane = (CHANNEL, channel.get_debounce_key(last), 20)
                # The physical queue is empty, including while the third
                # message is between session admission and queue completion.
                in_flight = await queues.admit(*lane, last, timeout=0)
                assert in_flight.reason_code == "QUEUE_CAPACITY_TIMEOUT"
                finish_handoff.set()
                assert await queues.drain(CHANNEL, timeout=1)
                full = await queues.admit(*lane, last, timeout=0)
                assert full.reason_code == "QUEUE_CAPACITY_TIMEOUT"
                assert full.retryable
                async with asyncio.TaskGroup() as group:
                    waiting = group.create_task(queues.admit(*lane, last))
                    await asyncio.sleep(0)
                    assert not waiting.done()
                    release_first.set()
                    await second_tool_entered.wait()
                    assert all(r.status == "applied" for r in corrections)
                    assert (await asyncio.wait_for(waiting, 2)).accepted
                last_receipt = await handoffs.get()
                assert last_receipt.disposition == "followup_queued"
            finally:
                finish_handoff.set()
                release_first.set()
                release_second.set()
            stream = [
                json.loads(event.removeprefix("data: "))
                async for event in subscription.events()
            ]
            streamed_inputs = [
                event["content"]
                for event in stream
                if event.get("object") == "message"
                and event.get("role") == "user"
            ]
            assert streamed_inputs[0][0]["image_url"] == image_url
            assert [parts[-1]["text"] for parts in streamed_inputs] == [
                "east-only",
                "sort-by-total",
            ]
            assert await workspace.sessions.wait_all_done(5)
            assert all(
                receipt.run_id == first.run_id for receipt in corrections
            )
            assert followup.status == "completed"
            assert last_receipt.status == "completed"
            assert (
                len({first.run_id, followup.run_id, last_receipt.run_id}) == 3
            )
            assert followup.run_id and last_receipt.run_id
            (
                before,
                after,
                paired,
                successor,
                last_call,
            ) = ctx.storage.read_json(
                "requests.json",
                [],
            )
            assert "east-only" not in before["texts"]
            assert before["images"] == []
            assert after["images"] == [image_url]
            texts = after["texts"]
            assert (
                texts.count("east-only") == texts.count("sort-by-total") == 1
            )
            assert texts.index("east-only") < texts.index("sort-by-total")
            assert "different-thread" not in texts
            assert successor["texts"][-1] == "different-thread"
            assert last_call["texts"][-1] == "fresh-message"
            sent = ctx.storage.read_json("sent.json", [])
            sent_text = "\n".join(reply["text"] for reply in sent)
            assert "east-only" not in sent_text
            assert "sort-by-total" not in sent_text
            assert [
                reply["target"] for reply in sent if reply["text"] == "sorted"
            ] == ["sales:message:a", "other:message:d", "last:message:e"]
            assert [call.tool_call_id for call in tool_calls] == [
                "sales-1",
                "sales-2",
            ]
            assert [call.run_id for call in tool_calls] == [first.run_id] * 2
            assert tool_calls[0].identity == tool_calls[1].identity
            assert [call_id for call_id, _ in paired["results"]] == [
                "sales-1",
                "sales-2",
            ]
            assert all(
                "sales table" in result for _, result in paired["results"]
            )
            image_path.unlink()
            history = await get_chat(
                first.session_id,
                background_tasks=BackgroundTasks(),
                mgr=workspace.chat_manager,
                session=workspace.session,
                workspace=workspace,
            )
            authored = [m for m in history.messages if m.role == "user"]
            assert [m.content[-1].text for m in authored] == [
                "analyze-sales",
                "east-only",
                "sort-by-total",
                "different-thread",
                "fresh-message",
            ]
            stored = workspace.transcript_store.list_steers(
                session_id=last.session_id,
                user_id=last.user_id,
                channel=CHANNEL,
                turn_id=authored[1].metadata["qwenpaw_transcript_position"][
                    "turn_id"
                ],
            )
            # Replay shows the frozen image. The receipt keeps its submitted reference.
            assert stored[0]["user_message_id"] == authored[1].id
            assert stored[0]["content"][0]["image_url"] == image_path.as_uri()
            assert authored[1].content[0].image_url == image_url
            assert [m.metadata["sender_id"] for m in authored[1:3]] == [
                "allowed-name",
            ] * 2
            assert after["corrections"] == [
                [
                    m.id,
                    m.metadata["client_message_id"],
                    m.metadata["sender_id"],
                ]
                for m in authored[1:3]
            ]
            assert all(
                m.metadata["run_id"] == first.run_id for m in authored[1:3]
            )


CI_APP = """
from qwenpaw.plugins import SDKAccessError
from qwenpaw.plugins.apps import ChatRequest, PawApp

class Plugin:
    def register(self, plugin):
        app = PawApp(app_id="ci-feed")

        @app.route("/session")
        async def session(ctx, request):
            chat = (await ctx.sessions())[0]
            return {"id": chat.id}

        @app.route("/event", methods=("POST",))
        async def event(ctx, request):
            data = request.json()
            try:
                return await ctx.inject(data["id"], data["text"], data["event"])
            except SDKAccessError:
                return {"denied": True}

        @app.route("/ask", methods=("POST",))
        async def ask(ctx, request):
            if request.json()["background"]:
                return await ctx.start_task(ChatRequest("review CI"))
            return {"answer": (await ctx.chat("review CI")).text}

        plugin.register_app(app)

plugin = Plugin()
"""


async def test_app_inject_at_natural_steps(tmp_path):
    entered, release = asyncio.Event(), asyncio.Event()
    final, finish = asyncio.Event(), asyncio.Event()

    async def tool(_):
        entered.set()
        await release.wait()
        return ToolResult.text("checked")

    async def answer(call, index):
        if index == 1:
            return ContentBlock(
                "tool_call",
                id="check",
                name="read_sales",
                arguments="{}",
            )
        if index == 2:
            final.set()
            await finish.wait()
        return ContentBlock(text="done\n⟦ CI checkpoint ⟧")

    async with sdk_channel(tmp_path) as (host, plugin, workspace):
        plugin.choose_output, plugin.read_sales = answer, tool
        await host.load(
            make_plugin(
                tmp_path,
                CI_APP,
                ["apps"],
                plugin_id="ci",
                sdk_version="1.3",
            ),
        )
        chat_id = (await host.request("GET", "/api/ci-feed/session")).json()[
            "id"
        ]

        async def inject(text, event=None, **identity):
            response = await host.request(
                "POST",
                "/api/ci-feed/event",
                json={"id": chat_id, "text": text, "event": event or text},
                **identity,
            )
            return response.json()

        async def ask(background=False):
            response = await host.request(
                "POST",
                "/api/ci-feed/ask",
                json={"background": background},
            )
            assert response.status == 200, response.body
            return response.json()

        async with asyncio.timeout(20):
            assert (await ask())["answer"] == "done"
            idle = await inject("build-green")
            assert idle["status"] == "pending" and idle["run_id"] is None
            assert await inject("build-green") == idle
            assert (await inject("测" * 1400, "large"))[
                "reason"
            ] == "input_too_large"
            assert (await inject("changed", "build-green"))[
                "reason"
            ] == "idempotency_conflict"
            assert (await inject("forbidden", user_id="other"))["denied"]
            assert (await inject("forbidden", workspace_id="other"))["denied"]
            assert workspace.sessions.active_run(chat_id) is None
            assert len(plugin.storage.read_json("requests.json")) == 1
            task = asyncio.create_task(ask())
            try:
                await entered.wait()
                assert (await inject("build-green"))["status"] == "applied"
                assert (await inject("tests-green"))["status"] == "pending"
                release.set()
                await final.wait()
                assert (await inject("late-build"))["status"] == "pending"
            finally:
                release.set()
                finish.set()
                if not final.is_set():
                    task.cancel()
                await asyncio.wait_for(
                    asyncio.gather(task, return_exceptions=True),
                    5,
                )
            assert task.result()["answer"] == "done"
            assert (await inject("late-build"))["status"] == "pending"
            assert len(plugin.storage.read_json("requests.json")) == 3
            await ask(background=True)
            assert await workspace.sessions.wait_all_done(5)
            assert (await inject("late-build"))["status"] == "applied"
            baseline, first, second, restored = plugin.storage.read_json(
                "requests.json",
            )
            assert "build-green" not in str(baseline)
            assert "tests-green" not in str(first)
            assert "late-build" not in str(second)
            for sample in (first, second, restored):
                assert (
                    sum("build-green" in hint for _, hint in sample["hints"])
                    == 1
                )
                assert "ci-feed" in str(sample["hints"])
                assert "build-green" not in str(sample["texts"])
            assert "checked" in str(second["results"])
            assert "tests-green" in str(restored["hints"])
            assert "late-build" in str(restored["hints"])
            chat = await workspace.chat_manager.get_chat(chat_id)
            identity = dict(
                session_id=chat.session_id,
                user_id=chat.user_id,
                channel=chat.channel,
            )
            store = workspace.transcript_store
            state = str(store.read_runtime_state(**identity).state)
            history = str(store.get_page(**identity).messages)
            assert "build-green" in state and "build-green" not in history
            assert "CI checkpoint" in state and "CI checkpoint" not in history
            assert (await inject("revoked"))["status"] == "pending"
            workspace.sessions.notice_policy = lambda *_: None
            assert (await inject("vetoed"))["reason"] == "unauthorized_source"
            await ask()
            workspace.sessions.notice_policy = None
            assert (await inject("revoked"))[
                "reason"
            ] == "authorization_changed"
            assert (await inject("old-plugin"))["status"] == "pending"
            assert (await host.reload("ci")).ok
            cancelled = await inject("old-plugin")
            assert cancelled["status"] == "cancelled"
            assert cancelled["reason"] == "producer_released"
            assert (await inject("new-plugin"))["status"] == "pending"
            await ask()
            calls = plugin.storage.read_json("requests.json")
            assert len(calls) == 6
            last = calls[-1]
            assert "new-plugin" in str(last)
            assert "revoked" not in str(last) and "old-plugin" not in str(last)


async def deliver_report(workspace, chat_id):
    workspace.sessions.notice_policy = lambda event, view: (
        "inject_context"
        if event.source.actor == "investigator" and view.chat.id == chat_id
        else None
    )
    source = InputSource(
        channel="host",
        actor="investigator",
        sender="worker",
        conversation="case",
        event_ids=("check",),
    )
    report = SessionInput.for_notice(
        chat_id,
        source,
        ExternalNotice(topic="report", data="sales-ready"),
    )
    report.correlation_id = "case-1"
    return await workspace.deliver(report)


async def test_context_batch_survives_provider_failure_without_redelivery(
    tmp_path,
    admissions,
):
    async def answer(call, index):
        if index == 0:
            raise RuntimeError("provider offline")
        return ContentBlock(text="ok")

    async with sdk_channel(tmp_path) as (host, plugin, workspace):
        plugin.choose_output = answer
        chat = await workspace.chat_manager.get_or_create_chat(
            "same-session",
            "group",
            CHANNEL,
        )
        workspace.sessions.notice_policy = lambda *_: "inject_context"
        notices = [
            SessionInput.for_notice(
                chat.id,
                InputSource(
                    channel="ci",
                    actor="ci",
                    sender="test",
                    conversation="ci",
                    event_ids=(str(i),),
                ),
                ExternalNotice(topic="ci", data=f"result-{i} " + "x" * 3000),
            )
            for i in range(3)
        ]
        receipts = [await workspace.deliver(n) for n in notices]

        async def ask(event):
            await host.receive_channel(CHANNEL, incoming("check", event))
            receipt = await admissions.get()
            assert receipt.session_id == chat.id
            assert await workspace.sessions.wait_all_done(5)

        async with asyncio.timeout(15):
            await ask("first")
            assert [r.status for r in receipts] == [
                "applied",
                "applied",
                "pending",
            ]
            assert await workspace.deliver(notices[0]) is receipts[0]
            await ask("retry")
            assert receipts[2].status == "applied"
            failed, retry = plugin.storage.read_json("requests.json")
            assert "result-0" in str(failed) and "result-2" not in str(failed)
            for i in range(3):
                assert (
                    sum(f"result-{i}" in hint for _, hint in retry["hints"])
                    == 1
                )


async def test_passive_notices_wait_for_authorized_model_steps(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.app.sessions.runtime import SessionRuntime

    monkeypatch.setattr(SessionRuntime, "max_pending", 5)
    tool_entered, release_tool = asyncio.Event(), asyncio.Event()
    final_sample, release_sample = asyncio.Event(), asyncio.Event()
    reply_finished, release_run = asyncio.Event(), asyncio.Event()

    async def read_sales(_):
        tool_entered.set()
        await release_tool.wait()
        return ToolResult.text("sales table")

    async def answer(call, index):
        if index == 0:
            return ContentBlock(
                "tool_call",
                id="sales",
                name="read_sales",
                arguments="{}",
            )
        if index == 1:
            final_sample.set()
            await release_sample.wait()
        return ContentBlock(text="done")

    async with sdk_channel(tmp_path) as (host, plugin, workspace):
        plugin.choose_output = answer
        plugin.read_sales = read_sales
        channel = await workspace.channel_manager.get_channel(CHANNEL)
        chat = await workspace.chat_manager.get_or_create_chat(
            "same-session",
            "group",
            CHANNEL,
        )
        revoked, unavailable = set(), set()

        def policy(notice, view):
            if notice.input_id in unavailable:
                raise RuntimeError("Policy store unavailable")
            return None if notice.input_id in revoked else "inject"

        workspace.sessions.notice_policy = policy
        finish = workspace.chat_manager.mark_chat_finished

        async def finish_chat(chat_id, when):
            # The SDK has closed its input window while the run still exists.
            reply_finished.set()
            await release_run.wait()
            await finish(chat_id, when)

        monkeypatch.setattr(
            workspace.chat_manager,
            "mark_chat_finished",
            finish_chat,
        )

        async def notify(value, expected_run_id=None):
            return await workspace.deliver(
                SessionInput(
                    session_id=chat.id,
                    expected_run_id=expected_run_id,
                    source=InputSource(
                        channel="inventory",
                        actor="warehouse-agent",
                        sender="sensor-7",
                        conversation="sensors",
                        event_ids=(value,),
                    ),
                    route=InputRoute(fields={"thread_id": "orders"}),
                    payload=ExternalNotice(
                        topic="availability",
                        data={"reading": value},
                    ),
                ),
            )

        async def ask(text, thread="orders"):
            request = channel.build_agent_request_from_native(
                replace(incoming(text, text), thread_id=thread),
            )
            envelope = channel._session_input(
                chat.id,
                request,
                channel.session_source(),
            )
            return await workspace.deliver(envelope)

        async with asyncio.timeout(15):
            try:
                idle = await notify("IDLE_READING")
                assert idle.status == "pending"
                assert (await notify("IDLE_READING")).input_id == idle.input_id
                assert workspace.sessions.active_run(chat.id) is None
                expires = await notify("REVOKED_AFTER_FIRST_READ")

                first = await ask("check orders")
                await tool_entered.wait()
                assert expires.status == "applied"
                active_run = workspace.sessions.active_run(chat.id)
                assert "IDLE_READING" not in str(
                    active_run.inbox.agent.state_dict(),
                )
                revoked.add(expires.input_id)
                active = await notify("ACTIVE_READING")
                denied = await notify("REVOKED_READING")
                revoked.add(denied.input_id)
                unchecked = await notify("UNCHECKED_READING")
                unavailable.add(unchecked.input_id)
                assert (await notify("OVER_BUDGET")).reason == "inbox_full"
                assert idle.status == "applied" and active.status == "pending"
                release_tool.set()

                await final_sample.wait()
                targeted = await notify("FINAL_SAMPLE_READING", first.run_id)
                assert targeted.status == "pending"
                release_sample.set()
                await reply_finished.wait()
                assert (
                    workspace.sessions.active_run(chat.id).run_id
                    == first.run_id
                )
                late = await notify("LATE_READING")
                assert late.status == "pending"
            finally:
                release_tool.set()
                release_sample.set()
                release_run.set()
            assert await workspace.sessions.wait_all_done(5)
            assert workspace.sessions.active_run(chat.id) is None
            assert targeted.status == "unconsumed"
            assert targeted.run_id == first.run_id
            assert (unchecked.status, unchecked.reason) == (
                "failed",
                "authorization_unavailable",
            )
            assert (
                await notify("OLD_RUN_READING", first.run_id)
            ).reason == "stale_run"
            assert (
                first.status,
                active.status,
                denied.status,
                late.status,
            ) == (
                "completed",
                "applied",
                "failed",
                "pending",
            )
            await ask("unrelated question", "other")
            assert await workspace.sessions.wait_all_done(5)
            assert late.status == "pending"
            await ask("check orders again")
            assert await workspace.sessions.wait_all_done(5)
            assert late.status == "applied"

        before, after, unrelated, next_run = plugin.storage.read_json(
            "requests.json",
            [],
        )
        for sample, reading in (
            (before, "IDLE_READING"),
            (after, "ACTIVE_READING"),
            (next_run, "LATE_READING"),
        ):
            [(role, context)] = [
                hint for hint in sample["hints"] if reading in hint[1]
            ]
            assert role == "assistant"
            assert all(
                word in context
                for word in ("warehouse-agent", "sensor-7", "availability")
            )
        assert "ACTIVE_READING" not in str(before)
        assert "IDLE_READING" in str(after)
        assert "REVOKED_AFTER_FIRST_READ" in str(before)
        assert "REVOKED_AFTER_FIRST_READ" not in str(
            [after, unrelated, next_run],
        )
        assert "IDLE_READING" not in str(unrelated)
        assert "ACTIVE_READING" not in str(unrelated)
        assert "LATE_READING" not in str([before, after, unrelated])
        assert "REVOKED_READING" not in str(
            [before, after, unrelated, next_run],
        )
        assert "UNCHECKED_READING" not in str(
            [before, after, unrelated, next_run],
        )
        assert "FINAL_SAMPLE_READING" not in str(next_run)
        assert "sales table" in dict(after["results"])["sales"]
        history = await get_chat(
            chat.id,
            background_tasks=BackgroundTasks(),
            mgr=workspace.chat_manager,
            session=workspace.session,
            workspace=workspace,
        )
        assert [
            m.content[0].text for m in history.messages if m.role == "user"
        ] == ["check orders", "unrelated question", "check orders again"]
        turn_id = history.messages[0].metadata["qwenpaw_transcript_position"][
            "turn_id"
        ]
        child = await fork_chat_at_turn(
            chat.id,
            ChatForkRequest(turn_id=turn_id),
            workspace.chat_manager,
            workspace,
        )
        for conversation in (chat, child):
            identity = dict(
                session_id=conversation.session_id,
                user_id=conversation.user_id,
                channel=conversation.channel,
            )
            store = workspace.transcript_store
            snapshot = store.read_runtime_state(**identity)
            transcript = store.get_page(**identity)
            assert "check orders" in str(snapshot.state)
            assert "check orders" in str(transcript.messages)
            for reading in ("IDLE_READING", "ACTIVE_READING", "LATE_READING"):
                assert reading not in str(snapshot.state)
                assert reading not in str(transcript.messages)


@pytest.fixture
def admissions(monkeypatch):
    from qwenpaw.app.channels.base import BaseChannel

    admitted = asyncio.Queue()
    deliver = BaseChannel._deliver_session_input

    async def observe(channel, request, payload):
        receipt = await deliver(channel, request, payload)
        admitted.put_nowait(receipt)
        return receipt

    monkeypatch.setattr(BaseChannel, "_deliver_session_input", observe)
    return admitted


@pytest.mark.parametrize(
    "command,boundary",
    [
        ("/steer", "next"),
        ("/queue", "next"),
        ("/steer", "last_iteration"),
        ("/steer", "revoked"),
        ("/queue", "goal"),
    ],
)
async def test_busy_command_reaches_model_at_its_execution_boundary(
    tmp_path,
    monkeypatch,
    admissions,
    command,
    boundary,
):
    sampling, finish_sample = asyncio.Event(), asyncio.Event()
    lifecycle = []
    if boundary == "last_iteration":
        monkeypatch.setattr(
            "qwenpaw.runtime.builder._resolve_react_iterations",
            lambda *_: 1,
        )

    question = "/goal stock price" if boundary == "goal" else "stock price"

    async def answer(call, index):
        if index == 0:
            sampling.set()
            await finish_sample.wait()
            return ContentBlock(text="share price\n⟦ checkpoint ⟧")
        assert "switch to dinner" in call["texts"]
        return ContentBlock(text="dinner menu\n⟦ checkpoint ⟧")

    async with sdk_channel(tmp_path) as (host, plugin, workspace):
        if boundary == "goal":
            from qwenpaw.hooks.request_setup.contextvars_hook import (
                ContextVarsSetupHook,
            )
            from qwenpaw.modes.goal.goal_mode import GoalMode

            workspace.mode_config_overrides = {"goal": {"max_iterations": 3}}
            workspace.bootstrap_plugins(
                builtin_mode_clses=[GoalMode],
                builtin_hook_clses=[ContextVarsSetupHook],
            )
        plugin.choose_output = answer
        plugin.observe_run = lifecycle.append
        async with asyncio.timeout(10):
            try:
                await host.receive_channel(
                    CHANNEL,
                    replace(
                        incoming(question, "a"),
                        thread_id="topic",
                        reply_to="route-a",
                    ),
                )
                first = await admissions.get()
                await sampling.wait()
                if boundary == "next":
                    report = await deliver_report(workspace, first.session_id)
                    assert report.status == "pending"
                follow_up = incoming(f"{command} switch to dinner", "b")
                if boundary == "revoked":
                    from qwenpaw.agents import utils

                    image_path = tmp_path / "sales.png"
                    Image.new("RGB", (1, 1), "blue").save(image_path)
                    image = ContentBlock(
                        "image",
                        attachment=Attachment(
                            image_path.as_uri(),
                            "image/png",
                        ),
                    )
                    follow_up = replace(
                        follow_up,
                        content=(*follow_up.content, image),
                    )
                    prepare = utils.process_file_and_media_blocks_in_message
                    channel = await workspace.channel_manager.get_channel(
                        CHANNEL,
                    )

                    async def revoke_during_read(message):
                        await prepare(message)
                        channel.access_control_group = True
                        channel._get_acl_store().add_to_blacklist(
                            CHANNEL,
                            "allowed-id",
                        )

                    monkeypatch.setattr(
                        utils,
                        "process_file_and_media_blocks_in_message",
                        revoke_during_read,
                    )
                follow_up = replace(
                    follow_up,
                    thread_id="topic",
                    reply_to="route-b",
                )
                await host.receive_channel(CHANNEL, follow_up)
                second = await admissions.get()
                assert second.status == "pending"
                assert len(plugin.storage.read_json("requests.json")) == 1
                if command == "/steer":
                    assert (second.disposition, second.run_id) == (
                        "steer_accepted",
                        first.run_id,
                    )
                    if boundary == "next":
                        await host.receive_channel(CHANNEL, follow_up)
                        assert await admissions.get() is second
                    ack = {"text": "已收到对当前任务的补充。", "target": "route-b"}
                    assert plugin.storage.read_json("sent.json") == [ack]
                else:
                    assert second.disposition == "followup_queued"
            finally:
                finish_sample.set()
            assert await workspace.sessions.wait_all_done(5)
            sent = plugin.storage.read_json("sent.json", [])
            starts = [
                event.run_id for event in lifecycle if event.phase == "start"
            ]
            if boundary == "revoked":
                assert (second.status, second.reason) == (
                    "failed",
                    "authorization_changed",
                )
                assert len(plugin.storage.read_json("requests.json")) == 1
                assert sent[0] == ack
                assert [m["target"] for m in sent[1:]].count("route-b") == 1
                assert sent[-1] == {
                    "text": "share price",
                    "target": "route-a",
                }
                return
            if boundary == "goal":
                assert starts == [first.run_id, second.run_id]
                assert second.status == "completed"
                assert (
                    "switch to dinner"
                    in plugin.storage.read_json("requests.json")[1]["texts"]
                )
                return
            if boundary == "last_iteration":
                assert starts == [first.run_id]
                assert first.status == "completed"
                assert second.status == "unconsumed"
                assert len(plugin.storage.read_json("requests.json")) == 1
                assert sent == [
                    ack,
                    {"text": "share price", "target": "route-a"},
                    {
                        "text": "当前任务未能使用这条补充。请作为新消息发送。",
                        "target": "route-b",
                    },
                ]
                return
            assert len(plugin.storage.read_json("requests.json")) == 2
            assert report.status == "applied" and report.run_id == starts[-1]
            hints = str(plugin.storage.read_json("requests.json")[1]["hints"])
            assert all(
                value in hints
                for value in ("sales-ready", "case-1", "investigator")
            )
            if command == "/steer":
                assert starts == [first.run_id]
                assert sent == [
                    ack,
                    {"text": "dinner menu", "target": "route-a"},
                ]
            else:
                assert starts == [first.run_id, second.run_id]
                assert first.run_id != second.run_id
                assert sent[0]["text"].startswith(
                    f"#{second.queue_number} 已进入消息队列。",
                )
                assert sent[0]["target"] == "route-b"
                assert [reply["text"] for reply in sent[1:]] == [
                    "share price",
                    "dinner menu",
                ]
            history = await get_chat(
                first.session_id,
                background_tasks=BackgroundTasks(),
                mgr=workspace.chat_manager,
                session=workspace.session,
                workspace=workspace,
            )
            assert [
                (message.role, block.text)
                for message in history.messages
                for block in message.content
                if getattr(block, "text", None)
            ] == [
                ("user", "stock price"),
                ("assistant", "share price"),
                ("user", "switch to dinner"),
                ("assistant", "dinner menu"),
            ]


async def test_stop_all_preempts_blocked_queue_listing(
    tmp_path,
    admissions,
    monkeypatch,
):
    sampling = asyncio.Event()
    listing = asyncio.Event()
    release = asyncio.Event()

    async def answer(call, index):
        sampling.set()
        await release.wait()
        return ContentBlock(text="done")

    async with sdk_channel(tmp_path) as (host, plugin, workspace):
        plugin.choose_output = answer
        channel = await workspace.channel_manager.get_channel(CHANNEL)
        send = channel._send_session_feedback

        async def feedback(request, text):
            if (
                len(request.input[0].content) == 1
                and request.input[0].content[0].text == "/queue"
            ):
                listing.set()
                await release.wait()
            await send(request, text)

        monkeypatch.setattr(channel, "_send_session_feedback", feedback)

        async def receive(event, *parts):
            await host.receive_channel(
                CHANNEL,
                replace(
                    incoming(parts[0], event),
                    content=tuple(ContentBlock(text=p) for p in parts),
                ),
            )

        try:
            async with asyncio.timeout(10):
                await receive("a", "stocks")
                current = await admissions.get()
                await sampling.wait()
                await receive("b", "/queue", "dinner")
                waiting = await admissions.get()
                assert waiting.disposition == "followup_queued"
                for command in ("/cancel all", "/stop all", "/sendnow #1"):
                    for parts in (
                        (command, "explain this"),
                        (command + " explain this",),
                    ):
                        await receive("-".join(parts), *parts)
                        assert (
                            await admissions.get()
                        ).disposition == "rejected"
                        assert waiting.status == "pending"
                        assert current.status != "cancelled"
                await receive("show", "/queue")
                await listing.wait()
                await receive("stop", " ", "/stop all", "\n")
                assert (await admissions.get()).status == "completed"
                assert await workspace.sessions.wait_all_done(3)
                assert current.status == waiting.status == "cancelled"
                assert len(plugin.storage.read_json("requests.json")) == 1
        finally:
            release.set()
        assert (
            await asyncio.wait_for(admissions.get(), 3)
        ).status == "completed"


@pytest.mark.parametrize(
    ("action", "scope"),
    [
        ("fifo", "sender"),
        ("fifo", "group"),
        ("promote", "group"),
        ("cancel all", "group"),
        ("stop all", "group"),
    ],
)
async def test_native_waiting_inputs_keep_their_own_identity(
    tmp_path,
    admissions,
    action,
    scope,
    monkeypatch,
):
    from qwenpaw.app.channels import input_capacity

    monkeypatch.setattr(input_capacity, "MAX_WAITING", 2)
    budget = input_capacity.InputBudget(4, input_capacity.MAX_INPUT_BYTES)
    monkeypatch.setattr(input_capacity, "admitted", budget)
    sampling, release = asyncio.Event(), asyncio.Event()

    async def answer(call, index):
        if index == 0:
            sampling.set()
            await release.wait()
        return ContentBlock(text="Answer " + call["texts"][-1])

    async with sdk_channel(tmp_path) as (host, plugin, workspace):
        plugin.choose_output = answer
        if action == "promote":
            # Keep both sides of the first rollover pending at the same time.
            (Path(workspace.workspace_dir) / ".queue-sequence").write_text(
                "998",
                encoding="ascii",
            )
            first, second = "999", "A1"
        else:
            first, second = "1", "2"

        async def send(text, event, **identity):
            message = incoming(text, event, scope=scope, **identity)
            if text == "dinner" and scope == "sender":
                message = replace(
                    message,
                    content=(ContentBlock(text="/queue"), *message.content),
                )
            await host.receive_channel(CHANNEL, message)
            return await admissions.get()

        async with asyncio.timeout(10):
            try:
                current = await send("stocks", "a")
                await sampling.wait()
                dinner = await send("dinner", "b")
                travel = await send("travel", "c")
                assert (
                    dinner.disposition
                    == travel.disposition
                    == "followup_queued"
                )
                assert (
                    dinner.queue_number
                    and travel.queue_number > dinner.queue_number
                )
                assert (await send("travel", "c")) is travel
                assert (await send("dinner", "b")) is dinner
                confirmations = plugin.storage.read_json("sent.json")
                # The two retries above must not duplicate either acknowledgement.
                assert [m["text"] for m in confirmations] == [
                    f"#{number} {preview}已进入消息队列。\n\n"
                    f"/queue 查看队列 | /sendnow #{number} 立即处理 | "
                    f"/cancel #{number} 取消该条 | /stop 停止当前任务 | "
                    "/stop all 停止当前任务并清空队列"
                    for number, preview in (
                        (
                            first,
                            "【dinner】" if scope == "sender" else "",
                        ),
                        (
                            second,
                            "【travel】" if scope == "sender" else "",
                        ),
                    )
                ]
                if action == "promote":
                    invalid = await send(
                        f"/stop #{second}",
                        "wrong-command",
                    )
                    assert invalid.reason == "unexpected_stop_arguments"
                    hint = plugin.storage.read_json("sent.json")[-1]["text"]
                    assert "停止当前任务" in hint and "/cancel #" in hint
                    assert travel.status == "pending"
                    refused = await send("/sendnow overflow", "full")
                    assert refused.reason == "inbox_full"
                    feedback = plugin.storage.read_json("sent.json")[-1][
                        "text"
                    ]
                    assert "队列已满" in feedback and "/queue" in feedback
                    assert budget.count == 3
                await send("/queue", "show")
                listing = plugin.storage.read_json("sent.json")[-1]["text"]
                assert listing.split("\n\n") == [
                    "你的消息队列（2 条）",
                    f"#{first}" + (" dinner" if scope == "sender" else ""),
                    f"#{second}" + (" travel" if scope == "sender" else ""),
                    "可用命令（N 为消息编号）",
                    "/sendnow #N 立即处理 | /cancel #N 取消该条 | "
                    "/cancel all 清空队列 | /stop 停止当前任务 | "
                    "/stop all 停止当前任务并清空队列",
                ]
                assert len(plugin.storage.read_json("requests.json")) == 1
                if action == "promote":
                    for old in ("/cancel #1000", "/sendnow #1000"):
                        assert (
                            await send(old, old)
                        ).reason == "invalid_queue_command"
                    assert dinner.status == travel.status == "pending"
                    other = await send(
                        f"/cancel #{second}",
                        "other",
                        sender="bob",
                        acl="bob",
                    )
                    assert other.reason == "unknown_input"
                    # A thread ID can have the same spelling as a reply handle.
                    command = incoming(
                        f"/cancel #{second}",
                        "other-thread",
                    )
                    await host.receive_channel(
                        CHANNEL,
                        replace(command, thread_id=command.reply_to),
                    )
                    assert (await admissions.get()).reason == "unknown_input"
                    await send(f"/cancel #{first}", "delete")
                    assert dinner.status == "cancelled"
                    assert budget.count == 2
                    stale = await send(
                        f"/sendnow #{first}",
                        "stale",
                    )
                    assert stale.reason == "unknown_input"
                    assert current.status != "cancelled"
                    await send(f"/sendnow #{second}", "now")
                elif action.endswith("all"):
                    await send("/" + action, "clear")
                    assert dinner.status == travel.status == "cancelled"
                    if action == "cancel all":
                        fresh = await send("summary", "d")
                        assert plugin.storage.read_json("sent.json")[-1][
                            "text"
                        ].startswith(f"#{fresh.queue_number} 已进入消息队列。")
            finally:
                release.set()
            assert await workspace.sessions.wait_all_done(3)
            assert (budget.count, budget.used) == (0, 0)
            answers = [
                m["text"]
                for m in plugin.storage.read_json("sent.json")
                if m["text"].startswith("Answer ")
            ]
            assert (
                answers
                == {
                    "fifo": [
                        "Answer stocks",
                        "Answer dinner",
                        "Answer travel",
                    ],
                    "promote": ["Answer travel"],
                    "cancel all": ["Answer stocks", "Answer summary"],
                    "stop all": [],
                }[action]
            )


@pytest.mark.parametrize(
    "busy_message,scenario",
    [
        ("/sendnow switch to dinner", None),
        ("/stop", None),
        pytest.param("/stop", "other_chat", id="stop-by-session-address"),
        pytest.param("/stop", "queued", id="stop-keeps-queued-work"),
        pytest.param(
            "/sendnow switch to dinner",
            "join",
            id="join-reservation",
        ),
    ],
)
async def test_native_interrupt_or_stop_joins_foreground_tool(
    tmp_path,
    admissions,
    busy_message,
    scenario,
):
    entered, cancelled, release = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    finished = asyncio.Event()
    tool_runs = []
    lifecycle = []

    async def read_sales(call):
        tool_runs.append(call.run_id)
        entered.set()
        try:
            await release.wait()
            return ToolResult.text("share price")
        except asyncio.CancelledError:
            cancelled.set()
            await release.wait()
            raise
        finally:
            finished.set()

    async def answer(call, index):
        if index == 0:
            return ContentBlock(
                "tool_call",
                id="sales",
                name="read_sales",
                arguments="{}",
            )
        assert finished.is_set()
        return ContentBlock(
            text="answer: " + call["texts"][-1] + "\n⟦ checkpoint ⟧",
        )

    async with sdk_channel(tmp_path) as (host, plugin, workspace):
        plugin.choose_output = answer
        plugin.read_sales = read_sales
        plugin.observe_run = lifecycle.append

        async def submit(text, identifier):
            await host.receive_channel(CHANNEL, incoming(text, identifier))
            return await admissions.get()

        async with asyncio.timeout(10):
            try:
                first = await submit("stock price", "a")
                await entered.wait()
                if scenario == "join":
                    report = await deliver_report(workspace, first.session_id)
                    assert report.status == "pending"
                if scenario in ("queued", "join"):
                    queued = await submit("/queue send report", "d")
                    assert queued.disposition == "followup_queued"
                if scenario == "queued":
                    await host.receive_channel(
                        CHANNEL,
                        replace(
                            incoming(
                                "library hours",
                                "bob",
                                sender="bob",
                                acl="bob",
                            ),
                            reply_to="target:allowed-name",
                        ),
                    )
                    other = await admissions.get()
                    assert other.disposition == "followup_queued"
                if scenario == "other_chat":
                    target = await workspace.chat_manager.get_chat(
                        first.session_id,
                    )
                    command = f"/stop session={target.session_id}"
                    await host.receive_channel(
                        CHANNEL,
                        replace(
                            incoming(
                                command,
                                "wrong-owner",
                                sender="bob",
                                acl="bob",
                            ),
                            session_id="another-session",
                        ),
                    )
                    denied = await admissions.get()
                    assert denied.disposition == "rejected"
                    assert not cancelled.is_set()
                    await host.receive_channel(
                        CHANNEL,
                        replace(
                            incoming(command, "b"),
                            session_id="another-session",
                            reply_to="command-origin",
                        ),
                    )
                else:
                    await host.receive_channel(
                        CHANNEL,
                        incoming(busy_message, "b"),
                    )
                await cancelled.wait()
                assert tool_runs == [first.run_id]
                assert len(plugin.storage.read_json("requests.json")) == 1
                assert not finished.is_set()
                if busy_message != "/stop":
                    second = await admissions.get()
                    assert second.disposition == "interrupt_accepted"
                if scenario == "join":
                    steer = await submit("/steer more stocks", "steer")
                    assert (steer.disposition, steer.reason) == (
                        "rejected",
                        "run_not_accepting_steering",
                    )
                    stop = await submit("/stop", "stop")
                    assert (stop.disposition, stop.reason) == (
                        "rejected",
                        "run_already_stopping",
                    )
                    later = await submit("/queue buy groceries", "e")
                    assert later.disposition == "followup_queued"
                    assert (second.disposition, second.status) == (
                        "interrupt_accepted",
                        "claimed",
                    )
                    third = await submit("/sendnow take a trip", "c")
                    assert second.status == "claimed"
                    assert third.disposition == "interrupt_accepted"
                    assert queued.status == later.status == "pending"
                    assert len(plugin.storage.read_json("requests.json")) == 1
            finally:
                release.set()
            assert await workspace.sessions.wait_all_done(5)
            assert first.status == "cancelled"
            assert finished.is_set()
            if busy_message == "/stop":
                stopped = await admissions.get()
                assert (
                    stopped.disposition,
                    stopped.status,
                    stopped.run_id,
                ) == ("stopped", "completed", first.run_id)
            sent = [
                row["text"]
                for row in plugin.storage.read_json("sent.json", [])
            ]
            assert not any("share price" in text for text in sent)
            answers = [text for text in sent if text.startswith("answer: ")]
            starts = [
                event.run_id for event in lifecycle if event.phase == "start"
            ]
            if scenario == "queued":
                assert starts == [first.run_id, queued.run_id, other.run_id]
                assert len(set(starts)) == 3
                assert queued.status == other.status == "completed"
                assert answers == [
                    "answer: send report",
                    "answer: library hours",
                ]
                assert sent.count("当前任务已停止。\n队列中的消息将继续处理。") == 1
            elif busy_message == "/stop":
                assert starts == [first.run_id]
                assert not answers
                assert "当前任务已停止。" in sent
                if scenario == "other_chat":
                    assert {
                        "text": "当前任务已停止。",
                        "target": "command-origin",
                    } in plugin.storage.read_json("sent.json", [])
            elif scenario == "join":
                assert starts == [
                    first.run_id,
                    second.run_id,
                    queued.run_id,
                    later.run_id,
                ]
                assert len(set(starts)) == 4
                assert (
                    second.status
                    == queued.status
                    == later.status
                    == "completed"
                )
                assert (
                    third.status == "applied" and third.run_id == second.run_id
                )
                assert answers == [
                    "answer: take a trip",
                    "answer: send report",
                    "answer: buy groceries",
                ]
                calls = plugin.storage.read_json("requests.json")
                assert (
                    report.status == "applied"
                    and report.run_id == second.run_id
                )
                assert "sales-ready" in str(calls[1]["hints"])
                assert calls[1]["texts"][-2:] == [
                    "switch to dinner",
                    "take a trip",
                ]
                assert [entry[1] for entry in calls[1]["corrections"]] == [
                    third.input_id,
                ]
                assert "more stocks" not in str(calls)
                history = await get_chat(
                    first.session_id,
                    background_tasks=BackgroundTasks(),
                    mgr=workspace.chat_manager,
                    session=workspace.session,
                    workspace=workspace,
                )
                assert [
                    block.text
                    for msg in history.messages
                    if msg.role == "user"
                    for block in msg.content
                    if getattr(block, "text", None)
                ] == [
                    "stock price",
                    "switch to dinner",
                    "take a trip",
                    "send report",
                    "buy groceries",
                ]
                assert "当前任务无法接收补充消息。" in sent
                assert "当前任务正在停止，请稍候。" in sent
            else:
                assert starts == [first.run_id, second.run_id]
                assert first.run_id != second.run_id
                assert second.status == "completed"
                assert answers == ["answer: switch to dinner"]


async def test_foreground_stop_joins_actual_sdk_tool_cleanup(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.plugins import custody

    entered, release, wrapper_done = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    producers = []

    async def read_sales(call):
        producers.append(asyncio.current_task())
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    pass

    original = custody.stop_task

    async def stop(producer, label):
        if label == "tool:read_sales":
            producer.cancel()
            wrapper_done.set()
            raise TimeoutError("SDK producer is still cleaning up")
        await original(producer, label)

    monkeypatch.setattr(custody, "stop_task", stop)
    async with PluginTestHost(tmp_path / "host") as host:
        plugin = await host.load(
            make_plugin(
                tmp_path,
                SOURCE,
                ["channels", "providers", "tools", "storage"],
            ),
        )
        monkeypatch.setattr(plugin, "read_sales", read_sales, raising=False)
        await host.configure_chat_model("steering-provider", "steering-model")
        await host.start_channel(CHANNEL, {})
        workspace = await host._workspace("test")
        coordinator = host._app_services.tool_coordinator
        async with asyncio.timeout(12):
            try:
                await host.receive_channel(CHANNEL, incoming("Run A", "a"))
                await entered.wait()
                (chat_id,) = await workspace.sessions.list_active_tasks()
                run = workspace.sessions.active_run(chat_id)
                entry = coordinator.get("sales-1", run.run_id)
                assert await coordinator.cancel("sales-1", force=True)
                stopping = asyncio.create_task(
                    workspace.sessions.request_stop(chat_id),
                )
                await wrapper_done.wait()
                # The SDK wrapper has returned while its producer is still live.
                _, pending = await asyncio.wait({stopping}, timeout=0.05)
                assert pending and not producers[0].done()
                assert not entry.background_task.done()
            finally:
                release.set()
            assert await stopping
            assert producers[0].done() and run.outcome == "cancelled"


@pytest.mark.parametrize("first_outcome", ["completed", "cancelled"])
async def test_late_tool_result_keeps_original_run_ownership(
    tmp_path,
    monkeypatch,
    first_outcome,
):
    old_call, new_call = asyncio.Event(), asyncio.Event()
    old_reasoning, release_old, release_new = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    observed = []
    delivered = {}
    callbacks = {}
    model_inputs = []
    finished = asyncio.Event()
    third_started = asyncio.Event()
    monkeypatch.setattr(
        "qwenpaw.tool_calls._coordinator._COMPLETED_CACHE_MAX",
        1,
    )

    async def business_service(request):
        call_id = request.headers["X-Tool-Call-ID"]
        delivered[call_id] = request.headers["X-Run-ID"]
        is_old_call = call_id == "sales-0"
        entered, release, result = (
            (old_call, release_old, "LATE_RESULT_FROM_A")
            if is_old_call
            else (new_call, release_new, "RESULT_FROM_B")
        )
        entered.set()
        await release.wait()
        return httpx.Response(200, text=result)

    async def read_sales(call):
        observed.append(call)
        callback = asyncio.create_task(
            client.post(
                "/sales",
                headers={
                    "X-Run-ID": call.run_id,
                    "X-Tool-Call-ID": call.tool_call_id,
                },
            ),
        )
        callbacks[call.tool_call_id] = callback
        # The business operation can finish after the SDK invocation is cancelled.
        response = await asyncio.shield(callback)
        return ToolResult.text(response.raise_for_status().text)

    async def choose_output(call, index):
        model_inputs.append(call)
        if index in (0, 2):
            return ContentBlock(
                "tool_call",
                id=f"sales-{index}",
                name="read_sales",
                arguments="{}",
            )
        if index == 1:
            old_reasoning.set()
            if first_outcome == "cancelled":
                await release_old.wait()
            return ContentBlock(text="A finished")
        if index == 4:
            third_started.set()
            if first_outcome == "completed":
                return ContentBlock(text="C finished")
        if index in (4, 5):
            listing = index == 4
            arguments = (
                {}
                if listing
                else {
                    "run_id": first.run_id,
                    "tool_call_id": "sales-0",
                }
            )
            return ContentBlock(
                "tool_call",
                id="list-background" if listing else "read-background",
                name="read_background_result",
                arguments=json.dumps(arguments),
            )
        if index == 6:
            return ContentBlock(text="C finished")
        return ContentBlock(text="B finished")

    async with (
        PluginTestHost(tmp_path / "host") as host,
        httpx.AsyncClient(
            transport=httpx.MockTransport(business_service),
            base_url="http://business.test",
        ) as client,
    ):
        plugin = await host.load(
            make_plugin(
                tmp_path,
                SOURCE,
                ["channels", "providers", "tools", "storage"],
            ),
        )
        monkeypatch.setattr(plugin, "read_sales", read_sales, raising=False)
        monkeypatch.setattr(
            plugin,
            "choose_output",
            choose_output,
            raising=False,
        )
        await host.configure_chat_model("steering-provider", "steering-model")
        await host.start_channel(CHANNEL, {})
        workspace = await host._workspace("test")
        coordinator = host._app_services.tool_coordinator
        coordinator.set_agent_tool_timeout(
            workspace.agent_id,
            "read_sales",
            60,
        )

        async def completion(entry):
            if entry.ctx.run_id == first.run_id:
                finished.set()

        coordinator.on_completion(completion)
        async with asyncio.timeout(15):
            try:
                await host.receive_channel(CHANNEL, incoming("Run A", "a"))
                await old_call.wait()
                keys = await workspace.sessions.list_active_tasks()
                assert len(keys) == 1
                chat_id = keys[0]
                first = workspace.sessions.active_run(chat_id)
                old_identity = observed[0].identity
                assert observed[0].run_id == first.run_id
                assert observed[0].tool_call_id == "sales-0"
                assert await coordinator.extend_kill_deadline(
                    "sales-0",
                    seconds=60,
                )
                assert await coordinator.request_offload("sales-0")
                await old_reasoning.wait()
                assert "read_background_result" in model_inputs[1]["tools"]
                if first_outcome == "cancelled":
                    assert await workspace.sessions.request_stop(chat_id)
                else:
                    assert await workspace.sessions.wait_all_done(5)
                assert first.outcome == first_outcome

                await host.receive_channel(CHANNEL, incoming("Run B", "b"))
                await new_call.wait()
                second = workspace.sessions.active_run(chat_id)
                new_identity = observed[1].identity
                assert old_identity.session_id == new_identity.session_id
                assert observed[1].run_id == second.run_id != first.run_id
                assert observed[1].tool_call_id == "sales-2"
                release_old.set()
                await finished.wait()
                assert (
                    await callbacks["sales-0"]
                ).text == "LATE_RESULT_FROM_A"
                old_entry = coordinator.get("sales-0", first.run_id)
                assert old_entry.status == ToolCallStatus.COMPLETED
                assert [
                    block.text for block in old_entry.final_response.content
                ] == ["LATE_RESULT_FROM_A"]
                assert (
                    coordinator.get("sales-2", second.run_id).status
                    == ToolCallStatus.RUNNING
                )
                assert observed[0].run_id == first.run_id
                release_new.set()
                assert await workspace.sessions.wait_all_done(5)
            finally:
                release_old.set()
                release_new.set()
                await asyncio.gather(
                    *callbacks.values(),
                    return_exceptions=True,
                )

        assert delivered == {"sales-0": first.run_id, "sales-2": second.run_id}
        assert any(
            "RESULT_FROM_B" in result
            for _, result in model_inputs[-1]["results"]
        ), [call["results"] for call in model_inputs]
        assert all(
            "LATE_RESULT_FROM_A" not in str(call) for call in model_inputs[:-1]
        )
        if first_outcome == "completed":
            assert model_inputs[-1]["texts"].count("LATE_RESULT_FROM_A") == 1
        else:
            assert "LATE_RESULT_FROM_A" not in str(model_inputs[-1])
        assert second.outcome == "completed"
        chat = await workspace.chat_manager.get_chat(chat_id)
        identity = dict(
            session_id=chat.session_id,
            user_id=chat.user_id,
            channel=CHANNEL,
        )
        history = workspace.transcript_store.get_page(**identity)
        snapshot = workspace.transcript_store.read_runtime_state(**identity)
        if first_outcome == "cancelled":
            assert "LATE_RESULT_FROM_A" not in str(history.messages)
            assert "LATE_RESULT_FROM_A" not in str(snapshot.state)
            assert coordinator.get("sales-0", first.run_id) is None
        async with asyncio.timeout(5):
            await host.receive_channel(CHANNEL, incoming("Run C", "c"))
            await third_started.wait()
            assert await workspace.sessions.wait_all_done(5)
        if first_outcome == "completed":
            texts = model_inputs[4]["texts"]
            assert texts.index("LATE_RESULT_FROM_A") < texts.index(
                "B finished",
            )
        else:
            assert "LATE_RESULT_FROM_A" not in str(model_inputs[4:6])
            listings = dict(model_inputs[5]["results"])
            assert first.run_id in listings["list-background"]
            assert "sales-0" in listings["list-background"]
            assert (
                "LATE_RESULT_FROM_A"
                in dict(model_inputs[6]["results"])["read-background"]
            )


async def test_private_reply_is_scoped_to_one_console_submission(
    tmp_path,
    monkeypatch,
    admissions,
):
    import re

    from fastapi import FastAPI
    from qwenpaw.app.channels.console.channel import ConsoleChannel
    from qwenpaw.app.chats import api as chats
    from qwenpaw.app.routers import console

    async def answer(call, index):
        return ContentBlock(text=f"reply {index}\n\n⟦ internal checkpoint ⟧")

    async with sdk_channel(tmp_path) as (host, plugin, workspace):
        plugin.choose_output = answer
        channel = ConsoleChannel(
            workspace.stream_query,
            True,
            "",
            workspace_dir=tmp_path,
        )
        channel.set_workspace(workspace)
        workspace.channel_manager.channels.append(channel)

        async def resolve(_):
            return workspace

        monkeypatch.setattr(console, "get_agent_for_request", resolve)
        app = FastAPI()
        app.include_router(console.router)
        app.include_router(chats.router)
        app.dependency_overrides[chats.get_workspace] = lambda: workspace
        async with asyncio.timeout(12), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://localhost",
        ) as client:
            source = incoming("hi", "first", scope="sender")
            await host.receive_channel(CHANNEL, source)
            first = await admissions.get()
            assert await workspace.sessions.wait_all_done(3)
            chat = await workspace.chat_manager.get_chat(first.session_id)
            status = await client.get(
                f"/chats/{chat.id}/status",
                params={"reply_channel": CHANNEL},
            )
            assert not status.json().get("private_reply_id")
            direct = replace(
                source,
                message_id="direct",
                metadata={"supports_private_reply": True},
            )
            await host.receive_channel(CHANNEL, direct)
            assert (await admissions.get()).session_id == chat.id
            assert await workspace.sessions.wait_all_done(3)
            status = await client.get(
                f"/chats/{chat.id}/status",
                params={"reply_channel": CHANNEL},
            )
            destination = status.json()["private_reply_id"]
            body = {
                "session_id": chat.session_id,
                "user_id": chat.user_id,
                "channel": CHANNEL,
                "expected_chat_id": chat.id,
                "input": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "web\nsecond line"},
                            {"type": "text", "text": "plugin context"},
                        ],
                    },
                ],
            }

            async def submit(route, question, outcome):
                payload = {**body, "private_reply_id": route}
                if question:
                    payload["private_reply_question"] = question
                response = await client.post("/console/chat", json=payload)
                response.raise_for_status()
                assert "internal checkpoint" not in response.text
                assert await workspace.sessions.wait_all_done(3)
                events = [
                    json.loads(line[6:])
                    for line in response.text.splitlines()
                    if line.startswith("data: {")
                ]
                assert [
                    item["status"]
                    for item in events
                    if item.get("type") == "private_reply"
                ] == ([outcome] if outcome else [])
                assert any(
                    item.get("object") == "response"
                    and item["status"] == "completed"
                    for item in events
                )

            for route, question, outcome in [
                (destination, "web\nsecond line", "sent"),
                (destination, None, "sent"),
                (destination, "removed by transform", "sent"),
                (None, "local", None),
                ("expired", "local", "failed"),
            ]:
                await submit(route, question, outcome)
            sent = [
                item["text"] for item in plugin.storage.read_json("sent.json")
            ]
            assert sent[:2] == ["reply 0", "reply 1"]
            assert re.fullmatch(
                r"\(你的消息 · \d{2}:\d{2}\)\n"
                "web\nsecond line\n\n================\n\nreply 2",
                sent[2],
            )
            assert sent[3:] == ["reply 3", "reply 4"]
            calls = plugin.storage.read_json("requests.json")
            assert len(calls) == 7
            assert "你的消息" not in str(calls)

            # New evidence of an unknown actor invalidates even a cached ID.
            await host.receive_channel(
                CHANNEL,
                replace(direct, message_id="unknown", actor_unknown=True),
            )
            assert (await admissions.get()).session_id == chat.id
            assert await workspace.sessions.wait_all_done(3)
            status = await client.get(
                f"/chats/{chat.id}/status",
                params={"reply_channel": CHANNEL},
            )
            assert not status.json().get("private_reply_id")
            before = plugin.storage.read_json("sent.json")
            await submit(destination, "web", "failed")
            assert plugin.storage.read_json("sent.json") == before

            # The manager closes ingress before waiting for this driver to stop.
            await host.receive_channel(
                CHANNEL,
                replace(direct, message_id="fresh"),
            )
            await admissions.get()
            assert await workspace.sessions.wait_all_done(3)
            status = await client.get(
                f"/chats/{chat.id}/status",
                params={"reply_channel": CHANNEL},
            )
            fresh = status.json()["private_reply_id"]
            assert fresh != destination
            adapter = await workspace.channel_manager.get_channel(CHANNEL)

            async def close_during_reply(call, index):
                adapter.set_enqueue(None)
                return await answer(call, index)

            plugin.choose_output = close_during_reply
            before = plugin.storage.read_json("sent.json")
            await submit(fresh, "web", "failed")
            assert plugin.storage.read_json("sent.json") == before


@pytest.mark.parametrize("action", ["apply", "stop_all", "interrupt"])
async def test_second_promotion_during_handoff(
    tmp_path,
    admissions,
    monkeypatch,
    action,
):
    """Both selections reach the host during A. The second is processed during B."""
    stock, dinner, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
    travel = asyncio.Event()

    async def generate(call, index):
        if index < 2:
            (stock if not index else dinner).set()
            await finish.wait()
        elif index == 2 and action == "interrupt":
            travel.set()
            await finish.wait()
        return ContentBlock(text="Answer " + call["texts"][-1])

    async with sdk_channel(tmp_path) as (host, plugin, workspace):
        plugin.choose_output = generate
        channel = await workspace.channel_manager.get_channel(CHANNEL)
        control = workspace.sessions.control_numbered_inputs

        async def wait_for_successor(caller, action, number, authorize):
            result = await control(caller, action, number, authorize)
            if action == "promote":
                await dinner.wait()
            return result

        monkeypatch.setattr(
            workspace.sessions,
            "control_numbered_inputs",
            wait_for_successor,
        )

        async def submit(text, key):
            await host.receive_channel(CHANNEL, incoming(text, key))
            return await admissions.get()

        async with asyncio.timeout(10):
            try:
                await submit("stocks", "a")
                await stock.wait()
                b = await submit("dinner", "b")
                c = await submit("vegetarian", "c")
                number = c.queue_number
                before = plugin.storage.read_json("sent.json")
                for item in (b, c):
                    channel._sdk_context.receive(
                        incoming(
                            f"/sendnow #{item.queue_number}",
                            item.input_id,
                        ),
                    )
                await admissions.get()
                promotion = await admissions.get()
                assert promotion.status == "completed"
                assert b.run_id and b.run_id == c.run_id
                assert c.disposition == "steer_accepted"
                assert plugin.storage.read_json("sent.json") == before
                if action == "stop_all":
                    await submit("/stop all", "stop")
                elif action == "interrupt":
                    # B never read C. While the next request runs, the user
                    # must be able to find and cancel C under its old number.
                    trip = await submit("/sendnow travel", "d")
                    await travel.wait()
                    assert plugin.storage.read_json("sent.json") == before
                    await submit("/queue", "list")
                    listing = plugin.storage.read_json("sent.json")[-1]["text"]
                    assert f"#{number}" in listing
                    await submit("/cancel all", "cancel")
            finally:
                finish.set()
            assert await workspace.sessions.wait_all_done(3)
            calls = plugin.storage.read_json("requests.json")
            if action == "stop_all":
                assert b.status == c.status == "cancelled"
                assert len(calls) == 2
            elif action == "interrupt":
                assert b.status == c.status == "cancelled"
                assert trip.status == "completed"
                assert [call["texts"][-1] for call in calls] == [
                    "stocks",
                    "dinner",
                    "travel",
                ]
            else:
                assert b.status == "completed" and c.status == "applied"
                assert calls[-1]["corrections"][0][1] == c.input_id
                assert calls[-1]["texts"][-1] == "vegetarian"
