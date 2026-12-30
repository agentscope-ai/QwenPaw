# -*- coding: utf-8 -*-
"""Register the standalone PawLive tool and its request cleanup."""

import sys
from pathlib import Path

from qwenpaw.app.desktop_media import get_turn_id
from qwenpaw.hooks.base import LifecycleHook
from qwenpaw.pawapp import PawApp
from qwenpaw.plugins.api import PluginApi
from qwenpaw.runtime.hooks import HookContext, HookResult
from qwenpaw.runtime.phases import Phase


class PawLivePlugin:
    def register(self, api: PluginApi) -> None:
        if sys.platform != "darwin":
            return
        plugin_dir = str(Path(__file__).resolve().parent)
        if plugin_dir not in sys.path:
            sys.path.insert(0, plugin_dir)

        from pawlive import close_all, close_turn, enable, pawlive
        from pawlive.live import LiveApp

        live = LiveApp()
        app = PawApp(name="PawLive", app_id="pawlive")
        app.include_router(live.router())
        app.register(api)
        api.register_http_router(live.media_router(), prefix="/pawlive-media")
        api.effect("pawlive input session", None, live.close)

        class EndHook(LifecycleHook):
            name = "pawlive_turn_end"
            phase = Phase.FINALLY
            priority = 50

            async def run(self, ctx: HookContext) -> HookResult:
                await close_turn(get_turn_id())
                return HookResult()

        api.register_tool(
            tool_name="pawlive",
            tool_func=pawlive,
            description="在授权的 macOS 后台窗口中操作并自动返回视频",
            icon="screen",
            enabled=True,
            tool_type="internal",
            target_param="action",
        )
        api.register_runtime_hook(EndHook())
        api.effect("pawlive runtime", enable, close_all)


plugin = PawLivePlugin()
