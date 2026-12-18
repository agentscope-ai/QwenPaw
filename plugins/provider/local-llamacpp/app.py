# -*- coding: utf-8 -*-
"""The existing local-model management API, owned by the plugin."""

import json
from dataclasses import asdict
from functools import wraps

from pydantic import BaseModel, Field, ValidationError
from qwenpaw.plugins import PluginBusyError, SDKError
from qwenpaw.plugins.apps import HttpResponse, PawApp

from .io_helpers import run_io
from .model_types import DownloadSource


class StartServerRequest(BaseModel):
    model_id: str
    engine: str | None = None


class StartModelDownloadRequest(BaseModel):
    model_name: str
    source: DownloadSource = DownloadSource.AUTO
    engine: str | None = None


class ConfigRequest(BaseModel):
    max_context_length: int | None = Field(default=None, ge=32768)
    port: int | None = Field(default=None, ge=1, le=65535)
    generate_kwargs: dict | None = None
    gpu_acceleration: bool | None = None
    auto_update: bool | None = None
    engine: str | None = None


class DownloadProgress(BaseModel):
    status: str
    model_name: str | None = None
    downloaded_bytes: int
    total_bytes: int | None = None
    speed_bytes_per_sec: float
    source: str | None = None
    error: str | None = None
    local_path: str | None = None


class ApiError(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status
        self.detail = detail


# Management routes share one provider and response conversion.
# pylint: disable-next=too-many-statements
def create_app(provider):
    app = PawApp("Local models", app_id="local-models")
    run_sync = run_io

    @app.route("/diagnostics")
    async def diagnostics(_context, _request):
        return HttpResponse(provider.runtime_status())

    @app.route("/engines")
    async def engines(_context, _request):
        manager = await provider.manager()
        return HttpResponse(
            [
                await manager.get_engine_status(engine)
                for engine in manager.list_engines()
            ],
        )

    def route(path, methods=("GET",), *, body=None):
        def decorate(handler):
            @wraps(handler)
            async def endpoint(_context, request):
                try:
                    payload = (
                        body.model_validate(request.json())
                        if body
                        else request
                    )
                    return await handler(payload, await provider.manager())
                except ValidationError as exc:
                    details = json.loads(exc.json(include_url=False))
                    for detail in details:
                        detail["loc"] = ["body", *detail["loc"]]
                    return HttpResponse({"detail": details}, status=422)
                except json.JSONDecodeError as exc:
                    return HttpResponse(
                        {
                            "detail": [
                                {
                                    "type": "json_invalid",
                                    "loc": ["body", exc.pos],
                                    "msg": "JSON decode error",
                                    "input": {},
                                    "ctx": {"error": exc.msg},
                                },
                            ],
                        },
                        status=422,
                    )
                except PluginBusyError as exc:
                    return HttpResponse({"detail": exc.detail}, status=409)
                except ValueError as exc:
                    return HttpResponse({"detail": str(exc)}, status=400)
                except ApiError as exc:
                    return HttpResponse(
                        {"detail": exc.detail},
                        status=exc.status,
                    )

            app.route(path, methods=methods)(endpoint)
            return handler

        return decorate

    @route("/server")
    async def server_status(request, manager):
        engine = request.query.get("engine")
        describe = getattr(manager, "get_engine_status", None)
        if callable(describe):
            status = await describe(engine)
        else:
            installable, install_message = await run_sync(
                manager.check_installability,
            )
            installed, install_state_message = await run_sync(
                manager.check_installation,
            )
            state = await run_sync(manager.get_server_status)
            accelerator = await manager.get_accelerator_snapshot()
            version = await manager.get_version_snapshot()
            status = {
                "id": engine or "llamacpp",
                "name": "llama.cpp",
                "installable": installable,
                "installed": installed,
                "running": bool(state["running"]),
                "available": False,
                "port": state["port"],
                "model_name": state["model_name"],
                "message": (
                    install_message
                    if not installable
                    else install_state_message or None
                ),
                "accelerator": accelerator["accelerator"],
                "device_name": accelerator["device_name"],
                "version": version,
            }
        if not status["installable"]:
            return {
                **status,
                "available": False,
                "message": status["message"]
                or "Current environment does not support this engine",
            }
        if not status["installed"]:
            return {**status, "available": False}
        ready = False
        message = status["message"]
        transitioning = getattr(manager, "is_engine_transitioning", None)
        is_transitioning = (
            await run_sync(transitioning, engine)
            if callable(transitioning)
            else await run_sync(manager.is_server_transitioning)
        )
        if status["running"] and is_transitioning:
            message = "Local server is starting"
        elif status["running"]:
            try:
                check_ready = getattr(
                    manager,
                    "check_server_ready",
                    None,
                )
                if callable(check_ready):
                    ready = await check_ready(engine, timeout=3.0)
                else:
                    ready = await manager.server_ready(timeout=3.0)
            except RuntimeError as exc:
                message = str(exc)
            except ValueError:
                message = "Local server status is temporarily unavailable"
        else:
            message = "Local server is not running, please start it first"
        return {
            **status,
            "available": status["installed"] and ready,
            "message": message,
        }

    @route("/server", ("POST",), body=StartServerRequest)
    async def start(payload, _manager):
        try:
            if payload.engine:
                result = await provider.start_server(
                    payload.model_id,
                    engine=payload.engine,
                )
            else:
                result = await provider.start_server(payload.model_id)
        except PluginBusyError:
            raise
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            raise ApiError(400, str(exc)) from exc
        return {
            "port": result.port,
            "engine": getattr(result, "engine", payload.engine or "llamacpp"),
            "model_info": {
                "source": "builtin",
                **{
                    key: value
                    for key, value in asdict(result.model_info).items()
                    if key not in {"size_bytes", "downloaded", "source"}
                },
            },
        }

    @route("/server", ("DELETE",))
    async def stop(request, _manager):
        engine = request.query.get("engine")
        if engine:
            await provider.stop_server(engine=engine)
        else:
            await provider.stop_server()
        return {"status": "ok", "message": "Local server stopped"}

    @route("/server/update")
    async def has_update(request, manager):
        engine = request.query.get("engine")
        installed, _ = await run_sync(
            manager.check_engine_installation,
            engine,
        )
        return {
            "has_update": installed
            and await manager.has_engine_update(engine),
        }

    @route("/server/download", ("POST",))
    async def install(request, _manager):
        try:
            engine = request.query.get("engine")
            if engine:
                await provider.start_runtime_download(engine=engine)
            else:
                await provider.start_runtime_download()
        except (RuntimeError, ValueError) as exc:
            raise ApiError(409, str(exc)) from exc
        return {
            "status": "accepted",
            "message": "Local runtime download started",
        }

    @route("/server/download")
    async def installation_progress(request, manager):
        return DownloadProgress.model_validate(
            await run_sync(
                manager.get_engine_download_progress,
                request.query.get("engine"),
            ),
        ).model_dump(mode="json")

    @route("/server/download", ("DELETE",))
    async def cancel_installation(request, _manager):
        engine = request.query.get("engine")
        if engine:
            await provider.cancel_runtime_download(engine=engine)
        else:
            await provider.cancel_runtime_download()
        return {
            "status": "ok",
            "message": "Local runtime download cancellation requested",
        }

    @route("/models")
    async def models(request, manager):
        engine = request.query.get("engine")
        if engine:
            recommended = await run_sync(
                manager.get_recommended_models,
                engine,
            )
            downloaded = await run_sync(
                manager.list_downloaded_models,
                engine,
            )
        else:
            recommended = await run_sync(manager.get_recommended_models)
            downloaded = await run_sync(manager.list_downloaded_models)
        listed = {model.id: model for model in recommended}
        for model in downloaded:
            listed.setdefault(model.id, model)
        return [asdict(model) for model in listed.values()]

    @route("/models/download", ("POST",), body=StartModelDownloadRequest)
    async def download(payload, _manager):
        try:
            if payload.engine:
                await provider.start_model_download(
                    payload.model_name,
                    source=payload.source,
                    engine=payload.engine,
                )
            else:
                await provider.start_model_download(
                    payload.model_name,
                    source=payload.source,
                )
        except RuntimeError as exc:
            raise ApiError(409, str(exc)) from exc
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc
        return {
            "status": "accepted",
            "message": f"Local model download started: {payload.model_name}",
        }

    @route("/models/download")
    async def download_progress(request, manager):
        engine = request.query.get("engine")
        if engine:
            progress = await run_sync(
                manager.get_model_download_progress,
                engine,
            )
        else:
            progress = await run_sync(manager.get_model_download_progress)
        return DownloadProgress.model_validate(progress).model_dump(
            mode="json",
        )

    @route("/models/download", ("DELETE",))
    async def cancel_download(_request, _manager):
        await provider.cancel_model_download()
        return {
            "status": "ok",
            "message": "Local model download cancellation requested",
        }

    @route("/models/{model_id:path}", ("DELETE",))
    @route("/models", ("DELETE",))
    async def delete(request, _manager):
        model_id = request.path_params.get("model_id") or request.query.get(
            "model_id",
        )
        if not model_id:
            raise ApiError(400, "A model ID is required")
        try:
            engine = request.query.get("engine")
            if engine:
                await provider.remove_downloaded_model(
                    model_id,
                    engine=engine,
                )
            else:
                await provider.remove_downloaded_model(model_id)
        except SDKError as exc:
            raise ApiError(409, str(exc)) from exc
        except ValueError as exc:
            raise ApiError(404, str(exc)) from exc
        return {"status": "ok", "message": f"Local model deleted: {model_id}"}

    @route("/config", ("PUT",), body=ConfigRequest)
    async def configure(payload, manager):
        if payload.max_context_length is not None:
            await manager.set_max_context_length(payload.max_context_length)
        if "port" in payload.model_fields_set:
            await manager.set_port(payload.port)
        if payload.gpu_acceleration is not None:
            await manager.set_gpu_acceleration(payload.gpu_acceleration)
        if payload.auto_update is not None:
            await manager.set_auto_update(payload.auto_update)
        if payload.engine is not None:
            await manager.set_engine(payload.engine)
        if payload.auto_update:
            provider.request_auto_update_check()
        if payload.generate_kwargs is not None:
            await provider.handle.update(
                generate_kwargs=payload.generate_kwargs,
            )
        return {"status": "ok", "message": "Local model settings updated"}

    @route("/config")
    async def configuration(_request, manager):
        return asdict(await run_sync(manager.get_config))

    return app
