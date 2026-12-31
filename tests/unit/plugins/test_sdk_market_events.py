# -*- coding: utf-8 -*-
"""A plugin stream wakes the original conversation and can stop itself."""

import asyncio
import json
from collections import Counter, deque

import httpx
import pytest
from agentscope.formatter import OpenAIChatFormatter

from qwenpaw.agents.tools.subscriptions import manage_subscriptions
from qwenpaw.app import (
    console_push_store,
    inbox_store,
    notification_store,
)
from qwenpaw.app.channels.console.channel import ConsoleChannel
from qwenpaw.app.channels.manager import ChannelManager
from qwenpaw.app.routers import console
from qwenpaw.hooks.request_setup.contextvars_hook import ContextVarsSetupHook
from qwenpaw.plugins._messages import to_host
from qwenpaw.plugins.messages import ContentBlock
from qwenpaw.plugins.testing import PluginTestHost

from .sdk_author_fixture import make_plugin

pytestmark = pytest.mark.usefixtures("bounded_dependency_environment")

FEED = """
import asyncio

from qwenpaw.plugins.events import EventSpec
from qwenpaw.plugins.providers import ModelChunk, ModelInfo, ProviderSpec


class Plugin:
    def register(self, plugin):
        async def generate(ctx, request):
            yield ModelChunk((plugin.answer(ctx, request),), is_last=True)

        plugin.watches = []
        plugin.quotes = asyncio.Queue()
        plugin.receipts = asyncio.Queue()
        plugin.cancelled = asyncio.Event()

        async def watch(workspace_id, parameters):
            plugin.watches.append((workspace_id, parameters))
            try:
                while True:
                    data, key = await plugin.quotes.get()
                    receipt = await plugin.publish(
                        "market.price", data, key, workspace_id,
                    )
                    await plugin.receipts.put(receipt)
            except asyncio.CancelledError:
                plugin.cancelled.set()
                raise

        plugin.register_provider(ProviderSpec(
            "market", "Market", generate,
            models=(ModelInfo("large", "Main"),),
            require_api_key=False,
        ))
        plugin.register_event(EventSpec("market.price", {
            "type": "object",
            "required": ["symbol", "price"],
            "properties": {
                "symbol": {"type": "string"},
                "price": {"type": "number"},
                "text": {"type": "string"},
            },
        }, mode="follow_up", watch=watch, parameters_schema={
            "type": "object",
            "required": ["symbol"],
            "properties": {"symbol": {"type": "string"}},
            "additionalProperties": False,
        }))


plugin = Plugin()
"""

WATCH = "帮我盯着 BABA，第一次重要变化提醒我后就停止盯盘"
ROUTINE = "重发上月公告，经营信息没有变化"
UPDATE = "公司披露新签长期订单，更新了经营预期"
FOLLOW_UP = "刚才发生了什么？"
ROUTINE_REPLY = "BABA 重发了旧公告，经营信息没有变化。"
ALERT = "BABA made a significant move."


async def workspace_for(host, name, model, *tools):
    await host.configure_chat_model("market", model, workspace_id=name)
    workspace = await host._workspace(name)
    workspace.bootstrap_plugins(
        builtin_tool_funcs=tools,
        builtin_hook_clses=[ContextVarsSetupHook],
    )
    channel = ConsoleChannel(
        workspace.stream_query,
        True,
        "",
        workspace_dir=workspace.workspace_dir,
    )
    manager = ChannelManager([channel])
    manager.set_workspace(workspace)
    workspace._service_manager.services["channel_manager"] = manager
    await manager.start_all()
    return workspace


def tool(name, call_id, **arguments):
    return ContentBlock(
        "tool_call",
        id=call_id,
        name=name,
        arguments=json.dumps(arguments),
    )


class MarketTurns:
    """Script turns at the provider boundary."""

    def __init__(self):
        self.calls = Counter()
        self.rule = None

    def __call__(self, ctx, request):
        self.calls[ctx.workspace_id] += 1
        visible = {tool["function"]["name"] for tool in request.tools}
        assert "manage_subscriptions" in visible
        assert "GenerateStructuredOutput" not in visible
        blocks = [b for msg in request.messages for b in msg.content]
        last = blocks[-1]
        if last.type == "tool_result":
            result = last.output[0].text
            if last.id == "sources":
                assert "system:" not in result and "schema" not in result
                assert "parameters symbol:string" in result
                source, topic, mode = result.split(" | ")[0].split()
                assert mode == "follow_up"
                return tool(
                    "manage_subscriptions",
                    "prices",
                    action="subscribe",
                    source=source,
                    topic=topic,
                    parameters={"symbol": "BABA"},
                    match={"symbol": "BABA"},
                )
            if last.id == "prices":
                self.rule = result
                return ContentBlock(text="Watching BABA")
            assert last.id == "stop"
            return ContentBlock(text=ALERT)
        if last.type == "hint":
            assert WATCH in str(request.messages)
            assert request.messages[-1].role == "assistant"
            header, body = last.text.split("\n", 1)
            origin = "market.price from plugin:quotes"
            assert header == f"[{origin} · subscription {self.rule}]"
            assert body in (ROUTINE, UPDATE)
            if ROUTINE in last.text:
                return ContentBlock(text=ROUTINE_REPLY)
            assert UPDATE in last.text
            return tool(
                "manage_subscriptions",
                "stop",
                action="unsubscribe",
                subscription_id=self.rule,
            )
        if last.text == FOLLOW_UP:
            self.recap = request.messages
            return ContentBlock(text=ALERT)
        assert last.text == WATCH
        return tool(
            "manage_subscriptions",
            "sources",
            action="sources",
            topic="market",
        )


async def test_subscription_uses_normal_history_and_can_stop_before_reply(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(inbox_store, "_INBOX_PATH", tmp_path / "inbox.json")
    monkeypatch.setattr(console_push_store, "_list", [])
    monkeypatch.setattr(notification_store, "_EVENTS", deque())
    turns = MarketTurns()
    async with asyncio.timeout(20), PluginTestHost(tmp_path / "host") as host:
        feed = await host.load(
            make_plugin(
                tmp_path,
                FEED,
                ["events", "providers"],
                plugin_id="quotes",
                sdk_version="1.4",
            ),
        )
        feed.answer = turns
        main = await workspace_for(host, "main", "large", manage_subscriptions)
        host._http_app.include_router(console.router, prefix="/api")
        async with httpx.AsyncClient(
            base_url="http://localhost/api/",
            transport=httpx.ASGITransport(app=host._http_app),
        ) as client:
            events = main.app_services.events

            async def ask(text):
                response = await client.post(
                    "/console/chat",
                    headers={"X-Agent-Id": "main"},
                    json={
                        "session_id": "watch",
                        "request_context": {"approval_level": "STRICT"},
                        "user_id": "alice",
                        "input": [
                            {
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": text},
                                ],
                            },
                        ],
                    },
                )
                response.raise_for_status()
                assert await main.sessions.wait_all_done(5)

            async def publish(symbol, price, event_id, news=UPDATE):
                data = {"symbol": symbol, "price": price, "text": news}
                await feed.quotes.put((data, event_id))
                receipt = await asyncio.wait_for(feed.receipts.get(), 3)
                await asyncio.wait_for(events.flush(), 3)
                assert await main.sessions.wait_all_done(5)
                await events.flush()
                return receipt

            await ask(WATCH)
            assert not await host.approval_requests("watch")
            chat = await main.chat_manager.get_chat_by_identity(
                "watch",
                "alice",
                "console",
            )
            [rule] = await events.list_subscriptions(main, chat)
            assert rule["id"] == turns.rule
            assert rule["mode"] == "follow_up"

            store = main.transcript_store
            identity = dict(
                session_id=chat.session_id,
                user_id=chat.user_id,
                channel=chat.channel,
            )

            def history():
                return store.get_page(**identity).messages

            turns.calls.clear()
            assert (await publish("OTHER", 150, "ignored"))["matched"] == 0
            assert not turns.calls
            assert (await publish("BABA", 136, "old", ROUTINE))["matched"] == 1
            assert history()[-1].content[0].text == ROUTINE_REPLY
            assert (await publish("BABA", 143, "new"))["matched"] == 1
            assert turns.calls == {"main": 3}
            assert history()[-1].content[0].text == ALERT
            assert not await events.list_subscriptions(main, chat)
            await asyncio.wait_for(feed.cancelled.wait(), 3)
            assert feed.watches == [("main", {"symbol": "BABA"})]
            late = await feed.publish(
                "market.price",
                {"symbol": "BABA", "price": 148},
                "late",
                "main",
            )
            assert late["matched"] == 0
            alerts = await inbox_store.list_events(agent_id="main")
            assert {a["body"] for a in alerts} == {ROUTINE_REPLY, ALERT}
            await ask(FOLLOW_UP)
            assert history()[-1].content[0].text == ALERT

            # The formatter's user role must not create authored chat turns.
            transcript = history()
            state = store.read_runtime_state(**identity).state
            assert [
                m.content[0].text for m in transcript if m.role == "user"
            ] == [WATCH, FOLLOW_UP]
            hints = [
                b.text
                for m in turns.recap
                if m.role == "assistant"
                for b in m.content
                if b.type == "hint"
            ]
            wire = await OpenAIChatFormatter().format(
                [to_host(m) for m in turns.recap],
            )
            inputs = [m["content"] for m in wire if m["role"] == "user"]
            for notice in (ROUTINE, UPDATE):
                assert notice not in str(transcript)
                assert notice in str(state)
                [hint] = [h for h in hints if notice in h]
                assert inputs.count([{"type": "text", "text": hint}]) == 1
            assert ALERT in str(wire) and ROUTINE_REPLY in str(wire)
