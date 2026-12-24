# -*- coding: utf-8 -*-
"""Offline preparation for saved Harness plugins and their bundled upgrades."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
import tempfile
import zipfile

from packaging.version import Version

from ..constant import CONFIG_FILE, PLUGINS_DIR, WORKING_DIR
from ..installation_origin import read_plugin_origin
from ..utils.io_utils import run_sync_io
from .dependency_gate import SharedDependencyError
from .install_receipts import INSTALL_COMMIT
from .loader import PluginLoader
from .settings import is_plugin_enabled, read_plugin_intent

_LEGACY_PLUGINS = {
    "codex": "qwenpaw-harness-codex",
    "qoder": "qwenpaw-harness-qoder",
}
_CODEX_ID = _LEGACY_PLUGINS["codex"]
BUNDLED_CODEX_SOURCE = f"bundled:{_CODEX_ID}"
_CODEX_FRONTEND = "frontend/dist/index.js"
_CODEX_FILES = (
    "__init__.py",
    "adapter.py",
    "app_server.py",
    "discovery.py",
    "io_helpers.py",
    "main.py",
    "plugin.json",
    "projection.py",
    "requirements.txt",
    _CODEX_FRONTEND,
    "README.md",
)
# Every file of the published qwenpaw-harness-codex-1.0.1.zip, whose sha256
# is d494e457dfc93b45338321786924fe8a24011411461230851863a37e21f7f58d.
_CODEX_1_0_1_HASH = (
    "390f33d08f7eb2d94cdd850884aad2c20a85f7a412978e2c93f10b62e8a3c7ed"
)
_CODEX_BUNDLE = Path(__file__).resolve().parent / "bundled/optional/codex"


def _matches_old_codex(installed: Path) -> bool:
    """Recognize an unmodified release. Anything else belongs to the user."""
    if installed.is_symlink() or read_plugin_intent(
        _CODEX_ID,
        plugins_dir=installed.parent,
    ):
        return False
    files = set()
    try:
        for path in installed.rglob("*"):
            if path.is_symlink():
                return False
            if path.is_dir():
                continue
            if not path.is_file():
                return False
            name = path.relative_to(installed).as_posix()
            if name == INSTALL_COMMIT or (
                path.parent.name == "__pycache__" and path.suffix == ".pyc"
            ):
                continue
            files.add(name)
        if files != set(_CODEX_FILES):
            return False
        digest = hashlib.sha256()
        for name in _CODEX_FILES:
            data = (installed / name).read_bytes().replace(b"\r\n", b"\n")
            digest.update(
                name.encode() + b"\0" + hashlib.sha256(data).digest()
            )
    except OSError:
        return False
    return digest.hexdigest() == _CODEX_1_0_1_HASH


def _codex_package() -> Path:
    if _CODEX_BUNDLE.is_dir():
        return _CODEX_BUNDLE
    src = Path(__file__).resolve().parents[2]
    if src.name != "src" or not (src.parent / "pyproject.toml").is_file():
        raise FileNotFoundError("Missing bundled Codex Harness")
    return src.parent / "plugins/harness/codex"


def needs_codex_cli():
    """Plan the fallback only during explicit install, update or repair."""
    from ..config.utils import load_config

    settings = load_config().plugins.get(_CODEX_ID) or {}
    defaults = settings.get("harness_defaults") or {}
    binary = (defaults.get("codex") or {}).get("binary")
    # A pinned path must be fixed by the user if it no longer exists.
    if any(
        str(value or "").strip() not in {"", "codex"}
        for value in (binary, os.environ.get("CODEX_BINARY"))
    ):
        return False

    # Use only the host's own resolver, never code from an incoming archive
    # or the user's plugin directory. No plugin registration or CLI launch.
    path = _codex_package() / "discovery.py"
    spec = importlib.util.spec_from_file_location("_codex_discovery", path)
    discovery = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(discovery)
    return discovery.find_standalone_codex() is None


def bundled_codex_manifest() -> Path | None:
    """Only advertise a complete build, including the settings UI."""
    try:
        plugin = _codex_package()
    except FileNotFoundError:
        return None
    if all((plugin / name).is_file() for name in _CODEX_FILES):
        return plugin / "plugin.json"
    return None


def stage_bundled_codex(destination: Path) -> None:
    """Install the same explicit payload from a source checkout or wheel."""
    plugin = _codex_package()
    for name in _CODEX_FILES:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(plugin / name, target)


@asynccontextmanager
async def _bundled_codex_source():
    if _CODEX_BUNDLE.is_dir():
        yield _CODEX_BUNDLE
        return
    with tempfile.TemporaryDirectory(prefix="qwenpaw-codex-upgrade-") as stage:
        await run_sync_io(stage_bundled_codex, Path(stage))
        yield Path(stage)


async def upgrade_installed_codex(loader, settings) -> bool:
    """Replace the official old plugin offline before general plugin loading."""
    if not is_plugin_enabled(settings):
        return False
    async with loader.plugin_lifecycle(_CODEX_ID):
        await loader._retry_plugin_recovery_unlocked(
            _CODEX_ID,
            require_clean=True,
        )
    installed = await run_sync_io(loader.find_installed_plugin_dir, _CODEX_ID)
    if installed is None or not await run_sync_io(
        _matches_old_codex,
        installed,
    ):
        return False
    async with _bundled_codex_source() as source:
        _, manifest = await run_sync_io(loader.read_source_manifest, source)
        if (
            manifest.id != _CODEX_ID
            or Version(manifest.version) < Version("1.1.2")
            or not await run_sync_io((source / _CODEX_FRONTEND).is_file)
        ):
            raise ValueError("Invalid bundled Codex upgrade package.")
        origin = await run_sync_io(
            read_plugin_origin,
            installed.parent,
            _CODEX_ID,
        )
        await loader.install_plugin_files(
            source,
            force=True,
            allow_install=False,
            user_requested=False,
            installation_source=(origin or {}).get("source_url", ""),
            replace_if=_matches_old_codex,
        )
    return True


def _read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return value


def _bundle_sources(plugin_dir: Path, needed: set[str], staging: Path):
    """Read only the supplied prepared-package tree; never import entries."""
    sources = {}

    def remember(source, manifest, bundle):
        plugin_id = manifest.get("id")
        if plugin_id not in needed:
            return
        if plugin_id in sources:
            raise ValueError(f"Multiple prepared packages for {plugin_id}")
        sources[plugin_id] = (source, bundle)

    for manifest_path in sorted(plugin_dir.rglob("plugin.json")):
        remember(
            manifest_path.parent,
            _read_json(manifest_path),
            manifest_path.parent,
        )
    for bundle in sorted(plugin_dir.rglob("*.zip")):
        with zipfile.ZipFile(bundle) as archive:
            manifests = [
                name
                for name in archive.namelist()
                if Path(name).name == "plugin.json"
                and len(Path(name).parts) <= 2
            ]
            if len(manifests) != 1:
                continue
            manifest = json.loads(archive.read(manifests[0]))
            if manifest.get("id") not in needed:
                continue
            destination = staging / str(len(sources))
            destination.mkdir()
            for name in archive.namelist():
                if (
                    not (destination / name)
                    .resolve()
                    .is_relative_to(
                        destination.resolve(),
                    )
                ):
                    raise ValueError(f"Unsafe prepared ZIP member: {name}")
            archive.extractall(destination)
            remember(
                (destination / manifests[0]).parent,
                manifest,
                bundle,
            )
    return sources


def _prepare(plugin_dir: Path, staging: Path, loader: PluginLoader):
    config = _read_json(WORKING_DIR / CONFIG_FILE)
    used: dict[str, list[str]] = {}
    for agent_id, profile in (
        config.get("agents", {})
        .get(
            "profiles",
            {},
        )
        .items()
    ):
        workspace = Path(profile["workspace_dir"]).expanduser()
        agent = _read_json(workspace / "agent.json")
        if plugin_id := _LEGACY_PLUGINS.get(agent.get("backend", "")):
            used.setdefault(plugin_id, []).append(agent_id)
    if not used:
        return {"plugins": []}, {}, {}
    sources = _bundle_sources(plugin_dir, set(used), staging)
    dependency_sources = {}
    rows = []
    for plugin_id, agents in sorted(used.items()):
        settings = config.get("plugins", {}).get(plugin_id, {})
        row = {
            "plugin_id": plugin_id,
            "agents": sorted(agents),
            "enabled": bool(settings.get("enabled", True)),
            "bundle": None,
            "version": None,
            "installed_version": None,
            "missing_dependencies": [],
            "action": "provide-package",
            "result": "not-applied",
        }
        installed = PLUGINS_DIR / plugin_id / "plugin.json"
        dependency_source = None
        if installed.is_file():
            _, manifest = loader.read_source_manifest(installed.parent)
            if manifest.id != plugin_id:
                raise ValueError(f"Installed plugin ID mismatch: {installed}")
            row["installed_version"] = manifest.version
            row["action"] = "keep-installed"
            dependency_source = installed.parent
        if plugin_id in sources:
            source, bundle = sources[plugin_id]
            _, manifest = loader.read_source_manifest(source)
            row["bundle"] = str(bundle)
            row["version"] = manifest.version
            if dependency_source is None:
                dependency_source = source
                row["action"] = "install"
        if dependency_source is not None:
            dependency_sources[plugin_id] = dependency_source
        rows.append(row)
    return {"plugins": rows}, sources, dependency_sources


async def migrate_legacy_harnesses(
    plugin_dir: Path,
    *,
    apply: bool = False,
) -> dict:
    """Prepare using initialized working-dir constants; never activate code."""
    loader = PluginLoader([PLUGINS_DIR])
    await loader._publish_dependency_site(None)
    cleanup = ExitStack()
    try:
        staging = Path(
            await run_sync_io(
                lambda: cleanup.enter_context(
                    tempfile.TemporaryDirectory(
                        prefix="qwenpaw-harness-migrate-",
                    ),
                ),
            ),
        )
        report, sources, dependency_sources = await run_sync_io(
            _prepare,
            Path(plugin_dir),
            staging,
            loader,
        )
        for row in report["plugins"]:
            plugin_id = row["plugin_id"]
            if plugin_id not in dependency_sources:
                continue
            decision = await loader._ensure_dependencies_installed(
                dependency_sources[plugin_id],
                plugin_id,
                allow_install=False,
            )
            if decision.require_restart:
                raise SharedDependencyError(decision)
            row["missing_dependencies"] = decision.missing
            if decision.unsupported:
                raise ValueError(decision.reason)
            if decision.missing:
                row["action"] = "prepare-dependencies"
        if apply:
            for row in report["plugins"]:
                if row["action"] == "keep-installed":
                    row["result"] = "skipped"
                elif row["action"] == "install":
                    await loader.install_plugin_files(
                        sources[row["plugin_id"]][0],
                        allow_install=False,
                    )
                    row["result"] = "installed"
                else:
                    row["result"] = "not-prepared"
        return report
    finally:
        await run_sync_io(cleanup.close)
