# -*- coding: utf-8 -*-
"""Local inference endpoint and management operations owned by one plugin."""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from qwenpaw.plugins import PluginBusyError, SDKError
from qwenpaw.plugins.providers import ModelInfo
from .io_helpers import PROVIDER_CLOSE_SECONDS, finish, run_io

logger = logging.getLogger(__name__)


class LocalProvider:
    def __init__(self, context):
        self.context = context
        self.handle = None
        self._manager = None
        self._lock = asyncio.Lock()
        self._users = {}
        self._server_info = None
        self._failed = False
        self._started = False
        self._manually_stopped = False
        self._auto_update_task: asyncio.Task[None] | None = None
        self._auto_update_requested = False
        self._closing = False
        self.closed = False

    def activate(self, context):
        # The manager stops independent children concurrently. Its enclosing
        # deadline follows their shared stop policy, not the SDK client default.
        context.resources.connection(
            self,
            "local-model-provider",
            PROVIDER_CLOSE_SECONDS,
        )

    def after_restore(self):
        """Run the first update check only after startup model restore settles."""
        try:
            enabled = self._stored_auto_update_enabled()
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(
                "Failed to read local runtime auto-update preference: %s",
                exc,
            )
            return
        if enabled:
            self.request_auto_update_check()

    @staticmethod
    def _read_auto_update_setting(config_path: Path) -> bool:
        try:
            with open(config_path, "r", encoding="utf-8") as file_obj:
                payload = json.load(file_obj)
        except (OSError, ValueError):
            return False
        return isinstance(payload, dict) and payload.get("auto_update") is True

    def _stored_auto_update_enabled(self) -> bool:
        saved = self.context.storage.read_json("data-root.json", {})
        data_dir = self._resolve_data_directory(saved)
        return self._read_auto_update_setting(data_dir / "config.json")

    def request_auto_update_check(self) -> None:
        """Schedule one coalesced update check without starting a poll loop."""
        if self.closed or self._closing or self._failed:
            return
        self._auto_update_requested = True
        task = self._auto_update_task
        if task is None or task.done():
            self._auto_update_task = asyncio.create_task(
                self._auto_update_worker(),
                name="qwenpaw-local-runtime-auto-update",
            )

    async def _auto_update_worker(self) -> None:
        """Run requested update checks in the background, then go idle."""
        try:
            while True:
                self._auto_update_requested = False
                try:
                    manager = await self.manager()
                    await manager.run_auto_update_once()
                except asyncio.CancelledError:
                    raise
                except SDKError:
                    # The plugin is closing or failed to load; stop checking.
                    return
                except Exception as exc:  # pylint: disable=broad-except
                    logger.warning(
                        "Local runtime auto-update check failed: %s",
                        exc,
                    )
                if not self._auto_update_requested:
                    return
        except asyncio.CancelledError:  # pylint: disable=try-except-raise
            raise
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(
                "Local runtime auto-update check failed: %s",
                exc,
            )
        finally:
            if self._auto_update_task is asyncio.current_task():
                self._auto_update_task = None

    def _guard(self):
        if self.closed or self._closing or self._failed:
            raise SDKError("Local model provider needs to be reloaded")

    def _resolve_data_directory(self, saved):
        data_dir = Path(
            self.context.config.get(
                "data_dir",
                saved.get("data_dir", self.context.storage.path("runtime")),
            ),
        )
        # Workers resolve staging paths too. Use the same root spelling here
        # so promoting a download through a symlink can compute relative paths.
        return data_dir.expanduser().resolve()

    async def data_directory(self):
        """Resolve owned data without creating a manager or writing settings."""
        saved = await self.context.storage.aread_json("data-root.json", {})
        return self._resolve_data_directory(saved)

    def runtime_status(self, engine=None):
        """Describe this owner's server without starting or probing it."""
        self._guard()
        if not self._started:
            return {"running": False, "initialized": False}
        describe = getattr(self._manager, "get_engine_server_status", None)
        # The engine-aware status method is optional so a manager built by an
        # older plugin copy still reports through the engine-agnostic call.
        # pylint: disable=not-callable
        status = (
            describe(engine)
            if callable(describe)
            else (self._manager.get_server_status())
        )
        return {"initialized": True, **status}

    async def _start(self):
        if self._manager is not None:
            return
        from .manager import LocalModelManager

        saved = await self.context.storage.aread_json("data-root.json", {})
        data_dir = self._resolve_data_directory(saved)
        if saved.get("data_dir") != str(data_dir):
            await self.context.storage.awrite_json(
                "data-root.json",
                {"data_dir": str(data_dir)},
            )

        async def initialize():
            try:
                self._manager = LocalModelManager()
                await self._manager.start(data_dir)
            except BaseException:
                self._failed = True
                raise
            self._started = True

        await finish(initialize())

    async def manager(self):
        """Return the initialized manager; reads may observe server startup."""
        self._guard()
        if not self._started:
            async with self._lock:
                self._guard()
                await self._start()
        return self._manager

    @asynccontextmanager
    async def _operation(self, initialize=True):
        self._guard()
        async with self._lock:
            self._guard()
            if initialize:
                await self._start()
            yield self._manager

    async def _publish(self, result, model=None):
        """Publish the endpoint and apply an explicit model choice together."""

        async def publish():
            await self.handle.update(
                base_url=f"http://127.0.0.1:{result.port}/v1",
                models=(model,) if model is not None else None,
            )
            self._server_info = result
            if model is not None:
                self._manually_stopped = False
                await self.handle.select(model.id, model_type=model.model_type)

        await finish(publish())
        return result

    def _active_engine(self, manager):
        """Return the engine that owns the published or persisted server."""
        engine = getattr(self._server_info, "engine", None)
        if engine:
            return engine
        get_engine = getattr(manager, "get_engine", None)
        if callable(get_engine):
            return get_engine()
        return "llamacpp"

    @staticmethod
    def _engine_server_status(manager, engine):
        """Read one engine's server status, keeping legacy managers working."""
        describe = getattr(manager, "get_engine_server_status", None)
        if callable(describe):
            return describe(engine)
        return manager.get_server_status()

    async def _stopped(self):
        self._manually_stopped = True
        self._server_info = None
        await self.handle.update(base_url="", models=())
        await self.handle.clear_selection()
        await self.handle.clear_selection(model_type="decision")

    async def start_server(self, model_id, engine=None):
        async with self._operation() as manager:
            setup = getattr(manager, "setup_server", None)
            if callable(setup):
                # Legacy clients omit the engine and keep using llama.cpp;
                # the manager still enforces one serving engine at a time.
                result = await setup(  # pylint: disable=not-callable
                    model_id,
                    engine=engine or "llamacpp",
                    before_restart=self._check_restart,
                )
            else:
                result = await manager.ensure_server(
                    model_id,
                    before_restart=self._check_restart,
                )
            model = result.model_info
            info = ModelInfo(
                id=model.id,
                name=model.name,
                max_input_length=None,
                is_free=None,
                supports_multimodal=model.supports_multimodal,
                supports_image=model.supports_image,
                supports_video=model.supports_video,
                probe_source=model.probe_source,
                model_type=model.model_type,
            )
            return await self._publish(result, info)

    async def stop_server(self, engine=None):
        async with self._operation() as manager:

            async def stop():
                if engine:
                    await manager.stop_engine_server(engine)
                else:
                    await manager.stop_server()
                await self._stopped()

            await finish(stop())
        if manager.get_config().auto_update:
            self.request_auto_update_check()

    async def start_runtime_download(self, engine=None):
        async with self._operation() as manager:

            async def start():
                started = (
                    await manager.start_engine_download(engine)
                    if engine
                    else await manager.start_runtime_download()
                )
                if started:
                    await self._stopped()

            # Finish applying the stopped state before releasing the lock
            # if the request is cancelled during runtime download setup.
            await finish(start())

    async def cancel_runtime_download(self, engine=None):
        async with self._operation() as manager:
            if engine:
                await run_io(manager.cancel_engine_download, engine)
            else:
                await run_io(manager.cancel_runtime_download)

    async def start_model_download(
        self,
        model_id,
        *,
        source=None,
        engine=None,
    ):
        async with self._operation() as manager:
            if engine is None:
                await run_io(
                    manager.start_model_download,
                    model_id,
                    source=source,
                )
            else:
                await run_io(
                    manager.start_model_download,
                    model_id,
                    source=source,
                    engine=engine,
                )

    async def cancel_model_download(self):
        async with self._operation() as manager:
            await run_io(manager.cancel_model_download)

    async def remove_downloaded_model(self, model_id, engine=None):
        async with self._operation() as manager:
            if engine is None:
                await run_io(manager.remove_downloaded_model, model_id)
            else:
                await run_io(manager.remove_downloaded_model, model_id, engine)

    def _check_restart(self, pid):
        active = sum(current == pid for current in self._users.values())
        if active:
            raise PluginBusyError(self.context.plugin_id, active)

    async def _ensure_server(self, model_id):
        manager = self._manager
        engine = self._active_engine(manager)
        status = self._engine_server_status(manager, engine)
        if (
            status["running"]
            and self._server_info is not None
            and self._server_info.port == status["port"]
            and self._server_info.model_info.id == model_id
            and status["model_name"]
            in (model_id, self._server_info.model_info.name)
        ):
            return self._server_info
        setup = getattr(manager, "setup_server", None)
        if callable(setup):
            result = await setup(  # pylint: disable=not-callable
                model_id,
                engine=engine or "llamacpp",
                before_restart=self._check_restart,
            )
        else:
            result = await manager.ensure_server(
                model_id,
                before_restart=self._check_restart,
            )
        return await self._publish(result)

    @asynccontextmanager
    async def connect(self, context, model_id):
        purpose = context.connection_purpose
        key = object()
        try:
            async with self._operation(
                initialize=purpose == "inference",
            ) as manager:
                if self._manually_stopped or manager is None:
                    raise SDKError(
                        "Start the local server in Local Model Management first",
                    )
                engine = self._active_engine(manager)
                status = self._engine_server_status(manager, engine)
                if purpose == "check":
                    expected = {model_id.strip()}
                    if (
                        self._server_info is not None
                        and self._server_info.model_info.id == model_id.strip()
                    ):
                        expected.add(self._server_info.model_info.name)
                    if (
                        not status["running"]
                        or status["model_name"] not in expected
                    ):
                        raise SDKError(
                            "Start this local model in Local Model Management first",
                        )
                    port = status["port"]
                else:
                    if purpose == "probe" and (
                        self._server_info is None
                        or self._server_info.model_info.id != model_id
                    ):
                        raise SDKError(
                            "This local model is no longer published",
                        )
                    # Management publishes exactly one model. Other catalog
                    # shapes do not identify a single managed server.
                    published = self.handle.published_model_ids
                    if len(published) == 1 and model_id != published[0]:
                        raise SDKError(
                            f"Local Model Management selected "
                            f"{published[0]!r}; cannot serve {model_id!r}",
                        )
                    result = await self._ensure_server(model_id)
                    port = result.port
                    status = self._engine_server_status(manager, engine)
                self._users[key] = status["pid"]
            yield f"http://127.0.0.1:{port}/v1"
        finally:
            self._users.pop(key, None)

    async def _stop_auto_update(self) -> None:
        """Cancel the background loop and wait for it to finish."""
        self._auto_update_requested = False
        task = self._auto_update_task
        self._auto_update_task = None
        if task is None or task.done():
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def close(self):
        async with self._lock:
            if self.closed:
                return
            if self._users:
                raise PluginBusyError(self.context.plugin_id, len(self._users))
            self._closing = True
            try:
                await self._stop_auto_update()
                if self._manager is not None:
                    await self._manager.close()
            except BaseException:
                self._closing = False
                self._resume_auto_update_after_failed_close()
                raise
            self.closed = True
            self._closing = False
            self._failed = True

    def _resume_auto_update_after_failed_close(self) -> None:
        manager = self._manager
        if manager is None or self.closed:
            return
        try:
            enabled = manager.get_config().auto_update
        except Exception:  # pylint: disable=broad-except
            enabled = False
        if enabled:
            self.request_auto_update_check()
