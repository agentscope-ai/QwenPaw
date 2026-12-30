"""Record & Replay declarations and resources owned by one SDK activation."""

from __future__ import annotations

import asyncio
import platform
import sys
from contextlib import asynccontextmanager

from qwenpaw.plugins import PluginContext
from .record_replay.event_stream import EventStreamClient

from .record_replay import (
    DesktopLearningService,
    DesktopRecordingService,
    EventStreamDesktopRecorder,
)
from .record_replay.api import RequestError, build_app


def supported_platform():
    major = platform.mac_ver()[0].partition(".")[0]
    return sys.platform == "darwin" and major.isdigit() and int(major) >= 14


class RecordingRuntime:
    def __init__(self, context: PluginContext):
        self.context = context
        self._client = None
        self.recording = None
        self.learning = None
        self._lock = asyncio.Lock()
        self._requests = set()
        self._recovered = set()
        self._closed = False
        self._enabled = False

    def _enable(self):
        self.recording = DesktopRecordingService(
            event_stream_recorder=EventStreamDesktopRecorder(
                self._client,
            ),
        )
        self.learning = DesktopLearningService()
        self._enabled = True

    async def activate(self, context: PluginContext):
        self._client = EventStreamClient(context)
        # Native cancellation can take a full EventStream request timeout.
        context.resources.connection(self, "desktop recording", timeout=30)
        try:
            pref = await context.storage.aread_json(
                "feature.json",
                default={"enabled": True},
            )
        except (ValueError, OSError):
            return
        if isinstance(pref, dict) and pref.get("enabled") is True:
            self._enable()

    def feature_status(self):
        return {
            "enabled": self._enabled,
            "supported_platform": supported_platform(),
            "capture_mode": "events-only",
        }

    @asynccontextmanager
    async def request(self, ctx):
        task = asyncio.current_task()
        async with self._lock:
            if not self._enabled:
                raise RequestError(403, "recording_plugin_disabled")
            if not supported_platform():
                raise RequestError(503, "recording_platform_unsupported")
            self._requests.add(task)
        try:
            root = await ctx.resources.run_sync(
                lambda: ctx.workspace_ops.directory
            )
            # Repair crash-left sessions once, before starting any new capture.
            async with self._lock:
                if root not in self._recovered:
                    await self.recording.recover_workspaces([root])
                    self._recovered.add(root)
            yield root
        finally:
            self._requests.discard(task)

    async def _disable(self):
        self._enabled = False
        pending = tuple(self._requests)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if self.recording is not None:
            await self.recording.close()
        self.recording = self.learning = None

    async def set_enabled(self, enabled):
        async with self._lock:
            if self._closed:
                raise RequestError(403, "recording_plugin_disabled")
            if not enabled or (
                not self._enabled and self.recording is not None
            ):
                await self._disable()
            try:
                await self.context.storage.awrite_json(
                    "feature.json",
                    {"enabled": enabled},
                )
            except OSError as exc:
                raise RequestError(
                    503, "recording_preference_save_failed"
                ) from exc
            if enabled and not self._enabled:
                self._enable()
            return self.feature_status()

    async def close(self):
        async with self._lock:
            self._closed = True
            await self._disable()


class RecordAndReplayPlugin:
    def register(self, context: PluginContext):
        runtime = RecordingRuntime(context)
        context.register_app(build_app(runtime))
        context.on_activate(runtime.activate)


plugin = RecordAndReplayPlugin()
