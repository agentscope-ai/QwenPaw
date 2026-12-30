# -*- coding: utf-8 -*-
# flake8: noqa: E501
"""Composition root for the unique Creator API.

Routes in this router intentionally begin at ``/projects``.  The QwenPaw host
mounts the router at ``/qwenpaw-creator`` and standalone development mounts it at
``/api/qwenpaw-creator``.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from services.project_files.facade import CreatorFileServices
from services.runtime_files.runtime_dependencies import (
    creator_runtime_dependency_health,
)

from .file_asset_routes import router as file_assets_router
from .example_routes import router as examples_router
from .feedback_routes import router as feedback_router
from .file_execution_routes import router as file_execution_router
from .file_media_routes import router as file_media_router
from .file_session_routes import router as file_sessions_router
from .file_script_routes import router as file_script_router
from .file_source_intelligence_routes import (
    router as file_source_intelligence_router,
)
from .model_routes import bind_creator_tool_config
from .model_routes import router as model_router
from .observability_routes import router as observability_router
from .project_file_routes import router as project_files_router
from .project_routes import storage_router
from .project_routes import router as projects_router
from .skill_routes import router as skill_router
from .subtitle_style_routes import router as subtitle_styles_router
from .video_template_routes import router as video_templates_router
from .voice_routes import router as voice_router
from .work_graph_routes import router as work_graph_router
from .prompt_sync_routes import router as prompt_sync_router
from .storage_profile_routes import router as storage_profile_router
from .dependencies import (
    CreatorErrorRoute,
    bind_creator_trace_request,
    project_file_services,
)

router = APIRouter(
    dependencies=[Depends(bind_creator_trace_request)],
    route_class=CreatorErrorRoute,
)
# Listing and archive transfer must remain available with invalid model settings.
router.include_router(storage_router)
# A storage report is a diagnostic: it must also survive invalid model settings.
router.include_router(storage_profile_router)
configured_router = APIRouter(
    dependencies=[Depends(bind_creator_tool_config)],
    route_class=CreatorErrorRoute,
)
configured_router.include_router(projects_router)
configured_router.include_router(examples_router)
configured_router.include_router(project_files_router)
configured_router.include_router(file_assets_router)
configured_router.include_router(file_script_router)
configured_router.include_router(file_source_intelligence_router)
configured_router.include_router(file_sessions_router)
configured_router.include_router(file_execution_router)
configured_router.include_router(file_media_router)
configured_router.include_router(work_graph_router)
configured_router.include_router(prompt_sync_router)
configured_router.include_router(model_router)
configured_router.include_router(observability_router)
configured_router.include_router(feedback_router)
configured_router.include_router(video_templates_router)
configured_router.include_router(subtitle_styles_router)
configured_router.include_router(skill_router)
configured_router.include_router(voice_router)
router.include_router(configured_router)


@lru_cache(maxsize=1)
def _creator_plugin_identity() -> dict[str, str]:
    """Read the plugin's id/version straight from plugin.json (single source)."""

    manifest = Path(__file__).resolve().parents[2] / "plugin.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    return {
        "plugin_id": str(data.get("id", "")),
        "version": str(data.get("version", "")),
    }


@router.get("/version", tags=["infrastructure"])
async def version(request: Request) -> JSONResponse:
    """Return the Creator plugin version (public-safe payload).

    Mirrors the host ``/api/version`` contract so tooling can probe this
    deployment.  The router is mounted at plugin registration, which is
    before activation commits, so the handler also gates readiness: it
    answers 503 until the plugin is active and its bundle exists — the
    point at which the console loader will execute the PawApp frontend.
    This is stricter than the host backend servability check (enabled
    and not failed): it additionally requires the activation commit and
    the bundle file.
    """
    identity = _creator_plugin_identity()
    payload = {**identity, "runtime": "creator-filesystem"}
    ready, detail = _host_plugin_ready(request, identity["plugin_id"])
    if not ready:
        return JSONResponse(
            status_code=503,
            content={**payload, "status": "starting", "detail": detail},
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(
        content=payload,
        headers={"Cache-Control": "no-store"},
    )


def _host_plugin_ready(request: Request, plugin_id: str) -> tuple[bool, str]:
    """Stricter than host servability: matches the console executable gate."""
    state = getattr(request.app, "state", None)
    if state is None or not hasattr(state, "plugin_loader"):
        return True, ""  # standalone development mount without host lifecycle
    loader = getattr(state, "plugin_loader", None)
    if loader is None:
        return False, "host plugin system is starting"
    if plugin_id in getattr(loader, "startup_blocked_plugins", ()):
        return False, "plugin startup blocked"
    record = loader.get_loaded_plugin(plugin_id)
    if record is None:
        return False, "plugin discovery in progress"
    if not record.enabled:
        return False, "plugin is disabled"
    status = getattr(record, "status", "active")
    if status != "active":
        return False, f"plugin status={status}"
    if not _frontend_entry_present(record):
        return False, "frontend bundle missing"
    return True, ""


def _frontend_entry_present(record: Any) -> bool:
    """The PawApp frontend is loadable only when its bundle file exists."""
    entry = getattr(record.manifest.entry, "frontend", None)
    return bool(entry) and (record.source_path / entry).is_file()


@router.get("/health", tags=["infrastructure"])
async def health(
    services: CreatorFileServices = Depends(project_file_services),
) -> dict[str, Any]:
    project_errors = len(services.startup_recovery.integrity_errors)
    review_errors = len(services.startup_review_recovery.integrity_errors)
    dependencies = creator_runtime_dependency_health()
    return {
        "status": (
            "ok"
            if project_errors + review_errors == 0
            and dependencies["status"] == "ok"
            else "degraded"
        ),
        "runtime": "creator-filesystem",
        "projectRecoveryErrors": project_errors,
        "reviewRecoveryErrors": review_errors,
        "dependencies": dependencies,
    }
