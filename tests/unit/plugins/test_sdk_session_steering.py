# -*- coding: utf-8 -*-
"""A queued channel correction reaches a blocked run, its model and history."""

import asyncio
import base64
from dataclasses import replace

import httpx
from fastapi import BackgroundTasks
from PIL import Image

from qwenpaw.app.chats.api import get_chat
from qwenpaw.plugins.messages import Attachment, ContentBlock
from qwenpaw.plugins.testing import PluginTestHost
from qwenpaw.plugins.tools import ToolResult
from qwenpaw.tool_calls import ToolCallStatus

from .sdk_author_fixture import make_plugin
from .test_sdk_channel_routing_contract import incoming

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
                "texts": [block.text for block in blocks if block.type == "text"],
                "results": [(b.id, str(b.output)) for b in blocks if b.type == "tool_result"],
                "hints": [str(b.output) for b in blocks if b.type == "hint"],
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


async def test_blocked_tool_accepts_channel_inputs_before_release(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.app.channels import manager
    from qwenpaw.app.channels.base import BaseChannel

    monkeypatch.setattr(manager, "_CHANNEL_QUEUE_MAXSIZE", 3)

    tool_entered, release = asyncio.Event(), asyncio.Event()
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
        if receipt.disposition == "followup_queued":
            await finish_handoff.wait()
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
            tool_entered.set()
            await release.wait()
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
                await tool_entered.wait()
                subscription = await workspace.sessions.attach(
                    first.session_id,
                )
                corrections = []
                for message in (
                    in_thread("east-only", "b", "sales", image),
                    in_thread("sort-by-total", "c", "sales"),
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
                waiting = asyncio.create_task(queues.admit(*lane, last))
                await asyncio.sleep(0)
                assert not waiting.done()
            finally:
                finish_handoff.set()
                release.set()
            assert (await waiting).accepted
            last_receipt = await handoffs.get()
            stream = [
                event
                async for event in workspace.sessions.stream_from_queue(
                    subscription,
                    first.session_id,
                )
            ]
            assert len(stream) > 2
            assert await workspace.sessions.wait_all_done(5)
            assert all(receipt.status == "applied" for receipt in corrections)
            assert all(
                receipt.run_id == first.run_id for receipt in corrections
            )
            assert followup.status == "completed"
            assert followup.run_id is None
            assert last_receipt.status == "completed"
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
            assert [
                reply["target"]
                for reply in ctx.storage.read_json("sent.json", [])
                if reply["text"] == "sorted"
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
            assert [m.content[0].text for m in authored] == [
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
            assert stored[0]["content"][1]["image_url"] == image_path.as_uri()
            assert authored[1].content[1].image_url == image_url
            assert [m.metadata["sender_id"] for m in authored[1:3]] == [
                "allowed-name",
            ] * 2
            assert all(
                m.metadata["run_id"] == first.run_id for m in authored[1:3]
            )


async def test_late_tool_result_keeps_original_run_ownership(
    tmp_path,
    monkeypatch,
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
            await asyncio.Event().wait()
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
                assert await workspace.sessions.request_stop(chat_id)
                assert first.outcome == "cancelled"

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
                assert (
                    coordinator.get("sales-0", first.run_id).status
                    == ToolCallStatus.COMPLETED
                )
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
            "LATE_RESULT_FROM_A" not in str(call) for call in model_inputs
        )
        chat = await workspace.chat_manager.get_chat(chat_id)
        identity = dict(
            session_id=chat.session_id,
            user_id=chat.user_id,
            channel=CHANNEL,
        )
        history = workspace.transcript_store.get_page(**identity)
        snapshot = workspace.transcript_store.read_runtime_state(**identity)
        assert "LATE_RESULT_FROM_A" not in str(history.messages)
        assert "LATE_RESULT_FROM_A" not in str(snapshot.state)
        assert second.outcome == "completed"
