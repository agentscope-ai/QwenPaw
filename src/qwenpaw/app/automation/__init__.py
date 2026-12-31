# -*- coding: utf-8 -*-
"""Trusted automation providers installed at host composition time.

The host owns sessions and event admission. Providers own their event
contracts, existing workspace services and process workers.
"""

import asyncio
import logging
from types import ModuleType
from uuid import uuid4

from . import heartbeat, jobs, schedule


class Automation:
    """Compose trusted providers without exposing process hooks to plugins."""

    def __init__(self, *modules: ModuleType):
        for module in modules:
            for required in getattr(module, "requires", ()):
                if required not in modules:
                    raise ValueError(
                        f"{module.__name__} requires {required.__name__}",
                    )
        self._modules = modules
        self.heartbeat = next(self._hooks("on_heartbeat"), None)

    def _hooks(self, name):
        for module in self._modules:
            hook = getattr(module, name, None)
            if hook is not None:
                yield hook

    def install(self, events):
        for module in self._modules:
            module.install(events)

    async def start(self, manager, events):
        workers = []
        try:
            for start in self._hooks("start"):
                workers.extend(await start(manager, events))
        except BaseException:
            await self.stop_workers(workers)
            raise
        return tuple(workers)

    @staticmethod
    async def stop_workers(workers):
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)

    def configure(self, services):
        for configure in self._hooks("configure"):
            configure(services)

    def handoff(self, old, new):
        for handoff in self._hooks("handoff"):
            handoff(old, new)

    def ready(self, workspace):
        for ready in self._hooks("ready"):
            ready(workspace)
        events = _events(workspace)
        if events is not None:
            events.workspace_ready()

    async def release(self, workspace):
        events = _events(workspace)
        if events is not None:
            await events.release_workspace(workspace)


DEFAULT = Automation(schedule, heartbeat, jobs)


def providers(workspace):
    configured = getattr(workspace, "automation", None)
    return configured if isinstance(configured, Automation) else DEFAULT


def _events(workspace):
    return getattr(getattr(workspace, "app_services", None), "events", None)


async def signal(workspace, source, topic):
    """A missing subscription or failed signal cannot suppress legacy work."""
    events = _events(workspace)
    if events is not None and events.current(workspace):
        try:
            await events.publish_system(
                workspace.agent_id,
                source,
                topic,
                {},
                uuid4().hex,
            )
        except Exception:
            logging.getLogger(__name__).exception(
                "Could not publish %s",
                topic,
            )
