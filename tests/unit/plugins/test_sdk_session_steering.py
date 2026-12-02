# -*- coding: utf-8 -*-
"""A queued channel correction reaches a blocked run, its model and history."""

import asyncio
import base64
from dataclasses import replace

from fastapi import BackgroundTasks
from PIL import Image

from qwenpaw.app.chats.api import get_chat
from qwenpaw.plugins.messages import Attachment, ContentBlock
from qwenpaw.plugins.testing import PluginTestHost
from qwenpaw.plugins.tools import ToolResult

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
            return await plugin.read_sales()

        async def generate(ctx, request):
            blocks = [
                block for message in request.messages for block in message.content
            ]
            call = {
                "texts": [block.text for block in blocks if block.type == "text"],
                "images": [
                    block.attachment.url for block in blocks if block.type == "image"
                ],
            }
            requests = plugin.storage.read_json("requests.json", [])
            plugin.storage.write_json("requests.json", [*requests, call])
            if not requests:
                block = ContentBlock(
                    "tool_call", id="sales-1", name="read_sales", arguments="{}"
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

        async def read_sales():
            tool_calls.append(1)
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
            before, after, successor, last_call = ctx.storage.read_json(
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
            assert tool_calls == [1]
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
