# -*- coding: utf-8 -*-
# pylint:disable=too-many-branches
"""Plugin API routes: list plugins with UI metadata and serve plugin
static files.  Also provides runtime install / uninstall endpoints."""

import asyncio
from collections import OrderedDict
import hashlib
import http.client
import json
import logging
import mimetypes
import re
import ssl
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from urllib.parse import urlsplit

from fastapi import (
    APIRouter,
    BackgroundTasks,
    HTTPException,
    Request,
    Response,
    UploadFile,
    File,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ...plugins.errors import SDKRestartRequiredError
from ...plugins.lifecycle import PluginReloadError
from ...plugins.archive import find_plugin_root, safe_extract_zip
from ...plugins.dependency_upgrade import (
    DependencyUpgradeRequired,
    dependency_upgrades,
)
from ...plugins.dependency_gate import SharedDependencyError
from ...market.registry import MarketProviderBusyError
from ...installation_origin import read_plugin_origin
from ...utils.io_utils import run_async_to_completion, run_sync_io
from ...plugins.activity import PluginBusyError
from ...plugins.registry import MemoryBackendInUseError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/plugins", tags=["plugins"])


def dependency_http_error(exc):
    """Keep upgrade decisions machine-readable for every install client."""
    if isinstance(exc, DependencyUpgradeRequired):
        return HTTPException(
            status_code=409,
            detail={
                "code": "DEPENDENCY_UPGRADE_REQUIRED",
                "message": str(exc),
                "operation": exc.operation,
            },
        )
    code = exc.reason_code or "DEPENDENCY_PLAN_UNVERIFIED"
    instructions = {
        "DEPENDENCY_UNSATISFIED": "Resolve the missing dependency requirements, then retry installation.",
        "DEPENDENCY_ENVIRONMENT_IDENTITY_CHANGED": (
            "The dependency environment changed; verify the active "
            "environment, then retry installation."
        ),
        "DEPENDENCY_REPAIR_REQUIRED": "Complete the pending dependency repair before retrying installation.",
        "DEPENDENCY_RESTART_REQUIRED": (
            "Restart the backend to release the affected dependencies, "
            "then retry installation."
        ),
    }
    logger.info("Plugin dependency refusal: code=%s", _log_safe(code))
    return HTTPException(
        status_code=409,
        detail={
            "code": code,
            "message": str(exc),
            "instructions": [
                instructions.get(
                    code,
                    "Review the dependency preparation error before retrying installation.",
                ),
            ],
        },
    )


def _upgrade_manager(request):
    loader = getattr(request.app.state, "plugin_loader", None)
    if loader is None:
        raise HTTPException(
            status_code=503,
            detail="Plugin loader is not ready yet.",
        )
    return dependency_upgrades(loader)


@router.get("/dependency-upgrades/{operation_id}")
async def dependency_upgrade_status(operation_id: str, request: Request):
    try:
        return await asyncio.to_thread(
            _upgrade_manager(request).status,
            operation_id,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/dependency-upgrades/{operation_id}/apply")
async def apply_dependency_upgrade(
    operation_id: str,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    background: bool = False,
):
    try:
        manager = _upgrade_manager(request)
        if background:
            operation = await run_sync_io(manager.status, operation_id)
            if operation["status"] in {"needs_confirmation", "preparing"}:
                # Return before the CLI releases its shared environment lease.
                background_tasks.add_task(
                    manager.apply,
                    operation_id,
                    wait_for_readers=True,
                )
                response.status_code = 202
            return operation
        return await manager.apply(operation_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (SharedDependencyError, DependencyUpgradeRequired) as exc:
        raise dependency_http_error(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "DEPENDENCY_UPGRADE_BLOCKED", "message": str(exc)},
        ) from exc


@router.delete("/dependency-upgrades/{operation_id}")
async def cancel_dependency_upgrade(operation_id: str, request: Request):
    try:
        return await asyncio.to_thread(
            _upgrade_manager(request).cancel,
            operation_id,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _interrupt_options(interrupt_tasks: bool) -> dict[str, Any]:
    """Keep existing callers unchanged unless interruption is explicit."""
    return {"interrupt_tasks": True} if interrupt_tasks else {}


def _log_safe(value: object) -> str:
    """Strip CR/LF so request-derived values cannot forge log entries."""
    return str(value).replace("\r", "").replace("\n", "")


# Marker file dropped into a plugin's install directory when it was
# installed from the AgentScope plugin market.  Remembers the scoped
# market id (e.g. ``@owner/name``) so update checks can match the
# installed plugin back to its market entry exactly instead of
# re-deriving identity from the free-form ``author`` field, which
# frequently differs from the market owner login (#8176).
_MARKET_MARKER_FILE = ".qwenpaw-market.json"

# ``{market}/plugins/{owner}/{name}/archive/zip/{ref}`` download URLs
# (the shape both ``buildMarketDownloadUrl`` and the update flow use).
_MARKET_ARCHIVE_URL_RE = re.compile(
    r"^/plugins/(?P<owner>[^/\s]+)/(?P<name>[^/\s]+)/archive/zip/[^/\s]+$",
)


def _market_id_from_source(source: str) -> Optional[str]:
    """Return the scoped market id for an official-market archive URL.

    Any other source (local path, third-party host, non-archive market
    path) returns ``None`` so provenance is only recorded when the
    plugin verifiably came from the official market.
    """
    value = str(source or "").strip()
    if not value.startswith(("http://", "https://")):
        return None
    parsed = urlsplit(value)
    market_host = urlsplit(_PLUGIN_MARKET_BASE_URL).hostname or ""
    if not market_host or (parsed.hostname or "") != market_host:
        return None
    match = _MARKET_ARCHIVE_URL_RE.match(parsed.path)
    if match is None:
        return None
    return f"@{match.group('owner')}/{match.group('name')}"


def _read_market_id(plugin_dir: Path) -> Optional[str]:
    """Read the recorded market id from a plugin's install directory."""
    try:
        payload = json.loads(
            (plugin_dir / _MARKET_MARKER_FILE).read_text(encoding="utf-8"),
        )
    except (OSError, ValueError, TypeError):
        return None
    market_id = payload.get("market_id") if isinstance(payload, dict) else None
    if isinstance(market_id, str) and market_id.strip():
        return market_id.strip()
    return None


async def _stamp_market_provenance(source_path: Path, source: str) -> None:
    """Record market provenance inside a freshly extracted plugin tree.

    Called before the loader copies the tree into the plugins directory,
    so the marker is carried into the install, replaced on update, and
    removed with the plugin on uninstall.  Non-market sources are left
    untouched.
    """
    market_id = _market_id_from_source(source)
    if market_id is None:
        return
    payload = json.dumps(
        {"schema_version": 1, "market_id": market_id},
        sort_keys=True,
    )

    def _write() -> None:
        (source_path / _MARKET_MARKER_FILE).write_text(
            payload,
            encoding="utf-8",
        )

    await asyncio.to_thread(_write)


class UnquiescentUnloadError(RuntimeError):
    """Unload / uninstall could not finish runtime or disk cleanup."""

    def __init__(self, plugin_id: str, report, *, loaded: bool) -> None:
        self.plugin_id = plugin_id
        self.report = report
        self.loaded = loaded
        super().__init__(
            unload_http_detail(plugin_id, report, loaded=loaded)["message"],
        )


def unload_http_detail(
    plugin_id: str,
    report,
    *,
    loaded: bool,
    kind: str = "Plugin",
    message: str | None = None,
) -> dict:
    """Structured 409 body shared by unload and DELETE uninstall."""
    return {
        "id": plugin_id,
        "loaded": loaded,
        "clean": bool(getattr(report, "clean", False)),
        "quiescent": bool(getattr(report, "quiescent", False)),
        "needs_restart": bool(getattr(report, "needs_restart", True)),
        "errors": list(getattr(report, "errors", None) or []),
        "message": message
        or (
            f"{kind} '{plugin_id}' cleanup is incomplete."
            if not getattr(report, "clean", False)
            and getattr(report, "quiescent", False)
            else f"{kind} '{plugin_id}' did not go quiescent."
        ),
    }


def memory_in_use_detail(
    plugin_id: str,
    exc: BaseException,
    *,
    loaded: bool,
    kind: str = "Plugin",
) -> dict:
    """Structured 409 when a memory backend still holds the plugin."""
    return {
        "id": plugin_id,
        "loaded": loaded,
        "clean": False,
        "quiescent": False,
        "needs_restart": True,
        "errors": [str(exc)],
        "message": f"{kind} '{plugin_id}': {exc}",
    }


# ── Helpers ──────────────────────────────────────────────────────────────


def _list_plugins_from_disk() -> list[dict]:
    """List installed plugins, including those that could not be loaded."""
    from ...config.utils import get_plugins_dir
    from ...plugins.architecture import PluginManifest

    plugins_dir: Path = get_plugins_dir()
    if not plugins_dir.exists():
        return []

    from ...plugins.loader import _is_disabled_plugin_dir

    result: list[dict] = []
    for item in sorted(plugins_dir.iterdir()):
        if not item.is_dir():
            continue
        if _is_disabled_plugin_dir(item):
            continue
        manifest_path = item / "plugin.json"
        if not manifest_path.exists():
            continue
        try:
            with open(manifest_path, encoding="utf-8") as f:
                manifest = PluginManifest.from_dict(json.load(f))
        except Exception as exc:
            logger.warning("Failed to read %s: %s", manifest_path, exc)
            continue

        from ...plugins.settings import is_plugin_enabled

        raw = _plugin_config_row(manifest.id)
        result.append(
            {
                "id": manifest.id,
                "name": manifest.name,
                "version": manifest.version,
                "description": manifest.description,
                "author": manifest.author,
                "enabled": is_plugin_enabled(raw),
                "loaded": False,
                "plugin_type": manifest.plugin_type,
                "frontend_entry": manifest.entry.frontend,
                "sdk_harnesses": "harnesses"
                in (manifest.sdk or {}).get("capabilities", []),
                "market_id": _read_market_id(item),
                "installation_origin": read_plugin_origin(
                    plugins_dir,
                    manifest.id,
                ),
            },
        )
    return result


def _plugin_config_row(plugin_id: str) -> dict:
    from ...config.utils import load_config

    return dict((load_config().plugins or {}).get(plugin_id) or {})


async def _load_plugin_with_optional_force_reinstall(
    loader,
    request: Request,
    source_path: Path,
    *,
    force: bool,
    interrupt_tasks: bool = False,
    reload_agents: bool = True,
    pawport_owner: dict | None = None,
    recover_incomplete: bool = False,
    installation_source: str = "",
):
    """Load a plugin, optionally unloading first under one lifecycle lock.

    Force-reinstall is handled inside
    :meth:`PluginLoader.load_plugin_from_path` so this router never reads
    ``plugin.json`` from a user-supplied path (CodeQL path-injection).

    The full install transaction — unload (if force), load, and activate —
    runs under one
    :meth:`PluginLoader.plugin_lifecycle` critical section.

    Dropped tools are removed at the activate commit point from the
    provision inventory, not from ``plugin.json`` meta.
    """
    from ...config.utils import get_plugins_dir

    del request, reload_agents

    def _before_force_unload(plugin_id: str) -> None:
        logger.info(
            "Force-reinstall: unloading '%s' before re-installing",
            plugin_id,
        )
        del plugin_id

    from ...plugins.dependency_upgrade import install_with_upgrade

    record = await install_with_upgrade(
        loader,
        source_path=source_path,
        install_dir=get_plugins_dir(),
        force=force,
        **_interrupt_options(interrupt_tasks),
        before_force_unload=_before_force_unload if force else None,
        pawport_owner=pawport_owner,
        recover_incomplete=recover_incomplete,
        installation_source=installation_source,
    )

    from ..mcp.feature_gate import reconcile_mcp_features

    await reconcile_mcp_features(loader, record.manifest.id, record=record)
    return record


def _extract_plugin_zip_bytes(content: bytes, temp_dir: Path) -> Path:
    """Write ZIP bytes, safely extract, return plugin dir (sync I/O)."""
    zip_path = temp_dir / "plugin.zip"
    zip_path.write_bytes(content)
    with zipfile.ZipFile(zip_path, "r") as zf:
        safe_extract_zip(zf, temp_dir)
    zip_path.unlink(missing_ok=True)
    return find_plugin_root(temp_dir)


def _extract_downloaded_plugin_zip(zip_path: Path, temp_dir: Path) -> Path:
    """Safely extract an on-disk ZIP and return the plugin dir (sync I/O)."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        safe_extract_zip(zf, temp_dir)
    zip_path.unlink(missing_ok=True)
    return find_plugin_root(temp_dir)


# ── Routes ───────────────────────────────────────────────────────────────


@router.get(
    "",
    summary="List installed plugins",
    description="Return installed plugins with their runtime state.",
)
async def list_plugins(request: Request):
    """Keep failed installations visible and removable in the installed UI."""
    loader = getattr(request.app.state, "plugin_loader", None)
    result = {
        item["id"]: item
        for item in await asyncio.to_thread(_list_plugins_from_disk)
    }
    if loader is None:
        return list(result.values())

    from ...plugins.settings import is_plugin_enabled

    for plugin_id, record in loader.get_all_loaded_plugins().items():
        manifest = record.manifest
        raw = _plugin_config_row(plugin_id)
        result[manifest.id] = {
            "id": manifest.id,
            "name": manifest.name,
            "version": manifest.version,
            "description": manifest.description,
            "author": manifest.author,
            "enabled": is_plugin_enabled(raw),
            "loaded": True,
            "status": getattr(record, "status", "active"),
            "diagnostics": list(record.diagnostics or []),
            "plugin_type": manifest.plugin_type,
            "frontend_entry": manifest.entry.frontend,
            "market_id": _read_market_id(record.source_path),
            "installation_origin": await run_sync_io(
                read_plugin_origin,
                record.source_path.parent,
                manifest.id,
            ),
        }

    return list(result.values())


@router.get(
    "/catalog",
    summary="Official plugin catalog",
    description=(
        "Proxy the download CDN plugin manifest for in-app browsing. "
        "Marks plugins already installed under the working directory."
    ),
)
async def get_plugin_catalog():
    """Return official plugins from OSS metadata (server-side fetch)."""
    from ...plugins.download_catalog import fetch_plugin_catalog_async

    return await fetch_plugin_catalog_async()


class InstallPluginRequest(BaseModel):
    """Request body for installing a plugin from a path or URL."""

    source: str
    force: bool = False
    interrupt_tasks: bool = False
    operation_id: Optional[str] = None


_MAX_CORRELATED_OPERATIONS = 256


def _install_operation_store(app) -> OrderedDict[str, dict[str, Any]]:
    store = getattr(app.state, f"_plugin_install_operations", None)
    if store is None:
        store = OrderedDict()
        app.state._plugin_install_operations = store
    return store


def _trim_operation_store(store: OrderedDict[str, dict[str, Any]]) -> None:
    while len(store) > _MAX_CORRELATED_OPERATIONS:
        for key, entry in store.items():
            if entry[f"status"] != f"running":
                del store[key]
                break
        else:
            return


async def _build_install_payload(
    record: Any,
    *,
    operation_id: str,
) -> dict[str, Any]:
    diagnostics = list(record.diagnostics or [])
    return {
        **({f"operation_id": operation_id} if operation_id else {}),
        f"id": record.manifest.id,
        f"name": record.manifest.name,
        f"version": record.manifest.version,
        f"effective_version": record.manifest.version,
        f"installation_origin": await run_sync_io(
            read_plugin_origin,
            record.source_path.parent,
            record.manifest.id,
        ),
        f"description": record.manifest.description,
        f"author": record.manifest.author,
        f"loaded": record.status == f"active",
        f"status": record.status,
        f"enabled": record.enabled,
        f"committed": record.status != f"failed",
        f"rolled_back": False,
        f"needs_restart": getattr(record, f"needs_restart", False),
        f"activation_failed": getattr(record, f"activation_failed", False),
        f"diagnostics": diagnostics,
        f"message": (
            f"Plugin '{record.manifest.name}' installation: {record.status}."
        ),
    }


async def _run_correlated_install(
    app: Any,
    operation_id: str | None,
    runner,
    *,
    fingerprint: tuple,
) -> dict[str, Any]:
    """Attach duplicate requests with the same operation_id to one install."""
    op_id = (operation_id or f"").strip()

    async def _execute() -> dict[str, Any]:
        try:
            record = await runner()
            return await _build_install_payload(record, operation_id=op_id)
        except HTTPException:
            raise
        except (DependencyUpgradeRequired, SharedDependencyError) as exc:
            raise dependency_http_error(exc) from exc
        except PluginBusyError as exc:
            raise HTTPException(status_code=409, detail=exc.detail) from exc
        except (ValueError, MarketProviderBusyError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (PluginReloadError, SDKRestartRequiredError) as exc:
            reload_error = (
                exc if isinstance(exc, PluginReloadError) else exc.__cause__
            )
            if not isinstance(reload_error, PluginReloadError):
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            report = reload_error.report
            detail = {
                f"code": f"PLUGIN_RELOAD_FAILED",
                **({f"operation_id": op_id} if op_id else {}),
                f"id": report.plugin_id,
                f"status": f"failed",
                f"message": str(exc),
                f"committed": False,
                f"rolled_back": report.rolled_back,
                f"needs_restart": report.needs_restart,
                f"effective_version": reload_error.effective_version,
                f"diagnostics": report.errors,
            }
            raise HTTPException(status_code=400, detail=detail) from exc
        except (FileNotFoundError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception(f"Plugin install failed")
            detail = f"Plugin installation failed: {exc}"
            raise HTTPException(status_code=500, detail=detail) from exc

    if not op_id:
        return await run_async_to_completion(_execute())

    store = _install_operation_store(app)
    existing = store.get(op_id)
    if existing is not None:
        if existing[f"fingerprint"] != fingerprint:
            raise HTTPException(
                status_code=409,
                detail=f"Operation ID already used for a different install",
            )
        task = existing.get(f"task")
        if task is not None:
            return await asyncio.shield(task)
        if existing.get(f"status") == f"succeeded":
            return dict(existing[f"result"])
        raise HTTPException(
            status_code=existing.get(f"http_status") or 500,
            detail=existing.get(f"error") or f"Plugin installation failed",
        )

    entry: dict[str, Any] = {
        f"operation_id": op_id,
        f"status": f"running",
        f"fingerprint": fingerprint,
        f"http_status": None,
        f"result": None,
        f"error": None,
    }
    store[op_id] = entry

    task = asyncio.create_task(_execute())

    def finished(done: asyncio.Task[Any]) -> None:
        # A failed task retains its traceback, including the uploaded ZIP.
        entry.pop(f"task")
        try:
            payload = done.result()
        except asyncio.CancelledError:
            entry.update(status=f"failed", error=f"Installation cancelled")
        except HTTPException as error:
            entry.update(
                status=f"failed",
                http_status=error.status_code,
                error=error.detail,
            )
        else:
            entry.update(status=f"succeeded", http_status=200, result=payload)
        _trim_operation_store(store)

    task.add_done_callback(finished)
    entry[f"task"] = task
    _trim_operation_store(store)
    return await asyncio.shield(task)


@router.get(
    "/operations/{operation_id}",
    summary="Query correlated plugin install operation status",
)
async def get_plugin_operation(operation_id: str, request: Request):
    """Return status and outcome of a recent in-memory install operation."""
    store = _install_operation_store(request.app)
    operation_id = operation_id.strip()
    entry = store.get(operation_id)
    if entry is None:
        return {
            f"operation_id": operation_id,
            f"status": f"unknown",
            f"http_status": None,
            f"result": None,
            f"error": None,
        }
    return {
        f"operation_id": entry[f"operation_id"],
        f"status": entry[f"status"],
        f"http_status": entry[f"http_status"],
        f"result": entry[f"result"],
        f"error": entry[f"error"],
    }


async def install_plugin_source(
    source: str,
    *,
    app,
    force: bool = False,
    interrupt_tasks: bool = False,
    reload_agents: bool = True,
    pawport_owner: dict | None = None,
    recover_incomplete: bool = False,
):
    """Install through the native plugin lifecycle used by the HTTP route."""
    request = SimpleNamespace(app=app)
    loader = getattr(app.state, "plugin_loader", None)
    if loader is None:
        raise RuntimeError("Plugin loader is not ready yet.")

    normalized = str(source or "").strip()
    temp_dir: Optional[Path] = None
    if normalized == "bundled:qwenpaw-mcp":
        from ...plugins.optional_mcp import (
            get_optional_mcp_plugin_dir,
            read_mcp_manifest,
        )

        source_path = await run_sync_io(get_optional_mcp_plugin_dir)
        await run_sync_io(read_mcp_manifest, source_path)
        return await _load_plugin_with_optional_force_reinstall(
            loader,
            request,
            source_path,
            force=force,
            **_interrupt_options(interrupt_tasks),
            reload_agents=reload_agents,
            pawport_owner=pawport_owner,
            recover_incomplete=recover_incomplete,
        )
    if normalized.startswith("bundled:"):
        from ...plugins.official_channels import async_bundled_channel_source

        async with async_bundled_channel_source(
            normalized.removeprefix("bundled:"),
            retain=loader.retains_preparation_source,
        ) as source_path:
            return await _load_plugin_with_optional_force_reinstall(
                loader,
                request,
                source_path,
                force=force,
                reload_agents=reload_agents,
            )
    try:
        if normalized.startswith(("http://", "https://")):
            temp_dir = Path(await asyncio.to_thread(tempfile.mkdtemp))
            zip_path = temp_dir / "plugin.zip"
            logger.info("Downloading plugin from %s", _log_safe(normalized))
            await _async_download(normalized, zip_path)
            source_path = await asyncio.to_thread(
                _extract_downloaded_plugin_zip,
                zip_path,
                temp_dir,
            )
        else:
            source_path = await asyncio.to_thread(Path(normalized).resolve)
            if not await asyncio.to_thread(source_path.exists):
                raise FileNotFoundError(f"Path not found: {normalized}")
        await _stamp_market_provenance(source_path, normalized)
        return await _load_plugin_with_optional_force_reinstall(
            loader,
            request,
            source_path,
            force=force,
            installation_source=(
                normalized
                if normalized.startswith(("http://", "https://"))
                else ""
            ),
            **_interrupt_options(interrupt_tasks),
            reload_agents=reload_agents,
            pawport_owner=pawport_owner,
            recover_incomplete=recover_incomplete,
        )
    finally:
        if temp_dir is not None:
            await loader.cleanup_preparation_source(temp_dir)


async def uninstall_plugin_source(
    plugin_id: str,
    *,
    app,
    reload_agents: bool = True,
    interrupt_tasks: bool = False,
) -> None:
    """Uninstall through the native plugin lifecycle.

    ``reload_agents`` is kept for callers (e.g. portability). Uninstall
    must not rebuild agents; live workspaces are updated by revoke.
    """
    del reload_agents
    loader = getattr(app.state, "plugin_loader", None)
    if loader is None:
        raise RuntimeError("Plugin loader is not ready yet.")
    async with loader.plugin_lifecycle(plugin_id):
        from ...plugins.lifecycle import UnloadMode

        report = await loader.lifecycle.unload(
            plugin_id,
            UnloadMode.UNINSTALL,
            delete_files=True,
            **_interrupt_options(interrupt_tasks),
        )
        still_loaded = loader.get_loaded_plugin(plugin_id) is not None
        if not report.clean or not report.quiescent or still_loaded:
            raise UnquiescentUnloadError(
                plugin_id,
                report,
                loaded=still_loaded,
            )


@router.post(
    "/install",
    summary="Install plugin from path or URL",
    description=(
        "Install a plugin at runtime from a local directory path or a "
        "remote ZIP URL.  The plugin is loaded immediately — no restart "
        "required."
    ),
)
async def install_plugin(
    body: InstallPluginRequest,
    request: Request,
):
    """Install and hot-load a plugin from a local path or HTTP(S) URL.

    On success the plugin is immediately available; all agents are
    reloaded in the background so that newly registered tools can be
    used without a server restart.
    """
    if getattr(request.app.state, "plugin_loader", None) is None:
        raise HTTPException(
            status_code=503,
            detail="Plugin loader is not ready yet. Try again shortly.",
        )

    return await _run_correlated_install(
        request.app,
        body.operation_id,
        lambda: install_plugin_source(
            body.source,
            app=request.app,
            force=body.force,
            **_interrupt_options(body.interrupt_tasks),
        ),
        fingerprint=(body.source.strip(), body.force, body.interrupt_tasks),
    )


@router.post(
    "/upload",
    summary="Install plugin from ZIP upload",
    description=(
        "Upload a plugin ZIP file and install it at runtime.  The "
        "plugin is loaded immediately — no restart required.  Pass "
        "``force=true`` as a query parameter to reinstall an already-"
        "loaded plugin."
    ),
)
async def upload_plugin(
    request: Request,
    file: UploadFile = File(..., description="Plugin ZIP archive"),
    force: bool = False,
    interrupt_tasks: bool = False,
    operation_id: Optional[str] = None,
):
    """Install and hot-load a plugin from an uploaded ZIP file."""
    loader = getattr(request.app.state, "plugin_loader", None)
    if loader is None:
        raise HTTPException(
            status_code=503,
            detail="Plugin loader is not ready yet. Try again shortly.",
        )

    if not file.filename or not file.filename.endswith(".zip"):
        raise HTTPException(
            status_code=400,
            detail="Only .zip archives are accepted.",
        )

    content = await file.read()

    async def _run_upload():
        temp_dir = Path(await asyncio.to_thread(tempfile.mkdtemp))
        try:
            source_path = await asyncio.to_thread(
                _extract_plugin_zip_bytes,
                content,
                temp_dir,
            )
            return await _load_plugin_with_optional_force_reinstall(
                loader,
                request,
                source_path,
                force=force,
                **_interrupt_options(interrupt_tasks),
            )
        finally:
            await loader.cleanup_preparation_source(temp_dir)

    return await _run_correlated_install(
        request.app,
        operation_id,
        _run_upload,
        fingerprint=(
            hashlib.sha256(content).digest() if operation_id else None,
            force,
            interrupt_tasks,
        ),
    )


@router.delete(
    "/{plugin_id}",
    summary="Uninstall a plugin",
    description=(
        "Unload and permanently delete a plugin, including plugins "
        "that are not currently loaded (disabled or FAILED)."
    ),
)
async def uninstall_plugin(
    plugin_id: str,
    request: Request,
    interrupt_tasks: bool = False,
):
    """Unload and delete a plugin by ID."""
    loader = getattr(request.app.state, "plugin_loader", None)
    if loader is None:
        raise HTTPException(
            status_code=503,
            detail="Plugin loader is not ready yet.",
        )

    try:
        await uninstall_plugin_source(
            plugin_id,
            app=request.app,
            **_interrupt_options(interrupt_tasks),
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PluginBusyError as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    except MarketProviderBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except UnquiescentUnloadError as exc:
        raise HTTPException(
            status_code=409,
            detail=unload_http_detail(
                exc.plugin_id,
                exc.report,
                loaded=exc.loaded,
            ),
        ) from exc
    except MemoryBackendInUseError as exc:
        still_loaded = loader.get_loaded_plugin(plugin_id) is not None
        raise HTTPException(
            status_code=409,
            detail=memory_in_use_detail(
                plugin_id,
                exc,
                loaded=still_loaded,
            ),
        ) from exc
    except Exception as exc:
        logger.error(
            f"Plugin uninstall failed for '{_log_safe(plugin_id)}': {exc}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail=f"Plugin uninstallation failed: {exc}",
        ) from exc

    return {
        "id": plugin_id,
        "message": f"Plugin '{plugin_id}' uninstalled successfully.",
    }


@router.post(
    "/{plugin_id}/unload",
    summary="Unload a plugin without deleting user data",
    description=(
        "Remove the plugin from the process (mode=unload). "
        "agent.json and config.plugins are left unchanged."
    ),
)
async def unload_plugin_keep_config(
    plugin_id: str,
    request: Request,
    interrupt_tasks: bool = False,
):
    """Callable entry for ``unload(mode=unload)``."""
    loader = getattr(request.app.state, "plugin_loader", None)
    if loader is None:
        raise HTTPException(
            status_code=503,
            detail="Plugin loader is not ready yet.",
        )
    from ...plugins.lifecycle import UnloadMode

    try:
        async with loader.plugin_lifecycle(plugin_id):
            report = await loader.lifecycle.unload(
                plugin_id,
                UnloadMode.UNLOAD,
                delete_files=False,
                **_interrupt_options(interrupt_tasks),
            )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PluginBusyError as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    except MemoryBackendInUseError as exc:
        still_loaded = loader.get_loaded_plugin(plugin_id) is not None
        raise HTTPException(
            status_code=409,
            detail=memory_in_use_detail(
                plugin_id,
                exc,
                loaded=still_loaded,
            ),
        ) from exc
    still_loaded = loader.get_loaded_plugin(plugin_id) is not None
    payload = unload_http_detail(
        plugin_id,
        report,
        loaded=still_loaded,
    )
    if not report.quiescent or still_loaded:
        raise HTTPException(status_code=409, detail=payload)
    return {
        **payload,
        "message": f"Plugin '{plugin_id}' unloaded.",
    }


@router.post(
    "/{plugin_id}/repair-dependencies",
    summary="Repair plugin dependencies",
    description=(
        "Explicitly install missing plugin dependencies, then load. "
        "Shared dependency replacements require review and controlled apply; "
        "loaded code may require a backend restart."
    ),
)
async def repair_plugin_dependencies(plugin_id: str, request: Request):
    """User-triggered dependency repair (boot never installs)."""
    loader = getattr(request.app.state, "plugin_loader", None)
    if loader is None:
        raise HTTPException(
            status_code=503,
            detail="Plugin loader is not ready yet.",
        )
    try:
        record = await loader.repair_dependencies(plugin_id)
        from ..mcp.feature_gate import reconcile_mcp_features

        await reconcile_mcp_features(loader, plugin_id, record=record)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (DependencyUpgradeRequired, SharedDependencyError) as exc:
        raise dependency_http_error(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        logger.error(
            "Repair dependencies failed for '%s': %s",
            _log_safe(plugin_id),
            exc,
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail=f"Repair failed: {exc}",
        ) from exc
    return {
        "id": plugin_id,
        "status": record.status,
        "enabled": record.enabled,
        "diagnostics": list(record.diagnostics or []),
        "message": (
            f"Plugin '{plugin_id}' repaired."
            if record.status != "failed"
            else f"Plugin '{plugin_id}' still failed."
        ),
    }


@router.get(
    "/{plugin_id}/status",
    summary="Get plugin status",
    description="Return the runtime status of a single plugin.",
)
async def get_plugin_status(plugin_id: str, request: Request):
    """Return the runtime status of a plugin."""
    loader = getattr(request.app.state, "plugin_loader", None)

    from ...plugins.settings import is_plugin_enabled

    raw = _plugin_config_row(plugin_id)
    enabled = is_plugin_enabled(raw)
    if loader is not None:
        record = loader.get_loaded_plugin(plugin_id)
        if record is not None:
            return {
                "id": plugin_id,
                "loaded": True,
                "enabled": enabled,
                "status": getattr(record, "status", "active"),
                "diagnostics": list(record.diagnostics or []),
                "version": record.manifest.version,
            }

    # Check disk even if loader is not ready or plugin is not loaded
    from ...config.utils import get_plugins_dir

    plugin_dir = get_plugins_dir() / plugin_id
    if plugin_dir.is_dir() and (plugin_dir / "plugin.json").exists():
        return {
            "id": plugin_id,
            "loaded": False,
            "enabled": enabled,
        }

    raise HTTPException(
        status_code=404,
        detail=f"Plugin '{plugin_id}' not found.",
    )


@router.get(
    "/{plugin_id}",
    summary="Get a plugin",
    description="Return one plugin's runtime status, or 404 if missing.",
)
async def get_plugin(plugin_id: str, request: Request):
    """Return one plugin. Missing ids are 404, never 405."""
    return await get_plugin_status(plugin_id, request)


class UpdatePluginConfigRequest(BaseModel):
    """Replace the plugin-facing config without reimporting the module."""

    config: dict
    confirm_legacy: bool = False
    interrupt_tasks: bool = False


class SetPluginEnabledRequest(BaseModel):
    """Enable or disable a plugin via ``config.plugins.<id>.enabled``."""

    enabled: bool
    interrupt_tasks: bool = False


@router.put(
    "/{plugin_id}/config",
    summary="Update plugin configuration",
    description=(
        "Rebuild the plugin's runtime contributions from a new config "
        "without reimporting the module. Legacy uninstall hooks require "
        "``confirm_legacy=true``."
    ),
)
async def update_plugin_config(
    plugin_id: str,
    body: UpdatePluginConfigRequest,
    request: Request,
):
    """Apply a new plugin config, rolling back on a half-finished register."""
    loader = getattr(request.app.state, "plugin_loader", None)
    if loader is None:
        raise HTTPException(
            status_code=503,
            detail="Plugin loader is not ready yet.",
        )
    try:
        report = await loader.lifecycle.update_config(
            plugin_id,
            body.config,
            confirm_legacy=body.confirm_legacy,
            **_interrupt_options(body.interrupt_tasks),
        )
    except PluginBusyError as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    if report.requires_confirmation:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "legacy_uninstall_hook",
                "message": (
                    report.errors[0]
                    if report.errors
                    else "legacy uninstall hook requires confirmation"
                ),
                "legacy_hooks": report.legacy_hooks,
                "requires_confirmation": True,
            },
        )
    if not report.ok:
        if report.needs_restart or report.conflict:
            status = 409
        elif report.unchanged:
            status = 404
        else:
            status = 400
        raise HTTPException(
            status_code=status,
            detail={
                "message": (
                    report.errors[0]
                    if report.errors
                    else "config update failed"
                ),
                "errors": report.errors,
                "unchanged": report.unchanged,
                "needs_restart": report.needs_restart,
                "quiescent": report.quiescent,
            },
        )
    from ..mcp.feature_gate import reconcile_mcp_features

    await reconcile_mcp_features(loader, plugin_id)
    return {
        "id": plugin_id,
        "ok": True,
        "message": f"Plugin '{plugin_id}' config updated.",
    }


@router.post(
    "/{plugin_id}/enabled",
    summary="Enable or disable a plugin",
    description=(
        "Persist ``enabled`` in config.plugins. Disabling unloads the "
        "instance without deleting files; enabling loads it from disk."
    ),
)
async def set_plugin_enabled(
    plugin_id: str,
    body: SetPluginEnabledRequest,
    request: Request,
):
    """Toggle whether a plugin is loaded on this host."""
    loader = getattr(request.app.state, "plugin_loader", None)
    if loader is None:
        raise HTTPException(
            status_code=503,
            detail="Plugin loader is not ready yet.",
        )
    from ...config.utils import get_plugins_dir

    plugin_dir = get_plugins_dir() / plugin_id
    if not (plugin_dir / "plugin.json").is_file():
        if loader.get_loaded_plugin(plugin_id) is None:
            raise HTTPException(
                status_code=404,
                detail=f"Plugin '{plugin_id}' not found.",
            )
    try:
        if not body.enabled:
            result = await loader.lifecycle.set_enabled(
                plugin_id,
                False,
                **_interrupt_options(body.interrupt_tasks),
            )
            clean = getattr(result, "clean", True)
            quiescent = getattr(result, "quiescent", True)
            needs_restart = getattr(result, "needs_restart", False)
            still_loaded = loader.get_loaded_plugin(plugin_id) is not None
            payload = {
                "id": plugin_id,
                "enabled": False,
                "loaded": still_loaded,
                "clean": clean,
                "quiescent": quiescent,
                "needs_restart": needs_restart,
                "errors": list(getattr(result, "errors", []) or []),
            }
            if not quiescent or still_loaded:
                from ...plugins.settings import is_plugin_enabled

                raise HTTPException(
                    status_code=409,
                    detail={
                        **payload,
                        "enabled": is_plugin_enabled(
                            _plugin_config_row(plugin_id),
                        ),
                        "message": (
                            f"Plugin '{plugin_id}' did not go quiescent."
                        ),
                    },
                )
            return {
                **payload,
                "message": f"Plugin '{plugin_id}' disabled.",
            }
        record = await loader.lifecycle.set_enabled(plugin_id, True)
        from ..mcp.feature_gate import reconcile_mcp_features

        await reconcile_mcp_features(loader, plugin_id, record=record)
        return {
            "id": plugin_id,
            "enabled": bool(getattr(record, "enabled", False))
            and getattr(record, "status", None) == "active",
            "loaded": getattr(record, "status", None) == "active",
            "status": getattr(record, "status", "failed"),
            "diagnostics": list(
                getattr(record, "diagnostics", None)
                or getattr(record, "errors", []),
            ),
            "needs_restart": getattr(record, "needs_restart", False),
            "message": (
                f"Plugin '{plugin_id}' enable result: "
                f"{getattr(record, 'status', 'failed')}."
            ),
        }
    except HTTPException:
        raise
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PluginBusyError as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    except Exception as exc:
        logger.error(
            "Failed to set enabled=%s for plugin '%s': %s",
            _log_safe(body.enabled),
            _log_safe(plugin_id),
            _log_safe(exc),
        )
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update plugin enabled state: {exc}",
        ) from exc


@router.get(
    "/{plugin_id}/files/{file_path:path}",
    summary="Serve plugin static file",
    description="Serve a static file from a plugin's directory.",
)
async def serve_plugin_ui_file(
    plugin_id: str,
    file_path: str,
    request: Request,
):
    """Serve a static file that belongs to a plugin (JS / CSS / images).

    When the plugin loader is ready, the plugin's source path is taken
    from the in-memory record.  If the loader is not yet initialised,
    the file is resolved directly from the plugins directory on disk.

    A path-traversal guard ensures the resolved path stays inside the
    plugin's source directory.
    """
    loader = getattr(request.app.state, "plugin_loader", None)

    if loader is not None:
        record = loader.get_loaded_plugin(plugin_id)
        if record is None:
            raise HTTPException(
                404,
                f"Plugin '{plugin_id}' not found",
            )
        source_path: Path = record.source_path
    else:
        from ...config.utils import get_plugins_dir

        candidate = get_plugins_dir() / plugin_id
        if not candidate.is_dir() or not (candidate / "plugin.json").exists():
            raise HTTPException(
                404,
                f"Plugin '{plugin_id}' not found",
            )
        source_path = candidate

    from ...utils.io_utils import run_sync_io

    return await run_sync_io(_plugin_file_response, source_path, file_path)


def _plugin_file_response(source_path: Path, file_path: str):
    """Resolve/stat one static file without touching loader state."""
    full_path = (source_path / file_path).resolve()

    if not full_path.is_relative_to(source_path.resolve()):
        raise HTTPException(403, "Access denied")

    if not full_path.exists() or not full_path.is_file():
        raise HTTPException(404, f"File not found: {file_path}")

    content_type, _ = mimetypes.guess_type(str(full_path))

    if full_path.suffix in (".js", ".mjs"):
        content_type = "application/javascript"
    elif full_path.suffix == ".css":
        content_type = "text/css"

    # Content-hashed chunks are safe to cache long-term; entry files must
    # revalidate on every request or browsers keep serving stale bundles
    # after a plugin hot update.
    hashed_asset = re.search(r"-[A-Za-z0-9_]{8,}\.[a-z0-9]+$", full_path.name)
    cache_control = (
        "public, max-age=31536000, immutable" if hashed_asset else "no-cache"
    )
    headers = {"Cache-Control": cache_control}

    if content_type:
        return FileResponse(
            str(full_path),
            media_type=content_type,
            headers=headers,
        )

    return FileResponse(str(full_path), headers=headers)


# ── Plugin market proxy ───────────────────────────────────────────────────

_PLUGIN_MARKET_BASE_URL = "https://platform.agentscope.io"
_PLUGIN_MARKET_TIMEOUT = 15


@router.get(
    "/market/search",
    summary="Search plugins from AgentScope Platform",
)
async def search_market_plugins(
    page_number: int = 1,
    page_size: int = 20,
    search: Optional[str] = None,
    category: Optional[str] = None,
    sort_by: Optional[str] = None,
    is_featured: Optional[bool] = None,
    is_trending: Optional[bool] = None,
):
    """Proxy plugin search to AgentScope Platform to avoid CORS."""
    import httpx

    params: dict = {
        "page_number": page_number,
        "page_size": page_size,
    }
    if search:
        params["search"] = search
    if category:
        params["category"] = category
    if sort_by:
        params["sort_by"] = sort_by
    if is_featured is not None:
        params["is_featured"] = is_featured
    if is_trending is not None:
        params["is_trending"] = is_trending

    try:
        async with httpx.AsyncClient(
            timeout=_PLUGIN_MARKET_TIMEOUT,
        ) as client:
            resp = await client.get(
                f"{_PLUGIN_MARKET_BASE_URL}/openapi/v1/plugins",
                params=params,
            )
            resp.raise_for_status()
            return resp.json()
    except Exception as exc:
        logger.warning("Plugin market search failed: %s", exc)
        raise HTTPException(
            status_code=502,
            detail=f"Failed to fetch from plugin market: {exc}",
        ) from exc


# ── Internal async helpers ────────────────────────────────────────────────


_DOWNLOAD_TIMEOUT = 60  # seconds per socket operation; no total limit

_MAX_DOWNLOAD_BYTES = 500 * 1024 * 1024  # 500 MB safety cap


async def _async_download(url: str, dest: Path) -> None:
    """Download a URL to a file using a thread pool.

    Streams the response in chunks with a per-operation socket timeout.
    This does not impose a total download time limit.

    Args:
        url: HTTP(S) URL to download
        dest: Destination file path

    Raises:
        RuntimeError: If the download exceeds the size cap, times out,
            or fails with a network or HTTP protocol error.
    """

    def _download() -> None:
        with urllib.request.urlopen(
            url,
            timeout=_DOWNLOAD_TIMEOUT,
        ) as resp:
            total = 0
            with open(dest, "wb") as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > _MAX_DOWNLOAD_BYTES:
                        raise RuntimeError(
                            f"Download aborted: response exceeds "
                            f"{_MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB",
                        )
                    fh.write(chunk)

    try:
        await asyncio.to_thread(_download)
    except (
        urllib.error.URLError,
        TimeoutError,
        ConnectionError,
        ssl.SSLError,
        http.client.HTTPException,
    ) as exc:
        raise RuntimeError(f"Plugin download failed: {exc}") from exc
