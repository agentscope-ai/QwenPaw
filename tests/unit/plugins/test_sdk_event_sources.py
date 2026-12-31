# -*- coding: utf-8 -*-
"""Custom event sources are owned by the declaring plugin generation."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.subscription_store import SubscriptionSpec

from qwenpaw.plugins import SDKAccessError, SDKError, StaleContextError
from qwenpaw.plugins.events import EventSpec
from qwenpaw.plugins.testing import PluginTestHost

from .sdk_author_fixture import make_plugin

SOURCE = """
from qwenpaw.plugins.events import EventSpec

class Plugin:
    def register(self, ctx):
        ctx.register_event(EventSpec("build", {"type": "object"}, "CI"))

plugin = Plugin()
"""


@pytest.mark.usefixtures("bounded_dependency_environment")
async def test_source_replaced_and_revoked_on_unload(tmp_path):
    path = make_plugin(
        tmp_path,
        SOURCE,
        ["events"],
        plugin_id="ci",
        sdk_version="1.4",
    )
    async with PluginTestHost(tmp_path / "host") as host:
        events = host._app_services.events
        await host._workspace("dev")
        original = events.sources()
        first = await host.load(path)
        assert events.sources() == original + [
            {
                "source": "plugin:ci",
                "topic": "build",
                "schema": {"type": "object"},
                "description": "CI",
                "mode": "inject",
            },
        ]
        receipt = await first.publish("build", {}, "42", "dev")
        assert not receipt["duplicate"]
        assert (await host.reload("ci")).ok
        current = host.context("ci")
        with pytest.raises(StaleContextError):
            await first.publish("build", {}, "43", "dev")
        retry = await current.publish("build", {}, "42", "dev")
        assert retry["duplicate"]
        with pytest.raises(SDKError, match="different data"):
            await current.publish("build", {"ok": True}, "42", "dev")
        assert (await host.unload("ci")).clean
        assert events.sources() == original
        with pytest.raises(StaleContextError):
            await current.publish("build", {}, "43", "dev")


async def test_event_source_scope_and_release(sdk_component):
    async with sdk_component(capabilities=("events",)) as (host, ctx):
        await host._workspace("dev")
        await host._workspace("prod")
        spec = EventSpec("build", {"type": "object", "required": ["ok"]})
        async with ctx.register_event(spec):
            with pytest.raises(SDKError, match="Duplicate"):
                ctx.register_event(spec)
            async with ctx._invocation(workspace_id="dev", session_id="s"):
                with pytest.raises(SDKAccessError):
                    await ctx.publish("build", {"ok": True}, "42", "prod")
                with pytest.raises(SDKError, match="not registered"):
                    await ctx.publish("other", {}, "42", "dev")
                with pytest.raises(SDKError, match="schema"):
                    await ctx.publish("build", {}, "42", "dev")
                await ctx.publish("build", {"ok": True}, "42", "dev")
            with pytest.raises(SDKError, match="workspace"):
                await ctx.publish("build", {"ok": True}, "42", "missing")
        with pytest.raises(SDKError, match="not registered"):
            await ctx.publish("build", {}, "43", "dev")
        async with ctx.register_event(spec):
            receipt = await ctx.publish("build", {"ok": True}, "42", "prod")
            assert not receipt["duplicate"]
        with pytest.raises(SDKError, match="schema"):
            ctx.register_event(EventSpec("build", {"type": "invalid"}))
        with pytest.raises(SDKError, match="self-contained"):
            ctx.register_event(
                EventSpec("build", {"$ref": "https://example.org/schema"}),
            )
        async with ctx.register_event(
            EventSpec("build", {"$ref": "#/$defs/missing"}),
        ):
            with pytest.raises(SDKError, match="schema reference"):
                await ctx.publish("build", {}, "bad", "dev")


async def test_retrying_cancelled_release_preserves_replacement(
    sdk_component,
    monkeypatch,
):
    transitions = asyncio.Queue()

    async def watch(workspace_id, parameters):
        transitions.put_nowait("start")
        try:
            await asyncio.Future()
        finally:
            transitions.put_nowait("stop")

    async with sdk_component(capabilities=("events",), plugin_id="ci") as (
        host,
        ctx,
    ):
        owner = await host._workspace("dev")
        chat = await owner.chat_manager.create_chat(
            ChatSpec(session_id="a", user_id="alice", channel="console"),
        )
        events = host._app_services.events
        spec = EventSpec("build", {"type": "object"}, watch=watch)
        old = ctx.register_event(spec)
        await events.subscribe(
            owner,
            chat,
            SubscriptionSpec(source="plugin:ci", topic="build"),
        )
        assert await asyncio.wait_for(transitions.get(), 2) == "start"
        with monkeypatch.context() as patch:
            patch.setattr(
                events,
                "release_source",
                AsyncMock(side_effect=asyncio.CancelledError),
            )
            with pytest.raises(asyncio.CancelledError):
                await old.close()
        async with ctx.register_event(spec):
            await events.flush()
            assert await asyncio.wait_for(transitions.get(), 2) == "stop"
            assert await asyncio.wait_for(transitions.get(), 2) == "start"
            await old.close()
            await ctx.publish("build", {}, "42", "dev")


async def test_once_releases_watch_after_publish_before_consumption(
    sdk_component,
    monkeypatch,
):
    ready, stopped = asyncio.Event(), asyncio.Event()
    receipts = []

    async def watch(workspace_id, parameters):
        try:
            await ready.wait()
            receipts.append(await ctx.publish("build", {}, "42", workspace_id))
            await asyncio.Future()
        finally:
            stopped.set()

    async with sdk_component(capabilities=("events",), plugin_id="ci") as (
        host,
        ctx,
    ):
        events = host._app_services.events
        owner = await host._workspace("dev")
        chat = await owner.chat_manager.create_chat(
            ChatSpec(session_id="a", user_id="alice", channel="console"),
        )
        publish = events.publish_from_watch

        async def publish_during_recovery(*args):
            result = await publish(*args)
            await events.flush()
            return result

        monkeypatch.setattr(
            events,
            "publish_from_watch",
            publish_during_recovery,
        )
        source = EventSpec("build", {"type": "object"}, watch=watch)
        rule = SubscriptionSpec(source="plugin:ci", topic="build", once=True)
        async with asyncio.timeout(5), ctx.register_event(source):
            await events.subscribe(owner, chat, rule)
            ready.set()
            await stopped.wait()
            assert receipts[0]["matched"] == 1
            [pending] = await events.list_subscriptions(owner, chat)
            assert pending["status"] == "pending"


async def test_shared_watch_tracks_chat_and_source_lifetimes(sdk_component):
    transitions = asyncio.Queue()

    async def watch(workspace_id, parameters):
        await transitions.put(("start", workspace_id, parameters["repo"]))
        try:
            await asyncio.Future()
        finally:
            await transitions.put(("stop", workspace_id, parameters["repo"]))

    source = EventSpec(
        "build",
        {"type": "object"},
        watch=watch,
        parameters_schema={"type": "object", "required": ["repo"]},
    )
    async with sdk_component(capabilities=("events",), plugin_id="ci") as (
        host,
        ctx,
    ):
        events = host._app_services.events
        owner = await host._workspace("dev")
        chats = owner.chat_manager
        first, second = [
            await chats.create_chat(
                ChatSpec(session_id=name, user_id="alice", channel="console"),
            )
            for name in ("a", "b")
        ]
        rule = SubscriptionSpec(
            source="plugin:ci",
            topic="build",
            parameters={"repo": "lib"},
        )
        async with asyncio.timeout(5):
            async with ctx.register_event(source):
                with pytest.raises(ValueError, match="schema"):
                    await events.subscribe(
                        owner,
                        first,
                        SubscriptionSpec(source="plugin:ci", topic="build"),
                    )
                one = await events.subscribe(owner, first, rule)
                await events.subscribe(owner, second, rule)
                assert await transitions.get() == ("start", "dev", "lib")
                await events.unsubscribe(owner, first, one["id"])
                assert transitions.empty()
                await chats.archive_chat(second.id)
                assert await transitions.get() == ("stop", "dev", "lib")
                await chats.unarchive_chat(second.id)
                assert await transitions.get() == ("start", "dev", "lib")
            assert await transitions.get() == ("stop", "dev", "lib")
            async with ctx.register_event(source):
                assert await transitions.get() == ("start", "dev", "lib")
                await chats.delete_chats([second.id])
                assert not await events.list_subscriptions(owner, second)
                assert await transitions.get() == ("stop", "dev", "lib")
            assert transitions.empty()
