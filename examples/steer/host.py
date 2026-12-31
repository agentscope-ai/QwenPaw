# -*- coding: utf-8 -*-
"""Local Console and task workers for a single isolated demo process."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import httpx

from qwenpaw.agents.tools import agent_management
from qwenpaw.app import task_notification_delivery
from qwenpaw.app.channels.console.channel import ConsoleChannel
from qwenpaw.app.channels.manager import ChannelManager
from qwenpaw.app.routers import agents, console
from qwenpaw.hooks.request_setup.contextvars_hook import ContextVarsSetupHook
from qwenpaw.plugins.sdk import PluginContext
from qwenpaw.plugins.sdk_version import SDK_VERSION
from qwenpaw.plugins.testing import PluginTestHost

HERE = Path(__file__).resolve().parent
V3 = hasattr(PluginContext, "register_event")


async def workspace(host, name, ppt=False):
    tools = [agent_management.submit_to_agent]
    if V3:
        from qwenpaw.agents.tools.subscriptions import manage_subscriptions

        tools = (
            [
                *tools,
                manage_subscriptions,
                agent_management.wait_agent,
                agent_management.get_agent_tasks,
                agent_management.send_message,
            ]
            if name == "main"
            else [agent_management.send_message]
        )
    elif ppt:
        tools.extend(
            [
                agent_management.wait_agent_tasks,
                agent_management.cancel_agent_task,
            ],
        )
    await host.configure_chat_model(
        "demo",
        "large" if name == "main" else "small",
        workspace_id=name,
    )
    ws = await host._workspace(name)
    ws.bootstrap_plugins(
        builtin_tool_funcs=tools,
        builtin_hook_clses=[ContextVarsSetupHook],
    )
    channel = ConsoleChannel(
        ws.stream_query,
        True,
        "",
        workspace_dir=ws.workspace_dir,
    )
    manager = ChannelManager([channel])
    manager.set_workspace(ws)
    ws._service_manager.services["channel_manager"] = manager
    await manager.start_all()
    return ws


@asynccontextmanager
async def local_api(app):
    """Run the Console and tool transports in process, without a server."""
    app.include_router(console.router, prefix="/api")

    @app.get("/api/agents")
    async def list_agents():
        return await agents.list_agents()

    loop = asyncio.get_running_loop()
    async with httpx.AsyncClient(
        base_url="http://demo/api/",
        transport=httpx.ASGITransport(app=app),
    ) as client:

        def send(request):
            pending = asyncio.run_coroutine_threadsafe(
                client.send(request),
                loop,
            )
            try:
                response = pending.result(timeout=10)
            except TimeoutError:
                pending.cancel()
                raise
            return httpx.Response(
                response.status_code,
                content=response.content,
            )

        def transport(*args, **kwargs):
            return httpx.Client(
                base_url=client.base_url,
                transport=httpx.MockTransport(send),
            )

        with patch.object(
            agent_management,
            "create_agent_api_client",
            transport,
        ):
            yield client


@asynccontextmanager
async def demo_host(roles, members):
    async with PluginTestHost(Path.cwd() / "host") as host:
        provider = await host.load(HERE / "demo-model")
        roles.reports = V3
        provider.answer = roles.answer
        feed = await host.load(HERE / "demo-feed") if V3 else None
        if "qa" in members:
            await host.load(HERE / "demo-release")
        if "slides" in members:
            await host.load(HERE / "demo-office")
        main = await workspace(host, "main", "slides" in members)
        for member in members:
            await workspace(host, member)
        manager = host._workspace_manager
        if V3:
            await host._app_services.start(manager)
        else:
            sweep = asyncio.create_task(
                task_notification_delivery.run_sweep(manager),
            )
        try:
            async with local_api(host._http_app) as api:
                yield host, main, feed, api
        finally:
            roles.read_logs.set()
            roles.finish.set()
            if V3:
                await host._app_services.stop_workers()
            else:
                sweep.cancel()
                await asyncio.gather(sweep, return_exceptions=True)
