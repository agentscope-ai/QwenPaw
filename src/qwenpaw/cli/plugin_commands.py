# -*- coding: utf-8 -*-
# pylint:disable=too-many-return-statements,too-many-branches
# pylint:disable=too-many-statements
"""Plugin management CLI commands."""

import asyncio
import json
import logging
import os
import shutil
import tempfile
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Optional

import click
import httpx

from ..config import utils as config_utils
from ..plugins.archive import (
    find_plugin_root,
    safe_extract_zip as _safe_extract_zip,
)
from ..plugins.discovery import read_manifest
from ..plugins.validation import (
    validate_plugin_module as _validate_plugin_module,
)
from ..utils.runtime_api import (
    api_client,
    api_url_from_deployment,
    read_runtime_api,
)
from .http import deployment_url

logger = logging.getLogger(__name__)


# ── Live-API helpers ──────────────────────────────────────────────────────


def _echo_install_result(body, fallback):
    name = body.get("name", fallback)
    version = body.get(f"effective_version") or body.get(f"version")
    ver_suffix = f" v{version}" if version else f""
    if "status" in body:
        click.echo(
            f"Plugin '{name}'{ver_suffix} installation: {body['status']}; "
            f"enabled={body.get('enabled', 'unknown')}.",
        )
    else:
        click.echo(
            f"Plugin '{name}'{ver_suffix} installed and loaded (hot reload).",
        )
    if body.get(f"rolled_back"):
        click.echo(
            f"Update rolled back; previous version remains active.",
            err=True,
        )
    if body.get(f"activation_failed"):
        click.echo(
            f"Installation committed, but channel activation failed. "
            f"Check channel status and retry activation.",
            err=True,
        )
    if body.get(f"needs_restart"):
        click.echo(
            f"Backend restart is required to finish applying this change.",
        )
    for diagnostic in body.get("diagnostics") or []:
        click.echo(f"  {diagnostic}")


def _report_pending_operation(operation_id: str, exc: Exception) -> bool:
    """Report an interrupted hot-install without retrying or falling back."""
    msg = (
        f"Installation result is pending confirmation ({type(exc).__name__}). "
        f"Do not resubmit blindly or fall back to offline install. "
        f"Check status with: qwenpaw plugin operation {operation_id}"
    )
    click.echo(msg, err=True)
    if os.environ.get(f"QWENPAW_RUNTIME_ID"):
        raise click.ClickException(msg) from exc
    return False


def _echo_dependency_operation(operation):
    click.echo(f"Dependency upgrade {operation['id']}: {operation['status']}")
    for change in operation.get("changes") or ():
        click.echo(
            f"  {change['name']}: "
            f"{change.get('current_version') or 'missing'} -> "
            f"{change['target_version']}",
        )
    click.echo(operation.get("message") or "")
    for instruction in operation.get("instructions") or ():
        click.echo(instruction)
    if operation["status"] == "needs_confirmation":
        click.echo(
            f"Review/apply: qwenpaw plugin dependency-upgrade apply {operation['id']}",
        )
        click.echo(
            f"Cancel: qwenpaw plugin dependency-upgrade cancel {operation['id']}",
        )


def _report_install_http_error(
    exc: httpx.HTTPStatusError,
    action: str,
) -> bool:
    """Print the backend response. A pending upgrade can resume by ID."""
    try:
        detail = exc.response.json().get("detail", str(exc))
    except (ValueError, AttributeError):
        detail = str(exc)
    if isinstance(detail, dict):
        code = detail.get("code", "")
        if code == f"PLUGIN_RELOAD_FAILED":
            lines = [detail[f"message"]]
            if version := detail.get(f"effective_version"):
                lines.append(f"Current version: {version}")
            if detail.get(f"needs_restart"):
                lines.append(f"Backend restart required.")
            raise click.ClickException(f"\n".join(lines)) from exc
        operation = detail.get("operation")
        if code == "DEPENDENCY_UPGRADE_REQUIRED" and isinstance(
            operation,
            dict,
        ):
            _echo_dependency_operation(operation)
            return operation["status"] == "needs_confirmation"
        if str(code).startswith("DEPENDENCY_"):
            click.echo(detail.get("message") or code, err=True)
            for instruction in detail.get("instructions") or ():
                click.echo(instruction, err=True)
            return False
    click.echo(f"❌ API {action} failed: {detail}", err=True)
    if os.environ.get("QWENPAW_RUNTIME_ID"):
        raise click.ClickException(str(exc)) from exc
    return False


def _get_api_base() -> Optional[str]:
    """Return the base URL of the running QwenPaw API, or None.

    Returns:
        Base URL string such as ``http://127.0.0.1:8088/api`` if the
        app is running, otherwise ``None``.
    """
    runtime = read_runtime_api()
    if runtime is not None:
        return api_url_from_deployment(deployment_url(*runtime))
    if os.environ.get("QWENPAW_RUNTIME_ID"):
        raise click.ClickException("Managed runtime endpoint is unavailable")
    record = config_utils.read_last_api_record()
    if record is None:
        return None
    return api_url_from_deployment(
        deployment_url(record.host, record.port, record),
    )


def _api_install_plugin(
    source: str,
    force: bool = False,
    *,
    operation_id: str | None = None,
) -> bool:
    """Send a hot-install request to the running QwenPaw API.

    Authenticates to the current managed runtime when required.

    Args:
        source: Local directory path or HTTP(S) URL of the plugin
        force: Unload existing plugin first if already loaded
        operation_id: Optional caller-supplied correlation identifier

    Returns:
        ``True`` for installation or a pending upgrade, ``False`` on failure
    """
    base = _get_api_base()
    if base is None:
        click.echo("Running backend endpoint is unavailable.", err=True)
        return False

    op_id = operation_id or uuid.uuid4().hex
    try:
        with api_client(base, timeout=120) as client:
            response = client.post(
                "plugins/install",
                json={
                    f"source": source,
                    f"force": force,
                    f"operation_id": op_id,
                },
                follow_redirects=True,
            )
            response.raise_for_status()
            body = response.json()
        _echo_install_result(body, source)
        return body.get(f"status") != f"failed" and not body.get(
            f"rolled_back",
        )
    except httpx.HTTPStatusError as exc:
        return _report_install_http_error(exc, "install")
    except httpx.RequestError as exc:
        return _report_pending_operation(op_id, exc)
    except Exception as exc:
        if os.environ.get("QWENPAW_RUNTIME_ID"):
            raise click.ClickException(str(exc)) from exc
        click.echo(f"API request failed: {exc}", err=True)
        return False


def _api_upload_plugin(
    zip_path: Path,
    force: bool = False,
    *,
    operation_id: str | None = None,
) -> bool:
    """Send a ZIP file to the running QwenPaw API for hot-install.

    Args:
        zip_path: Path to the plugin .zip archive
        force: Unload existing plugin first if already loaded
        operation_id: Optional caller-supplied correlation identifier

    Returns:
        ``True`` for installation or a pending upgrade, ``False`` on failure
    """
    base = _get_api_base()
    if base is None:
        click.echo("Running backend endpoint is unavailable.", err=True)
        return False

    op_id = operation_id or uuid.uuid4().hex
    # Build a minimal multipart/form-data body by hand so we avoid
    # depending on the ``requests`` library.
    boundary = "----QwenPawPluginUpload"
    content = zip_path.read_bytes()
    body = (
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; '
            f'filename="{zip_path.name}"\r\n'
            f"Content-Type: application/zip\r\n\r\n"
        ).encode()
        + content
        + f"\r\n--{boundary}--\r\n".encode()
    )

    force_param = "true" if force else "false"
    try:
        with api_client(base, timeout=120) as client:
            response = client.post(
                "plugins/upload",
                params={f"force": force_param, f"operation_id": op_id},
                content=body,
                follow_redirects=True,
                headers={
                    "Content-Type": (
                        f"multipart/form-data; boundary={boundary}"
                    ),
                },
            )
            response.raise_for_status()
            result = response.json()
        _echo_install_result(result, zip_path.name)
        return result.get(f"status") != f"failed" and not result.get(
            f"rolled_back",
        )
    except httpx.HTTPStatusError as exc:
        return _report_install_http_error(exc, "upload")
    except httpx.RequestError as exc:
        return _report_pending_operation(op_id, exc)
    except Exception as exc:
        if os.environ.get("QWENPAW_RUNTIME_ID"):
            raise click.ClickException(str(exc)) from exc
        click.echo(f"API request failed: {exc}", err=True)
        return False


def _api_uninstall_plugin(plugin_id: str) -> bool:
    """Send a hot-uninstall request to the running QwenPaw API.

    Args:
        plugin_id: ID of the plugin to remove

    Returns:
        ``True`` on success, ``False`` otherwise
    """
    base = _get_api_base()
    if base is None:
        return False

    try:
        with api_client(base) as client:
            response = client.delete(f"plugins/{plugin_id}")
            response.raise_for_status()
            body = response.json()
        click.echo(
            body.get(
                "message",
                f"✅ Plugin '{plugin_id}' uninstalled.",
            ),
        )
        return True
    except httpx.HTTPStatusError as exc:
        try:
            detail = exc.response.json().get("detail", str(exc))
        except Exception:
            detail = str(exc)
        click.echo(f"❌ API uninstall failed: {detail}", err=True)
        if os.environ.get("QWENPAW_RUNTIME_ID"):
            raise click.ClickException(str(exc)) from exc
        return False
    except Exception as exc:
        if os.environ.get("QWENPAW_RUNTIME_ID"):
            raise click.ClickException(str(exc)) from exc
        click.echo(f"❌ API request failed: {exc}", err=True)
        return False


def _is_running() -> bool:
    """Return whether QwenPaw is currently running.

    Returns:
        ``True`` if the API is reachable, ``False`` otherwise.
    """
    from ..config.utils import is_qwenpaw_running

    return is_qwenpaw_running()


def _offline_plugin_transaction(
    plugin_id,
    *,
    source_path=None,
    force=False,
    temp_dir=None,
    installation_source="",
):
    """Publish inactive sources and retain failed preparation custody."""
    from ..plugins.channel_bootstrap import resolve_default_channel_runtime
    from ..plugins.lifecycle import UnloadMode
    from ..plugins.loader import PluginLoader

    async def run():
        from ..utils.io_utils import run_sync_io

        loader = await PluginLoader.create(
            [config_utils.get_plugins_dir()],
            channel_runtime=(
                await run_sync_io(resolve_default_channel_runtime)
                if source_path
                else None
            ),
        )
        try:
            if source_path is not None:
                try:
                    return await loader.install_plugin_files(
                        source_path,
                        force=force,
                        **(
                            {"installation_source": installation_source}
                            if installation_source
                            else {}
                        ),
                    )
                except RuntimeError as exc:
                    from ..plugins.dependency_gate import SharedDependencyError

                    if not isinstance(
                        exc,
                        SharedDependencyError,
                    ) or exc.reason_code not in {
                        "DEPENDENCY_RESTART_REQUIRED",
                        "DEPENDENCY_UNSATISFIED",
                    }:
                        raise
                    from ..plugins.dependency_upgrade import (
                        dependency_upgrades,
                    )

                    return await dependency_upgrades(loader).stage(
                        source_path,
                        force=force,
                    )
            report = await loader.lifecycle.unload(
                plugin_id,
                UnloadMode.UNINSTALL,
            )
            if (
                not report.clean
                or not report.quiescent
                or report.needs_restart
            ):
                raise RuntimeError(
                    "; ".join(report.errors) or "Uninstall needs_restart",
                )
            return None
        finally:
            reports = await loader.lifecycle.unload_all(UnloadMode.SHUTDOWN)
            retained = temp_dir and loader.retains_preparation_source(temp_dir)
            if temp_dir and not retained:
                try:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                except OSError as exc:
                    logger.warning(
                        "Failed to remove download staging: %s",
                        exc,
                    )
            if retained or any(
                not row.clean or not row.quiescent or row.needs_restart
                for row in reports
            ):
                raise RuntimeError(
                    "Channel cleanup failed; needs_restart. "
                    "Retained source must remain until its child has stopped.",
                )

    try:
        return asyncio.run(run())
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc


def _download_plugin_from_url(url: str) -> tuple[Path, Path]:
    """Download and extract plugin from URL.

    Args:
        url: Plugin zip file URL

    Returns:
        Tuple of (plugin_directory_path, temp_directory_for_cleanup)

    Raises:
        Exception: If download or extraction fails
    """
    click.echo(f"📥 Downloading plugin from {url}")

    # Download to temporary file
    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp_file:
        urllib.request.urlretrieve(url, tmp_file.name)
        zip_path = Path(tmp_file.name)

    # Extract to temporary directory
    temp_dir = Path(tempfile.mkdtemp())
    try:
        with zipfile.ZipFile(zip_path, "r") as zip_ref:
            # Safe extraction with Zip Slip protection
            _safe_extract_zip(zip_ref, temp_dir)
        click.echo("✓ Downloaded and extracted")

        return find_plugin_root(temp_dir), temp_dir
    except BaseException:
        shutil.rmtree(temp_dir)
        raise
    finally:
        # Clean up zip file
        zip_path.unlink()


@click.group()
def plugin():
    """Plugin management commands."""


@plugin.command("migrate-legacy-harnesses")
@click.option("--plugin-dir", required=True, type=click.Path(path_type=Path))
@click.option("--apply/--dry-run", default=False)
def migrate_legacy_harnesses_command(plugin_dir: Path, apply: bool):
    """Prepare local bundles in QWENPAW_WORKING_DIR before host restart."""
    from ..plugins.harness_migration import migrate_legacy_harnesses

    click.echo(
        json.dumps(
            asyncio.run(migrate_legacy_harnesses(plugin_dir, apply=apply)),
            indent=2,
        ),
    )


@plugin.group()
def preset():
    """Choose dormant bundled channel sources for this working directory."""


@plugin.command("prepare-upgrade")
def prepare_upgrade():
    """Prepare dependencies for existing channel and local-model users."""
    from ..plugins.official_channels import prepare_channel_upgrade
    from ..plugins.local_model_legacy import prepare_local_model_upgrade

    try:
        errors = asyncio.run(prepare_channel_upgrade())
        errors.update(asyncio.run(prepare_local_model_upgrade()))
    except Exception as exc:
        raise click.ClickException(
            f"Plugin upgrade preparation failed: {type(exc).__name__}",
        ) from exc
    if errors:
        raise click.ClickException(
            "Plugin upgrade preparation failed: "
            + "; ".join(f"{key}: {reason}" for key, reason in errors.items()),
        )
    click.echo("Plugin dependencies are ready.")


@preset.command("apply")
@click.argument("name", type=click.Choice(["light", "channels-full"]))
@click.option(
    "--offline",
    is_flag=True,
    help="Publish local sources at next boot; never download.",
)
def apply_channel_preset(name, offline):
    """Persist intent; the running host owns source publication."""
    from ..plugins.official_channels import initialize_channel_policy

    del offline
    initialize_channel_policy()

    def apply(config):
        config.channel_plugin_state.preset = name

    config_utils.mutate_config(apply)
    click.echo(
        f"Channel preset {name} saved. Offline source publication "
        "and activation pending next boot.",
    )


@plugin.command()
@click.argument("source")
@click.option(
    "--force",
    is_flag=True,
    help="Force reinstall if already exists",
)
def install(source: str, force: bool):
    """Install a plugin from local path or URL.

    A running App handles installation and asks for confirmation if a shared
    package needs an upgrade. When the App is stopped, the plugin files are
    installed for loading on the next start.

    Examples:
        qwenpaw plugin install examples/plugins/idealab-provider
        qwenpaw plugin install /path/to/plugin
        qwenpaw plugin install https://example.com/plugin.zip
    """
    # If the app is running, delegate to the live API for hot-install
    if os.environ.get("QWENPAW_RUNTIME_ID") or _is_running():
        click.echo(
            "QwenPaw is running — using hot-install via API...",
        )
        if source.startswith(("http://", "https://")):
            accepted = _api_install_plugin(source, force=force)
        else:
            source_path = Path(source).resolve()
            if source_path.is_dir():
                accepted = _api_install_plugin(str(source_path), force=force)
            elif source_path.is_file() and source_path.suffix == ".zip":
                accepted = _api_upload_plugin(source_path, force=force)
            elif not source_path.exists():
                raise click.ClickException(f"Path not found: {source}")
            else:
                raise click.ClickException(
                    "Source must be a directory or a .zip file.",
                )
        if not accepted:
            raise click.exceptions.Exit(1)
        return

    # ── Offline install (app is not running) ─────────────────────────

    is_url = source.startswith(("http://", "https://"))
    temp_dir = None

    if is_url:
        try:
            source_path, temp_dir = _download_plugin_from_url(source)
        except Exception as e:
            click.echo(f"❌ Failed to download plugin: {e}", err=True)
            return
    else:
        source_path = Path(source).resolve()
        if not source_path.exists():
            click.echo(f"❌ Path not found: {source}", err=True)
            return

    try:
        record = _offline_plugin_transaction(
            None,
            source_path=source_path,
            force=force,
            temp_dir=temp_dir,
            installation_source=source if is_url else "",
        )
    except Exception as exc:
        raise click.ClickException(f"Failed to install plugin: {exc}") from exc

    if (
        isinstance(record, dict)
        and record.get("status") == "needs_confirmation"
    ):
        _echo_dependency_operation(record)
        return
    version = getattr(record.manifest, f"version", None)
    ver_suffix = f" (v{version})" if version else f""
    click.echo(
        f"\nPlugin '{record.manifest.name}'{ver_suffix} files installed "
        f"successfully (offline; not started in live workspaces).",
    )
    click.echo(f"Location: {record.source_path}")
    for diagnostic in record.diagnostics:
        click.echo(diagnostic)
    click.echo("\nNext steps:")
    click.echo(f"   1. Start QwenPaw to load and activate the plugin")
    click.echo("   2. Configure the plugin in the web UI")


@plugin.command()
def list():  # pylint: disable=redefined-builtin
    """List all installed plugins."""
    from ..config.utils import get_plugins_dir

    plugin_dir = get_plugins_dir()

    if not plugin_dir.exists():
        click.echo("No plugins installed.")
        return

    plugins = []
    for item in plugin_dir.iterdir():
        if not item.is_dir():
            continue

        manifest_path = item / "plugin.json"
        if manifest_path.exists():
            try:
                with open(manifest_path, encoding="utf-8") as f:
                    manifest = json.load(f)
                plugins.append(manifest)
            except Exception as e:
                logger.warning(f"Failed to read {manifest_path}: {e}")

    if not plugins:
        click.echo("No plugins installed.")
        return

    click.echo("\n📦 Installed Plugins:\n")
    for manifest in plugins:
        click.echo(f"  • {manifest['name']} (v{manifest['version']})")
        click.echo(f"    ID: {manifest['id']}")
        click.echo(f"    Description: {manifest.get('description', 'N/A')}")
        click.echo()


@plugin.command()
@click.argument("plugin_id")
def info(plugin_id: str):
    """Show detailed information about a plugin."""
    from ..config.utils import get_plugins_dir

    plugin_dir = get_plugins_dir() / plugin_id

    if not plugin_dir.exists():
        click.echo(f"❌ Plugin '{plugin_id}' not found", err=True)
        return

    manifest_path = plugin_dir / "plugin.json"
    if not manifest_path.exists():
        click.echo(f"❌ plugin.json not found for '{plugin_id}'", err=True)
        return

    try:
        with open(manifest_path, encoding="utf-8") as f:
            manifest = json.load(f)
    except Exception as e:
        click.echo(f"❌ Failed to read plugin.json: {e}", err=True)
        return

    click.echo(f"\n📦 {manifest['name']} (v{manifest['version']})\n")
    click.echo(f"ID: {manifest['id']}")
    click.echo(f"Description: {manifest.get('description', 'N/A')}")
    click.echo(f"Author: {manifest.get('author', 'N/A')}")
    entry = manifest.get("entry", {})
    if entry.get("backend"):
        click.echo(f"Backend Entry: {entry['backend']}")
    if entry.get("frontend"):
        click.echo(f"Frontend Entry: {entry['frontend']}")

    if manifest.get("dependencies"):
        click.echo("Dependencies:")
        for dep in manifest["dependencies"]:
            click.echo(f"  - {dep}")

    # Show meta information if available
    meta = manifest.get("meta", {})
    if meta:
        if meta.get("api_key_url"):
            click.echo("\n🔑 API Key:")
            if meta.get("api_key_hint"):
                hint = meta["api_key_hint"]
                click.echo(f"   {hint}")
            url = meta["api_key_url"]
            click.echo(f"   URL: {url}")

    click.echo(f"\n📍 Location: {plugin_dir}")


def _resolve_plugin_id(plugin_id_or_path: str) -> Optional[str]:
    """Resolve plugin ID from a plugin ID string or a local path.

    If ``plugin_id_or_path`` points to an existing directory that
    contains a ``plugin.json``, the ``id`` field of that manifest is
    returned.  Otherwise the argument is returned as-is so that plain
    IDs like ``gpt-image2-tool`` still work.

    Args:
        plugin_id_or_path: Plugin ID string or path to plugin directory.

    Returns:
        Resolved plugin ID, or ``None`` if the path exists but the
        manifest could not be parsed.
    """
    candidate = Path(plugin_id_or_path)
    if candidate.is_dir():
        manifest_path = candidate / "plugin.json"
        if manifest_path.exists():
            try:
                with open(manifest_path, encoding="utf-8") as fh:
                    return json.load(fh).get("id")
            except Exception as exc:
                logger.warning(
                    f"Failed to read manifest at {manifest_path}: {exc}",
                )
                return None
    return plugin_id_or_path


@plugin.command()
@click.argument("plugin_id")
def uninstall(plugin_id: str):
    """Uninstall a plugin.

    PLUGIN_ID may be either the plugin's ID (e.g. ``gpt-image2-tool``)
    or a path to the plugin directory (e.g. ``plugins/tool/gpt-image2``).

    When QwenPaw is running, the plugin is unloaded immediately via
    the API (no restart required).  When QwenPaw is stopped, only the
    plugin files and owned provisioned resources are removed from disk.
    """
    # Support passing a directory path in addition to a bare plugin ID
    resolved_id = _resolve_plugin_id(plugin_id)
    if resolved_id is None:
        click.echo(
            f"❌ Could not determine plugin ID from '{plugin_id}'",
            err=True,
        )
        return

    # If the app is running, delegate to the live API for hot-uninstall
    if os.environ.get("QWENPAW_RUNTIME_ID") or _is_running():
        click.echo(
            "QwenPaw is running — using hot-uninstall via API...",
        )
        if not click.confirm(
            f"Uninstall plugin '{resolved_id}'?",
        ):
            click.echo("Cancelled.")
            return
        if not _api_uninstall_plugin(resolved_id):
            raise click.exceptions.Exit(1)
        return

    plugin_id = resolved_id

    # ── Offline uninstall (app is not running) ────────────────────────

    from ..config.utils import get_plugins_dir

    plugin_dir = get_plugins_dir() / plugin_id

    from ..plugins.provision import inventory_path

    if not plugin_dir.exists() and not inventory_path(plugin_id).is_file():
        click.echo(f"❌ Plugin '{plugin_id}' not found", err=True)
        return

    if not click.confirm(f"Uninstall plugin '{plugin_id}'?"):
        click.echo("Cancelled.")
        return

    try:
        _offline_plugin_transaction(plugin_id)
    except Exception as exc:
        raise click.ClickException(
            f"Failed to uninstall plugin: {exc}",
        ) from exc
    click.echo(f"✅ Plugin '{plugin_id}' uninstalled successfully")


@plugin.command()
@click.argument("path")
def validate(path: str):
    """Validate a plugin."""
    plugin_path = Path(path).resolve()

    if not plugin_path.exists():
        raise click.ClickException(f"Path not found: {path}")

    # Check plugin.json
    manifest_path = plugin_path / "plugin.json"
    if not manifest_path.exists():
        raise click.ClickException("plugin.json not found")

    try:
        manifest = read_manifest(manifest_path)
        if manifest.entry.backend:
            _validate_plugin_module(
                manifest.id,
                plugin_path,
                manifest.entry.backend,
            )
        frontend_entry = manifest.entry.frontend
        if frontend_entry:
            frontend_path = plugin_path / frontend_entry
            if not frontend_path.exists():
                click.echo(
                    f"⚠️  Frontend entry not found: {frontend_entry} "
                    f"(build may be required)",
                )

        click.echo("✅ Plugin validation passed")
        click.echo(f"\nPlugin: {manifest.name} (v{manifest.version})")
        click.echo(f"ID: {manifest.id}")

    except json.JSONDecodeError as e:
        raise click.ClickException(f"Invalid JSON in plugin.json: {e}") from e
    except Exception as e:
        raise click.ClickException(f"Validation failed: {e}") from e


@plugin.group("dependency-upgrade")
def dependency_upgrade():
    """Review and apply retained shared dependency upgrades."""


def _dependency_operation(action, operation_id):
    online = bool(os.environ.get("QWENPAW_RUNTIME_ID") or _is_running())
    if online:
        base = _get_api_base()
        if base is None:
            raise click.ClickException(
                "Running backend endpoint is unavailable.",
            )
        try:
            with api_client(base, timeout=300) as client:
                path = f"plugins/dependency-upgrades/{operation_id}"
                if action == "apply":
                    response = client.post(
                        path + "/apply",
                        params={"background": "true"},
                    )
                elif action == "status":
                    response = client.get(path)
                else:
                    response = client.delete(path)
                response.raise_for_status()
                operation = response.json()
            if response.status_code == 202:
                click.echo(f"Dependency upgrade {operation_id} accepted.")
                click.echo(
                    "Check the result with: qwenpaw plugin dependency-upgrade "
                    f"status {operation_id}",
                )
                return
        except httpx.HTTPError as exc:
            raise click.ClickException(
                "Dependency operation failed through the running backend; "
                "no offline write was attempted.",
            ) from exc
    else:
        from ..plugins.channel_bootstrap import resolve_default_channel_runtime
        from ..plugins.loader import PluginLoader
        from ..plugins.dependency_upgrade import DependencyUpgradeManager

        async def run():
            from ..utils.io_utils import run_sync_io

            loader = await PluginLoader.create(
                [config_utils.get_plugins_dir()],
                channel_runtime=await run_sync_io(
                    resolve_default_channel_runtime,
                ),
            )
            manager = DependencyUpgradeManager(loader)
            operation = (
                await manager.apply(operation_id)
                if action == "apply"
                else await run_sync_io(getattr(manager, action), operation_id)
            )
            return manager, operation

        try:
            manager, operation = asyncio.run(run())
            if action == "apply" and operation["status"] == "waiting_restart":
                operation = manager.start_maintenance_worker(operation_id)
        except Exception as exc:
            raise click.ClickException(str(exc)) from exc
    _echo_dependency_operation(operation)
    if operation["status"] == "failed" and action in {"apply", "status"}:
        error = operation.get("error") or {}
        raise click.ClickException(
            error.get("message")
            or error.get("code")
            or "Dependency upgrade failed.",
        )


@dependency_upgrade.command("status")
@click.argument("operation_id")
def dependency_upgrade_status(operation_id):
    """Show upgrade progress and the final result."""
    _dependency_operation("status", operation_id)


@dependency_upgrade.command("apply")
@click.argument("operation_id")
def dependency_upgrade_apply(operation_id):
    """Approve the upgrade.

    If the App reports 'accepted', use 'status' to check the result.
    """
    _dependency_operation("apply", operation_id)


@dependency_upgrade.command("cancel")
@click.argument("operation_id")
def dependency_upgrade_cancel(operation_id):
    _dependency_operation("cancel", operation_id)


@plugin.command("operation")
@click.argument("operation_id")
@click.option(
    "--plugin-id",
    default=None,
    help="Optional plugin ID to verify local receipt if host restarted.",
)
def plugin_operation_status(operation_id: str, plugin_id: Optional[str]):
    """Query status of a correlated hot-install operation without retrying."""
    base = _get_api_base()
    if base is not None:
        try:
            with api_client(base, timeout=30) as client:
                response = client.get(f"plugins/operations/{operation_id}")
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPError as exc:
            raise click.ClickException(
                f"Failed to query operation {operation_id}: {exc}",
            ) from exc
        status = payload.get(f"status")
        if status == f"running":
            click.echo(
                f"Operation {operation_id} is still running; "
                f"query again shortly.",
            )
            return
        if status == f"succeeded" and isinstance(payload.get(f"result"), dict):
            _echo_install_result(payload[f"result"], operation_id)
            return
        if status == f"failed":
            detail = payload.get(f"error") or f"Plugin operation failed."
            if isinstance(detail, dict):
                detail = detail.get(f"message") or detail.get(f"code")
            raise click.ClickException(
                f"Operation {operation_id} failed: {detail}",
            )
    if plugin_id:
        from ..plugins.install_receipts import (
            has_install_commit,
            has_uncommitted_install,
        )
        from ..plugins.updates import update_is_committed

        plugin_dir = config_utils.get_plugins_dir() / plugin_id
        if has_uncommitted_install(plugin_dir):
            click.echo(
                f"Operation {operation_id} is not in host memory and plugin "
                f"'{plugin_id}' still has an uncommitted pending install.",
                err=True,
            )
            raise click.exceptions.Exit(1)
        committed = has_install_commit(plugin_dir, plugin_id)
        if committed or update_is_committed(plugin_id):
            version = f"unknown"
            manifest_path = plugin_dir / f"plugin.json"
            if manifest_path.is_file():
                try:
                    version = (
                        json.loads(
                            manifest_path.read_text(encoding=f"utf-8"),
                        ).get(f"version")
                        or f"unknown"
                    )
                except (OSError, ValueError):
                    version = f"unknown"
            click.echo(
                f"Operation {operation_id} is unknown. Current state shows "
                f"verified committed plugin '{plugin_id}' "
                f"v{version} from install/update evidence.",
            )
            return
    click.echo(
        f"Operation {operation_id} status is unknown (host may have "
        f"restarted); inspect installed plugins with `qwenpaw plugin list`.",
    )
