# -*- coding: utf-8 -*-
"""Proxy-fetch official plugin catalog from the download CDN."""

from __future__ import annotations

import asyncio
import gzip
import http.client
import json
import logging
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion, Version

from .._version_compat import check_plugin_version_compat
from ..plugins.architecture import PluginManifest

logger = logging.getLogger(__name__)

PLUGIN_DOWNLOAD_CDN = "https://download.qwenpaw.agentscope.io"
_FETCH_TIMEOUT = 30


def _fetch_json(url: str) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        },
    )
    with urllib.request.urlopen(req, timeout=_FETCH_TIMEOUT) as resp:
        data = resp.read()
        if (
            resp.headers.get("Content-Encoding") == "gzip"
            or data[:2] == b"\x1f\x8b"
        ):
            data = gzip.decompress(data)
        return json.loads(data)


def _plugin_id_from_file_entry(entry: dict[str, Any]) -> str:
    explicit = entry.get("plugin_id")
    if explicit:
        return str(explicit)

    file_id = str(entry.get("id") or "")
    version = str(entry.get("version") or "")
    if not version:
        return file_id

    # Legacy index ids: ``{plugin_id}-{version}``
    suffix = f"-{version}"
    if file_id.endswith(suffix):
        return file_id[: -len(suffix)]

    # Legacy index ids with content-hash suffix:
    # ``{plugin_id}-{version}-{sha8}``
    marker = f"-{version}-"
    idx = file_id.rfind(marker)
    if idx > 0:
        tail = file_id[idx + len(marker) :]
        if len(tail) == 8 and all(
            c in "0123456789abcdef" for c in tail.lower()
        ):
            return file_id[:idx]

    return file_id


def _is_upgrade_available(
    installed_version: str,
    catalog_version: str,
) -> bool:
    """Return True when the catalog advertises a newer plugin release."""
    if not installed_version or not catalog_version:
        return False
    try:
        return Version(catalog_version) > Version(installed_version)
    except InvalidVersion:
        return installed_version != catalog_version


def _pick_en(value: Any) -> str:
    if isinstance(value, dict):
        return str(
            value.get("en-US")
            or value.get("en")
            or value.get("zh-CN")
            or value.get("zh")
            or "",
        )
    return str(value) if value is not None else ""


def _installed_plugin_ids() -> dict[str, str]:
    """Return ``{plugin_id: installed_version}`` from disk manifests."""
    from ..config.utils import get_plugins_dir
    from .loader import _is_disabled_plugin_dir

    plugins_dir = get_plugins_dir()
    if not plugins_dir.is_dir():
        return {}

    installed: dict[str, str] = {}
    for item in plugins_dir.iterdir():
        if not item.is_dir() or _is_disabled_plugin_dir(item):
            continue
        manifest_path = item / "plugin.json"
        if not manifest_path.is_file():
            continue
        try:
            with open(manifest_path, encoding="utf-8") as f:
                manifest = json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            logger.debug("Skip %s: %s", manifest_path, exc)
            continue
        plugin_id = str(manifest.get("id") or item.name)
        installed[plugin_id] = str(manifest.get("version") or "0.0.0")
    return installed


def _normalize_ver(raw: str) -> str:
    """Strip leading 'v' and surrounding whitespace from a version string."""
    s = raw.strip()
    if s.lower().startswith("v"):
        s = s[1:]
    return s


def _get_version_constraint(
    entry: dict[str, Any],
) -> dict[str, str] | None:
    """Extract a structured ``qwenpaw_version`` from a CDN index entry.

    Reuses the same normalization logic as
    ``scripts/pack/generate_plugin_metadata.get_version``:
      1. If ``qwenpaw_version`` dict exists, use directly.
      2. Otherwise synthesize from ``min_version`` / ``max_version``.

    Returns ``None`` when no version constraint is declared.
    """
    qwenpaw_version = entry.get("qwenpaw_version")
    if isinstance(qwenpaw_version, dict):
        return {
            k: _normalize_ver(str(v))
            for k, v in qwenpaw_version.items()
            if k in ("min", "max")
        }

    min_ver = _normalize_ver(str(entry.get("min_version") or ""))
    max_ver = _normalize_ver(str(entry.get("max_version") or ""))
    if not min_ver and not max_ver:
        return None

    result: dict[str, str] = {}
    if min_ver:
        result["min"] = min_ver
    if max_ver:
        result["max"] = max_ver
    return result


def _is_entry_compatible(entry: dict[str, Any]) -> bool:
    """Return True when a CDN index entry supports the running QwenPaw.

    Checks the structured ``qwenpaw_version`` field first, then falls
    back to ``min_version`` / ``max_version``.  Missing constraints
    are treated as compatible for backwards compat.
    """
    plugin_id = str(entry.get("plugin_id") or entry.get("id") or "")
    version = str(entry.get("version") or "0.0.0")

    version_constraint = _get_version_constraint(entry)
    if version_constraint is None:
        return True

    manifest_data: dict[str, Any] = {
        "id": plugin_id,
        "version": version,
        "qwenpaw_version": version_constraint,
    }

    try:
        manifest = PluginManifest.from_dict(manifest_data)
        compatible, _ = check_plugin_version_compat(manifest)
        return compatible
    except Exception as exc:
        logger.warning(
            "Plugin catalog: skipping %s due to manifest"
            " validation error: %s",
            plugin_id,
            exc,
        )
        return False


def _build_remote_plugin_catalog() -> dict[str, Any]:
    """Download main + plugins index from CDN and normalize for the console.

    Returns:
        Dict with ``updated_at`` and ``plugins`` list.  On CDN failure returns
        empty ``plugins`` and optional ``error`` message (HTTP 200 still).
    """
    base = PLUGIN_DOWNLOAD_CDN.rstrip("/")
    result: dict[str, Any] = {"updated_at": None, "plugins": [], "error": None}

    try:
        main_index = _fetch_json(f"{base}/metadata/index.json")
    except (
        urllib.error.URLError,
        json.JSONDecodeError,
        TimeoutError,
        OSError,
        http.client.HTTPException,
    ) as exc:
        logger.warning("Plugin catalog: main index fetch failed: %s", exc)
        result["error"] = "Failed to fetch plugin catalog index"
        return result

    products = main_index.get("products") or {}
    plugins_product = products.get("plugins")
    if not plugins_product:
        return result

    index_path = str(plugins_product.get("index_url") or "")
    if not index_path.startswith("/"):
        result["error"] = "Invalid plugins index_url in main metadata"
        return result

    try:
        plugins_index = _fetch_json(f"{base}{index_path}")
    except (
        urllib.error.URLError,
        json.JSONDecodeError,
        TimeoutError,
        OSError,
        http.client.HTTPException,
    ) as exc:
        logger.warning("Plugin catalog: plugins index fetch failed: %s", exc)
        result["error"] = "Failed to fetch plugins metadata"
        return result

    result["updated_at"] = plugins_index.get("updated_at")
    files = plugins_index.get("files") or {}
    installed = _installed_plugin_ids()

    plugins: list[dict[str, Any]] = []
    for _file_id, entry in files.items():
        if not isinstance(entry, dict):
            continue
        rel_url = str(entry.get("url") or "")
        if not rel_url.startswith("/"):
            continue
        if not _is_entry_compatible(entry):
            continue
        plugin_id = _plugin_id_from_file_entry(entry)
        catalog_version = str(entry.get("version") or "")
        installed_version = installed.get(plugin_id)
        # Build description_i18n dict from the raw entry
        raw_desc = entry.get("description")
        description_i18n: dict[str, str] = {}
        if isinstance(raw_desc, dict):
            description_i18n = {k: str(v) for k, v in raw_desc.items() if v}

        plugins.append(
            {
                "id": str(entry.get("id") or _file_id),
                "plugin_id": plugin_id,
                "name": _pick_en(entry.get("name")),
                "description": _pick_en(entry.get("description")),
                "description_i18n": description_i18n,
                "version": catalog_version,
                "author": str(entry.get("author") or ""),
                "kind": str(entry.get("platform") or ""),
                "size": str(entry.get("size") or ""),
                "sha256": str(entry.get("sha256") or ""),
                "install_url": f"{base}{rel_url}",
                "installed": plugin_id in installed,
                "installed_version": installed_version,
                "upgrade_available": _is_upgrade_available(
                    installed_version or "",
                    catalog_version,
                ),
            },
        )

    plugins.sort(key=lambda p: (p.get("kind") or "", p.get("name") or ""))
    result["plugins"] = plugins
    return result


def build_plugin_catalog() -> dict[str, Any]:
    """Combine CDN releases with bundled plugins available for reinstall."""
    from ..market.builtin import get_builtin_hub_plugins_dir
    from .optional_mcp import (
        PLUGIN_ID,
        BUNDLED_SOURCE,
        get_optional_mcp_plugin_dir,
        read_mcp_manifest,
    )
    from .sdk_version import validate_sdk
    from .errors import SDKCompatibilityError

    result = _build_remote_plugin_catalog()
    plugins = {
        (entry["plugin_id"], entry["version"]): entry
        for entry in result["plugins"]
    }
    installed = _installed_plugin_ids()
    bundled_dir = Path(__file__).resolve().parent / "bundled"
    manifests = list(
        bundled_dir.glob("*/*/plugin.json")
        if bundled_dir.is_dir()
        else get_builtin_hub_plugins_dir().glob("*/plugin.json"),
    )
    from .harness_migration import (
        BUNDLED_CODEX_SOURCE,
        bundled_codex_manifest,
    )
    from .local_model_legacy import bundled_local_source

    local_manifest = bundled_local_source() / "plugin.json"
    if local_manifest.is_file():
        manifests.append(local_manifest)
    mcp_manifest = get_optional_mcp_plugin_dir() / "plugin.json"
    if mcp_manifest.is_file():
        manifests.append(mcp_manifest)
    codex_manifest = bundled_codex_manifest()
    if codex_manifest:
        manifests.append(codex_manifest)
    for path in sorted(set(manifests)):
        if (
            path == bundled_dir / "optional/codex/plugin.json"
            and path != codex_manifest
        ):
            continue
        if path == mcp_manifest:
            try:
                manifest = read_mcp_manifest(path.parent)
                validate_sdk(manifest.sdk, PLUGIN_ID)
            except (OSError, ValueError, TypeError, SDKCompatibilityError):
                logger.warning("Optional MCP catalog metadata is unavailable")
                continue
        else:
            manifest = PluginManifest.from_dict(
                json.loads(path.read_text(encoding="utf-8")),
            )
            # MCP uses the validated optional payload entry above.
            # Local Whisper uses the published ZIP in the official catalog.
            if manifest.id in {PLUGIN_ID, "local-whisper"}:
                continue
        compatible, _ = check_plugin_version_compat(manifest)
        if not compatible:
            continue
        installed_version = installed.get(manifest.id)
        if path == codex_manifest:
            kind, source = "harness", BUNDLED_CODEX_SOURCE
        elif manifest.id == PLUGIN_ID:
            kind, source = "protocol", BUNDLED_SOURCE
        else:
            kind, source = manifest.plugin_type.value, str(
                path.parent.resolve()
            )
        plugins[(manifest.id, manifest.version)] = {
            "id": f"{manifest.id}-{manifest.version}",
            "plugin_id": manifest.id,
            "name": manifest.name,
            "description": manifest.description,
            "description_i18n": manifest.description_i18n,
            "version": manifest.version,
            "author": manifest.author,
            "kind": kind,
            "size": "",
            "sha256": "",
            "install_url": source,
            "installed": manifest.id in installed,
            "installed_version": installed_version,
            "upgrade_available": _is_upgrade_available(
                installed_version or "",
                manifest.version,
            ),
        }
    result["plugins"] = sorted(
        plugins.values(),
        key=lambda entry: (entry.get("kind") or "", entry.get("name") or ""),
    )
    return result


async def fetch_plugin_catalog_async() -> dict[str, Any]:
    """Async wrapper around :func:`build_plugin_catalog`."""
    return await asyncio.to_thread(build_plugin_catalog)
