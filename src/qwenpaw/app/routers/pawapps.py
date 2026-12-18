# -*- coding: utf-8 -*-
"""PawApp API router - List, manage, and serve installed PawApps.

Delegates to the PluginRegistry for app listing. Any plugin with
``meta.pawapp`` fields is automatically recognized as a PawApp.
Falls back to scanning the plugins directory for ``plugin.json`` files
with ``meta.pawapp`` when the PluginRegistry is not yet ready.
"""

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

import asyncio
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from ...plugins.browser_access import browser_prefixes
from ...installation_origin import read_plugin_origin
from ...utils.io_utils import run_sync_io
from ...plugins.registry import MemoryBackendInUseError
from ...plugins.session_storage import SessionStorageInUseError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/pawapps", tags=["pawapps"])


def _get_apps_dir() -> Path:
    """Return the directory holding installed 'app'-type plugins.

    Apps install into the plugins directory alongside every other
    plugin; there is no separate apps directory.
    """
    from ...config.utils import get_plugins_dir

    return get_plugins_dir()


# ─── Shared helpers ────────────────────────────────────────────────────


def _build_app_info(
    manifest: Dict[str, Any],
    fallback_id: str = "",
) -> Dict[str, Any]:
    """Build a normalised app-info dict from a manifest."""
    meta = manifest.get("meta", {}) or {}
    pawapp_meta = meta.get("pawapp", {})
    return {
        "id": manifest.get("id", fallback_id),
        "name": manifest.get("name", fallback_id),
        "version": manifest.get("version", "0.0.0"),
        "installation_origin": read_plugin_origin(
            _get_apps_dir(),
            str(manifest.get("id", fallback_id)),
        ),
        "description": manifest.get("description", ""),
        "description_i18n": manifest.get("description_i18n", {}) or {},
        "author": manifest.get("author", ""),
        "category": pawapp_meta.get("category", ""),
        "icon": pawapp_meta.get("icon", ""),
        "icon_url": pawapp_meta.get("icon_url", ""),
        "entry_page": pawapp_meta.get("entry_page", ""),
        "launch_scope": pawapp_meta.get(
            "launch_scope",
            "page",
        ),
        "status": "installed",
        "settings": meta.get("settings", []),
    }


# ─── Registry-based listing (preferred) ───────────────────────────────


def _get_pawapps_from_registry(
    request: Request,
) -> List[Dict[str, Any]]:
    """Query PluginRegistry for all loaded PawApp plugins."""
    registry = getattr(
        request.app.state,
        "plugin_registry",
        None,
    )
    if registry is None:
        return []

    apps: List[Dict[str, Any]] = []
    for plugin_id, manifest in registry.get_all_plugin_manifests().items():
        if not isinstance(manifest, dict):
            continue
        meta = manifest.get("meta", {})
        if not meta.get("pawapp"):
            continue
        apps.append(_build_app_info(manifest, plugin_id))

    return apps


# ─── Fallback: directory scanning ─────────────────────────────────────


def _load_plugin_json(
    plugin_dir: Path,
) -> Optional[Dict[str, Any]]:
    """Load ``plugin.json`` from a plugin directory."""
    manifest_path = plugin_dir / "plugin.json"
    if not manifest_path.exists():
        return None
    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.warning(
            "Failed to load plugin.json from %s: %s",
            manifest_path,
            e,
        )
        return None


def _scan_installed_apps_fallback() -> List[Dict[str, Any]]:
    """Scan plugins dir for app-type plugins (startup fallback).

    Used only before the PluginRegistry is populated.
    """
    apps_dir = _get_apps_dir()
    if not apps_dir.exists():
        return []

    apps = []
    for item in apps_dir.iterdir():
        if not item.is_dir():
            continue
        manifest = _load_plugin_json(item)
        if not manifest:
            continue
        meta = manifest.get("meta", {}) or {}
        if not meta.get("pawapp"):
            continue
        apps.append(_build_app_info(manifest, item.name))

    return apps


# ─── API Endpoints ────────────────────────────────────────────────────


@router.get("")
async def list_pawapps(request: Request) -> Dict[str, Any]:
    """List all installed PawApps.

    Prefers PluginRegistry data; falls back to directory scan when
    the registry is not yet populated (e.g. during early startup).
    """
    apps = await run_sync_io(_get_pawapps_from_registry, request)
    if not apps:
        # Run blocking directory scan in thread pool
        apps = await asyncio.to_thread(_scan_installed_apps_fallback)
    return {"apps": apps, "total": len(apps)}


@router.get("/{app_id}")
async def get_pawapp(app_id: str, request: Request) -> Dict[str, Any]:
    """Get details of a specific PawApp."""
    apps = await run_sync_io(_get_pawapps_from_registry, request)
    if not apps:
        # Run blocking directory scan in thread pool
        apps = await asyncio.to_thread(_scan_installed_apps_fallback)
    for app in apps:
        if app["id"] == app_id:
            registry = getattr(request.app.state, "plugin_registry", None)
            return {
                **app,
                "browser_prefixes": browser_prefixes(registry, app_id),
            }
    raise HTTPException(status_code=404, detail=f"PawApp '{app_id}' not found")


@router.delete("/{app_id}")
async def uninstall_pawapp(
    app_id: str,
    request: Request,
    interrupt_tasks: bool = False,
) -> Dict[str, Any]:
    """Uninstall a PawApp by deleting its directory under ~/.copaw/apps.

    Falls back to unloading a plugin-based PawApp via the plugin loader
    when no matching directory exists. A backend restart may be needed to
    fully unmount any already-mounted backend routers.
    """
    # Security: app_id must be a single, non-traversal path segment.
    if not app_id or "/" in app_id or "\\" in app_id or app_id in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid app id")

    apps_dir = _get_apps_dir()
    app_dir = apps_dir / app_id
    try:
        if app_dir.resolve().parent != apps_dir.resolve():
            raise HTTPException(status_code=400, detail="Invalid app path")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid app path",
        ) from exc

    loader = getattr(request.app.state, "plugin_loader", None)
    if loader is None:
        raise HTTPException(
            status_code=503,
            detail="Plugin loader is not ready yet.",
        )
    try:
        from ...plugins.lifecycle import UnloadMode
        from ...plugins.activity import PluginBusyError
        from .plugins import memory_in_use_detail, unload_http_detail

        report = await loader.lifecycle.unload(
            app_id,
            UnloadMode.UNINSTALL,
            delete_files=True,
            **({"interrupt_tasks": True} if interrupt_tasks else {}),
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail=f"PawApp '{app_id}' not found",
        ) from exc
    except PluginBusyError as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    except (MemoryBackendInUseError, SessionStorageInUseError) as exc:
        still_loaded = loader.get_loaded_plugin(app_id) is not None
        raise HTTPException(
            status_code=409,
            detail=memory_in_use_detail(
                app_id,
                exc,
                loaded=still_loaded,
                kind="PawApp",
            ),
        ) from exc
    except Exception as exc:  # noqa: BLE001
        logger.error("PawApp uninstall failed for '%s': %s", app_id, exc)
        raise HTTPException(
            status_code=500,
            detail=f"Uninstall failed: {exc}",
        ) from exc
    still_loaded = loader.get_loaded_plugin(app_id) is not None
    if not report.clean or not report.quiescent or still_loaded:
        raise HTTPException(
            status_code=409,
            detail=unload_http_detail(
                app_id,
                report,
                loaded=still_loaded,
                kind="PawApp",
            ),
        )
    return {"id": app_id, "message": f"PawApp '{app_id}' uninstalled."}


@router.get("/{app_id}/settings")
async def get_pawapp_settings(app_id: str, request: Request) -> Dict[str, Any]:
    """Get settings schema for a PawApp."""
    apps = await run_sync_io(_get_pawapps_from_registry, request)
    if not apps:
        # Run blocking directory scan in thread pool
        apps = await asyncio.to_thread(_scan_installed_apps_fallback)
    for app in apps:
        if app["id"] == app_id:
            return {"app_id": app_id, "settings": app.get("settings", [])}
    raise HTTPException(status_code=404, detail=f"PawApp '{app_id}' not found")


@router.get("/{app_id}/static/{file_path:path}")
async def serve_pawapp_static(app_id: str, file_path: str):
    """Serve static files for a PawApp (frontend assets)."""
    # Security: app_id must be a single, non-traversal path segment.
    if not app_id or "/" in app_id or "\\" in app_id or app_id in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid app id")

    apps_dir = _get_apps_dir()
    app_dir = apps_dir / app_id

    # Security: verify app_dir is actually under apps_dir.
    try:
        if app_dir.resolve().parent != apps_dir.resolve():
            raise HTTPException(status_code=400, detail="Invalid app path")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid app path",
        ) from exc

    if not app_dir.exists():
        raise HTTPException(
            status_code=404,
            detail=f"PawApp '{app_id}' not found",
        )

    # Security: prevent path traversal.
    # Resolve the requested file path and verify it stays inside app_dir.
    requested_path = (app_dir / file_path).resolve()

    if not requested_path.is_relative_to(app_dir.resolve()):
        raise HTTPException(
            status_code=403,
            detail="Access denied",
        )

    if not requested_path.exists() or not requested_path.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"File not found: {file_path}",
        )

    return FileResponse(str(requested_path))
