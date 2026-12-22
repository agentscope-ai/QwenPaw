# -*- coding: utf-8 -*-
"""Plugin routes delegate lifecycle work and report real completion.

Router tests cover loader wiring, compatibility helpers, archive safety,
HTTP errors, and metadata. Registration and revocation belong to the
lifecycle tests rather than removed router bookkeeping helpers.
"""

# pylint: disable=protected-access,redefined-outer-name,unused-argument
# pylint: disable=use-implicit-booleaness-not-comparison
from __future__ import annotations

import asyncio
import http.client
import io
import json
import shutil
import ssl
import tempfile
import urllib.error
import zipfile
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from fastapi import HTTPException

from qwenpaw.app.routers import plugins as plugins_module
from qwenpaw.app.routers.plugins import (
    _DOWNLOAD_TIMEOUT,
    _async_download,
    _load_plugin_with_optional_force_reinstall,
    _extract_downloaded_plugin_zip,
    _extract_plugin_zip_bytes,
    install_plugin,
    install_plugin_source,
    search_market_plugins,
    uninstall_plugin_source,
    upload_plugin,
)


@pytest.fixture(autouse=True)
def isolated_plugin_settings(monkeypatch):
    """Do not read real plugin settings for route metadata assertions."""
    monkeypatch.setattr(plugins_module, "_plugin_config_row", lambda _id: {})


# ---------------------------------------------------------------------------
# Stubs
# ---------------------------------------------------------------------------


def _zip_bytes(entries: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buffer.getvalue()


def _record(plugin_id: str = "plug", meta: dict | None = None) -> Any:
    """A loaded-plugin record stand-in (only the fields routes read)."""
    manifest = SimpleNamespace(
        id=plugin_id,
        name=f"{plugin_id} display name",
        version="1.2.3",
        description="desc",
        author="auth",
        plugin_type="general",
        sdk={},
        entry=SimpleNamespace(frontend="ui/index.js"),
        meta=meta if meta is not None else {},
    )
    return SimpleNamespace(
        manifest=manifest,
        source_path=Path("/nonexistent/plugin"),
        enabled=True,
        status="active",
        diagnostics=[],
    )


def _app(
    loader: Any = None,
    provider_manager: Any = None,
) -> Any:
    app = MagicMock(name="App")
    app.state.plugin_loader = loader
    app.state.provider_manager = provider_manager
    return app


def _request(app: Any) -> Any:
    return SimpleNamespace(app=app)


class _LifecycleStub:
    """Async context manager recording enter/exit order."""

    def __init__(self, log: list[str], name: str) -> None:
        self._log = log
        self._name = name

    async def __aenter__(self) -> None:
        self._log.append(f"{self._name}:enter")

    async def __aexit__(self, *exc: Any) -> None:
        self._log.append(f"{self._name}:exit")


def _loader_stub(
    log: list[str],
    *,
    record: Any = None,
    registry: Any = None,
    load_result: Any = None,
) -> MagicMock:
    """A PluginLoader stand-in recording lifecycle and load calls."""
    loader = MagicMock(name="PluginLoader")
    loader.get_loaded_plugin.return_value = record
    loader.get_all_loaded_plugins.return_value = (
        {record.manifest.id: record} if record is not None else {}
    )
    loader.registry = registry if registry is not None else MagicMock()
    loader.plugin_lifecycle.side_effect = lambda plugin_id: _LifecycleStub(
        log,
        f"lifecycle({plugin_id})",
    )
    loader.lifecycle.unload = AsyncMock(
        side_effect=lambda *a, **k: log.append("lifecycle.unload"),
    )

    def _load(**kwargs):
        log.append(
            "load_plugin_from_path:"
            f"force={kwargs.get('force')}:"
            f"before={kwargs.get('before_force_unload') is not None}:"
            f"after={kwargs.get('after_force_unload') is not None}",
        )
        return load_result if load_result is not None else _record()

    loader.load_plugin_from_path = AsyncMock(side_effect=_load)
    loader.retains_preparation_source.return_value = False

    async def _cleanup_preparation_source(root):
        await asyncio.to_thread(shutil.rmtree, root, True)
        return True

    loader.cleanup_preparation_source = AsyncMock(
        side_effect=_cleanup_preparation_source,
    )
    return loader


class TestZipExtractionHelpers:
    def test_extract_bytes_returns_plugin_dir_and_removes_zip(self, tmp_path):
        content = _zip_bytes({"plugin.json": '{"id": "p"}', "a.txt": "A"})
        result = _extract_plugin_zip_bytes(content, tmp_path)
        assert result == tmp_path
        assert (tmp_path / "plugin.json").exists()
        assert not (tmp_path / "plugin.zip").exists()

    def test_extract_bytes_finds_nested_plugin_dir(self, tmp_path):
        content = _zip_bytes({"inner/plugin.json": '{"id": "p"}'})
        assert _extract_plugin_zip_bytes(content, tmp_path) == (
            tmp_path / "inner"
        )

    def test_extract_bytes_rejects_zip_slip(self, tmp_path):
        content = _zip_bytes({"../escape.txt": "evil"})
        with pytest.raises(ValueError, match="Zip Slip"):
            _extract_plugin_zip_bytes(content, tmp_path)
        assert not (tmp_path.parent / "escape.txt").exists()

    def test_extract_bytes_without_manifest_raises(self, tmp_path):
        with pytest.raises(ValueError, match="no plugin.json found"):
            _extract_plugin_zip_bytes(_zip_bytes({"a.txt": "A"}), tmp_path)

    def test_extract_downloaded_removes_the_zip(self, tmp_path):
        zip_path = tmp_path / "downloaded.zip"
        zip_path.write_bytes(_zip_bytes({"plugin.json": '{"id": "p"}'}))
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        assert _extract_downloaded_plugin_zip(zip_path, out_dir) == out_dir
        assert not zip_path.exists()
        assert (out_dir / "plugin.json").exists()

    def test_extract_downloaded_propagates_zip_slip(self, tmp_path):
        zip_path = tmp_path / "downloaded.zip"
        zip_path.write_bytes(_zip_bytes({"../escape.txt": "evil"}))
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        with pytest.raises(ValueError, match="Zip Slip"):
            _extract_downloaded_plugin_zip(zip_path, out_dir)


# ---------------------------------------------------------------------------
# _async_download
# ---------------------------------------------------------------------------


class _FakeResponse:
    """urlopen() stand-in: a context manager yielding sized chunks."""

    def __init__(self, payload: bytes, chunk: int = 4) -> None:
        self._payload = payload
        self._chunk = chunk
        self._pos = 0
        self.read_sizes: list[int] = []

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def read(self, size: int) -> bytes:
        self.read_sizes.append(size)
        data = self._payload[self._pos : self._pos + min(size, self._chunk)]
        self._pos += len(data)
        return data


class TestAsyncDownload:
    @pytest.mark.parametrize("stage", ["connect", "read"])
    @pytest.mark.parametrize(
        "error",
        [
            urllib.error.URLError("dns"),
            urllib.error.URLError(TimeoutError("connect timed out")),
            urllib.error.HTTPError(
                "https://example.test/p.zip",
                404,
                "Not Found",
                Message(),
                None,
            ),
            TimeoutError("timed out"),
            ConnectionResetError("connection reset"),
            BrokenPipeError("broken pipe"),
            ssl.SSLError("TLS read failed"),
            http.client.IncompleteRead(b"partial", 10),
            http.client.RemoteDisconnected("connection closed"),
        ],
    )
    async def test_network_failure_is_normalized(
        self,
        tmp_path,
        stage,
        error,
    ):
        dest = tmp_path / "out.bin"
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.side_effect = [b"partial", error]
        with patch(
            "qwenpaw.app.routers.plugins.urllib.request.urlopen",
            return_value=response,
            side_effect=error if stage == "connect" else None,
        ):
            with pytest.raises(RuntimeError) as caught:
                await _async_download("https://example.test/p.zip", dest)
        assert str(caught.value) == f"Plugin download failed: {error}"
        # Python 3.11 asyncio recreates TimeoutError across futures.
        assert type(caught.value.__cause__) is type(error)
        assert caught.value.__cause__.args == error.args
        if stage == "read":
            assert dest.read_bytes() == b"partial"
            response.__exit__.assert_called_once()
        else:
            assert not dest.exists()

    async def test_writes_the_full_payload(self, tmp_path):
        dest = tmp_path / "out.bin"
        response = _FakeResponse(b"hello world")
        seen: dict[str, Any] = {}

        def _urlopen(url, timeout=None):
            seen["url"] = url
            seen["timeout"] = timeout
            return response

        with patch(
            "qwenpaw.app.routers.plugins.urllib.request.urlopen",
            side_effect=_urlopen,
        ):
            await _async_download("https://example.test/p.zip", dest)
        assert dest.read_bytes() == b"hello world"
        assert seen["url"] == "https://example.test/p.zip"
        assert seen["timeout"] == _DOWNLOAD_TIMEOUT
        assert response.read_sizes and response.read_sizes[0] == 65536

    async def test_size_cap_aborts_the_download(
        self,
        tmp_path,
        monkeypatch,
    ):
        dest = tmp_path / "out.bin"
        monkeypatch.setattr(plugins_module, "_MAX_DOWNLOAD_BYTES", 4)
        with patch(
            "qwenpaw.app.routers.plugins.urllib.request.urlopen",
            side_effect=lambda url, timeout=None: _FakeResponse(b"x" * 64),
        ):
            with pytest.raises(RuntimeError, match="Download aborted"):
                await _async_download("https://example.test/big.zip", dest)
        # only what fit under the cap was written; the rest is dropped
        assert dest.stat().st_size == 4

    async def test_unclassified_os_error_propagates(self, tmp_path):
        """Do not normalize OSError outside the known network types."""
        dest = tmp_path / "out.bin"
        with patch(
            "qwenpaw.app.routers.plugins.urllib.request.urlopen",
            side_effect=OSError("unclassified failure"),
        ):
            with pytest.raises(OSError, match="unclassified failure"):
                await _async_download("https://example.test/p.zip", dest)
        assert not dest.exists()


# ---------------------------------------------------------------------------
# HTTP routes
# ---------------------------------------------------------------------------


def _client(
    loader: Any = None,
    provider_manager: Any = None,
    *,
    raise_server_exceptions: bool = True,
):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from qwenpaw.app.routers.plugins import router as plugins_router
    from qwenpaw.app.routers.pawapps import router as pawapps_router

    app = FastAPI()
    app.state.plugin_loader = loader
    app.state.provider_manager = provider_manager
    from qwenpaw.app.routers.frontend_plugin import router as frontend_router

    app.include_router(frontend_router, prefix="/api")
    app.include_router(plugins_router, prefix="/api")
    app.include_router(pawapps_router, prefix="/api")
    return TestClient(app, raise_server_exceptions=raise_server_exceptions)


class TestListPluginsRoute:
    @pytest.fixture(autouse=True)
    def isolate_plugins_dir(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "qwenpaw.config.utils.get_plugins_dir",
            lambda: tmp_path,
        )

    def test_without_loader_falls_back_to_disk_scan(self, tmp_path):
        monkey = tmp_path / "plugins"
        monkey.mkdir()
        (monkey / "on-disk").mkdir()
        (monkey / "on-disk" / "plugin.json").write_text(
            json.dumps({"id": "on-disk", "name": "Disk", "version": "9.9"}),
            encoding="utf-8",
        )
        with patch(
            "qwenpaw.config.utils.get_plugins_dir",
            return_value=monkey,
        ):
            response = _client(None).get("/api/plugins")
        assert response.status_code == 200
        assert response.json() == [
            {
                "id": "on-disk",
                "name": "Disk",
                "version": "9.9",
                "description": "",
                "author": "",
                "enabled": True,
                "loaded": False,
                "plugin_type": "general",
                "frontend_entry": None,
                "sdk_harnesses": False,
                "market_id": None,
                "installation_origin": None,
            },
        ]

    def test_with_loader_reports_loaded_records(self):
        record = _record("plug", meta={"tool_name": "alpha"})
        loader = MagicMock()
        loader.get_all_loaded_plugins.return_value = {"plug": record}
        response = _client(loader).get("/api/plugins")
        assert response.status_code == 200
        assert response.json() == [
            {
                "id": "plug",
                "name": "plug display name",
                "version": "1.2.3",
                "description": "desc",
                "author": "auth",
                "enabled": True,
                "loaded": True,
                "status": "active",
                "diagnostics": [],
                "plugin_type": "general",
                "frontend_entry": "ui/index.js",
                "market_id": None,
                "installation_origin": None,
            },
        ]

    def test_empty_loader_returns_empty_list(self):
        loader = MagicMock()
        loader.get_all_loaded_plugins.return_value = {}
        response = _client(loader).get("/api/plugins")
        assert response.status_code == 200
        assert response.json() == []

    def test_disk_entries_and_failed_runtime_keep_real_settings(
        self,
        tmp_path,
        monkeypatch,
    ):
        for plugin_id in ("disk-only", "plug"):
            source = tmp_path / plugin_id
            source.mkdir()
            (source / "plugin.json").write_text(
                json.dumps({"id": plugin_id, "version": "0.1"}),
            )
        record = _record()
        record.status = "failed"
        record.enabled = False
        record.diagnostics = ["startup failed"]
        loader = _loader_stub([], record=record)
        monkeypatch.setattr(
            plugins_module,
            "_plugin_config_row",
            lambda plugin_id: {"enabled": plugin_id == "plug"},
        )
        response = _client(loader).get("/api/plugins")
        assert response.status_code == 200
        rows = {row["id"]: row for row in response.json()}
        assert len(response.json()) == len(rows) == 2
        assert rows["disk-only"]["loaded"] is False
        assert rows["disk-only"]["enabled"] is False
        assert rows["plug"]["version"] == record.manifest.version
        assert rows["plug"]["loaded"] is True
        assert rows["plug"]["enabled"] is True
        assert rows["plug"]["status"] == "failed"
        assert rows["plug"]["diagnostics"] == ["startup failed"]


class TestGetPluginStatusRoute:
    def test_loaded_plugin_reports_runtime_state(self):
        loader = MagicMock()
        loader.get_loaded_plugin.return_value = _record("plug")
        response = _client(loader).get("/api/plugins/plug/status")
        assert response.status_code == 200
        assert response.json() == {
            "id": "plug",
            "loaded": True,
            "enabled": True,
            "status": "active",
            "diagnostics": [],
            "version": "1.2.3",
        }

    def test_on_disk_but_not_loaded(self, tmp_path):
        plugins_dir = tmp_path / "plugins"
        (plugins_dir / "plug").mkdir(parents=True)
        (plugins_dir / "plug" / "plugin.json").write_text(
            "{}",
            encoding="utf-8",
        )
        loader = MagicMock()
        loader.get_loaded_plugin.return_value = None
        with patch(
            "qwenpaw.config.utils.get_plugins_dir",
            return_value=plugins_dir,
        ):
            response = _client(loader).get("/api/plugins/plug/status")
        assert response.json() == {
            "id": "plug",
            "loaded": False,
            "enabled": True,
        }

    def test_unknown_plugin_is_404(self, tmp_path):
        loader = MagicMock()
        loader.get_loaded_plugin.return_value = None
        with patch(
            "qwenpaw.config.utils.get_plugins_dir",
            return_value=tmp_path / "plugins",
        ):
            response = _client(loader).get("/api/plugins/ghost/status")
        assert response.status_code == 404
        assert "ghost" in response.json()["detail"]

    def test_dir_without_manifest_is_404(self, tmp_path):
        plugins_dir = tmp_path / "plugins"
        (plugins_dir / "plug").mkdir(parents=True)
        loader = MagicMock()
        loader.get_loaded_plugin.return_value = None
        with patch(
            "qwenpaw.config.utils.get_plugins_dir",
            return_value=plugins_dir,
        ):
            response = _client(loader).get("/api/plugins/plug/status")
        assert response.status_code == 404


class TestLoaderNotReady:
    """Every mutating route must 503 before the loader exists."""

    def test_install_is_503(self):
        response = _client(None).post(
            "/api/plugins/install",
            json={"source": "/tmp/x"},
        )
        assert response.status_code == 503
        assert "not ready" in response.json()["detail"]

    def test_uninstall_is_503(self):
        response = _client(None).delete("/api/plugins/plug")
        assert response.status_code == 503

    def test_upload_is_503(self):
        response = _client(None).post(
            "/api/plugins/upload",
            files={"file": ("p.zip", _zip_bytes({"plugin.json": "{}"}))},
        )
        assert response.status_code == 503

    async def test_install_source_raises_runtime_error(self):
        with pytest.raises(RuntimeError, match="not ready"):
            await install_plugin_source("/tmp/x", app=_app(None))

    async def test_uninstall_source_raises_runtime_error(self):
        with pytest.raises(RuntimeError, match="not ready"):
            await uninstall_plugin_source("plug", app=_app(None))


# ---------------------------------------------------------------------------
# _load_plugin_with_optional_force_reinstall
# ---------------------------------------------------------------------------


class TestLoadPluginWithOptionalForceReinstall:
    @pytest.mark.parametrize("force", [False, True])
    async def test_delegates_transaction_and_forwards_pawport_flags(
        self,
        tmp_path,
        force,
    ):
        log = []
        loader = _loader_stub(log)
        record = _record()

        async def load(**kwargs):
            if force:
                kwargs["before_force_unload"]("plug")
            assert "after_force_unload" not in kwargs
            assert "after_load" not in kwargs
            return record

        loader.load_plugin_from_path.side_effect = load
        with (
            patch(
                "qwenpaw.config.utils.get_plugins_dir",
                return_value=tmp_path,
            ),
        ):
            result = await _load_plugin_with_optional_force_reinstall(
                loader,
                _request(_app(loader)),
                tmp_path,
                force=force,
                reload_agents=False,
                pawport_owner={"owner": "pawport"},
                recover_incomplete=True,
            )
        assert result is record
        kwargs = loader.load_plugin_from_path.call_args.kwargs
        assert kwargs["source_path"] == tmp_path
        assert kwargs["install_dir"] == tmp_path
        assert kwargs["force"] is force
        assert (kwargs["before_force_unload"] is not None) is force
        assert kwargs["pawport_owner"] == {"owner": "pawport"}
        assert kwargs["recover_incomplete"] is True
        loader.lifecycle.unload.assert_not_awaited()


# ---------------------------------------------------------------------------
# install_plugin_source / uninstall_plugin_source
# ---------------------------------------------------------------------------


class TestInstallPluginSource:
    async def test_local_path_is_resolved_and_loaded(self, tmp_path):
        log: list[str] = []
        loader = _loader_stub(log)
        app = _app(loader)
        with (
            patch(
                "qwenpaw.config.utils.get_plugins_dir",
                return_value=tmp_path,
            ),
        ):
            result = await install_plugin_source(
                f"  {tmp_path}  ",
                app=app,
                force=True,
                reload_agents=False,
            )
        assert result.manifest.id == "plug"
        kwargs = loader.load_plugin_from_path.call_args.kwargs
        assert kwargs["source_path"] == tmp_path
        assert kwargs["force"] is True
        assert kwargs["recover_incomplete"] is False

    async def test_missing_path_raises_file_not_found(self, tmp_path):
        loader = _loader_stub([])
        with pytest.raises(FileNotFoundError, match="Path not found"):
            await install_plugin_source(
                str(tmp_path / "ghost"),
                app=_app(loader),
            )
        loader.load_plugin_from_path.assert_not_called()

    async def test_http_url_downloads_then_extracts(self, tmp_path):
        log: list[str] = []
        loader = _loader_stub(log)
        urls: list[str] = []
        made: list[Path] = []

        async def _fake_download(url, dest):
            urls.append(url)
            dest.write_bytes(_zip_bytes({"plugin.json": '{"id": "p"}'}))

        real_mkdtemp = tempfile.mkdtemp
        seen_at_load: dict[str, Any] = {}

        def _mkdtemp(*args, **kwargs):
            path = Path(real_mkdtemp(*args, **kwargs))
            made.append(path)
            return str(path)

        async def _capture_load(**kwargs):
            source = kwargs["source_path"]
            seen_at_load["path"] = source
            seen_at_load["manifest"] = (source / "plugin.json").read_text(
                encoding="utf-8",
            )
            return _record("p")

        loader.load_plugin_from_path = AsyncMock(side_effect=_capture_load)
        with (
            patch(
                "qwenpaw.config.utils.get_plugins_dir",
                return_value=tmp_path,
            ),
            patch(
                "qwenpaw.app.routers.plugins._async_download",
                new=_fake_download,
            ),
            patch(
                "qwenpaw.app.routers.plugins.tempfile.mkdtemp",
                side_effect=_mkdtemp,
            ),
        ):
            result = await install_plugin_source(
                "https://example.test/p.zip",
                app=_app(loader),
            )
        assert result.manifest.id == "p"
        assert urls == ["https://example.test/p.zip"]
        # the ZIP was extracted into the temp dir and that dir handed to
        # the loader as the install source
        assert seen_at_load["path"] == made[0]
        assert seen_at_load["manifest"] == '{"id": "p"}'
        # the temporary download directory is removed afterwards
        assert not made[0].exists()

    async def test_temp_dir_is_removed_even_when_load_fails(
        self,
        tmp_path,
    ):
        loader = _loader_stub([])

        async def _fake_download(url, dest):
            dest.write_bytes(_zip_bytes({"plugin.json": '{"id": "p"}'}))

        holder: dict[str, Any] = {}

        async def _failing_load(**kwargs):
            holder["source_path"] = kwargs["source_path"]
            raise RuntimeError("load failed")

        loader.load_plugin_from_path = AsyncMock(side_effect=_failing_load)
        made: list[Path] = []
        real_mkdtemp = tempfile.mkdtemp

        def _mkdtemp(*args, **kwargs):
            path = Path(real_mkdtemp(*args, **kwargs))
            made.append(path)
            return str(path)

        with (
            patch(
                "qwenpaw.config.utils.get_plugins_dir",
                return_value=tmp_path,
            ),
            patch(
                "qwenpaw.app.routers.plugins._async_download",
                new=_fake_download,
            ),
            patch(
                "qwenpaw.app.routers.plugins.tempfile.mkdtemp",
                side_effect=_mkdtemp,
            ),
        ):
            with pytest.raises(RuntimeError, match="load failed"):
                await install_plugin_source(
                    "https://example.test/p.zip",
                    app=_app(loader),
                )
        assert holder["source_path"] == made[0]
        assert not made[0].exists()


class TestUninstallPluginSource:
    async def test_failed_plugin_removal_preserves_tool_config(
        self,
        tmp_path,
        monkeypatch,
    ):
        from qwenpaw.plugins import api as plugin_api
        from qwenpaw.plugins.loader import PluginLoader
        from qwenpaw.plugins.registry import PluginRegistry

        monkeypatch.setattr("qwenpaw.constant.WORKING_DIR", tmp_path / "work")
        monkeypatch.setattr(PluginRegistry, "_instance", None)
        names = ["other_plugin_tool", "execute_shell_command"]
        source = tmp_path / "installed-directory"
        source.mkdir()
        (source / "plugin.json").write_text(
            json.dumps(
                {
                    "id": "failed-plugin",
                    "version": "1.0",
                    "meta": {
                        "tool_name": names[0],
                        "tools": [{"name": names[1]}],
                    },
                },
            ),
        )
        settings = {name: {"enabled": True} for name in names}
        cfg = SimpleNamespace(
            tools=SimpleNamespace(builtin_tools=settings.copy()),
        )
        loader = PluginLoader([tmp_path])
        with (
            patch(
                "qwenpaw.config.config.load_agent_config",
                return_value=cfg,
            ),
            patch("qwenpaw.config.config.save_agent_config") as save,
            patch(
                "qwenpaw.plugins.api._remove_tool_config",
                wraps=plugin_api._remove_tool_config,
            ) as remove,
        ):
            await uninstall_plugin_source("failed-plugin", app=_app(loader))
        assert not source.exists()
        assert cfg.tools.builtin_tools == settings
        remove.assert_not_called()
        save.assert_not_called()

    @pytest.mark.parametrize("reload_agents", [False, True])
    async def test_uninstall_uses_lifecycle_without_rebuilding_agents(
        self,
        reload_agents,
    ):
        from qwenpaw.plugins.lifecycle import UnloadMode, UnloadReport

        log = []
        loader = _loader_stub(log)
        report = UnloadReport(plugin_id="plug", mode=UnloadMode.UNINSTALL)

        async def unload(*args, **kwargs):
            log.append("lifecycle.unload")
            return report

        loader.lifecycle.unload.side_effect = unload
        app = _app(loader)
        await uninstall_plugin_source(
            "plug",
            app=app,
            reload_agents=reload_agents,
        )
        loader.lifecycle.unload.assert_awaited_once_with(
            "plug",
            UnloadMode.UNINSTALL,
            delete_files=True,
        )
        assert log == [
            "lifecycle(plug):enter",
            "lifecycle.unload",
            "lifecycle(plug):exit",
        ]
        assert not app.state.multi_agent_manager.mock_calls

    async def test_unknown_plugin_error_comes_from_lifecycle(self):
        loader = _loader_stub([])
        loader.lifecycle.unload.side_effect = KeyError(
            "Plugin 'ghost' not found",
        )
        with pytest.raises(KeyError, match="ghost"):
            await uninstall_plugin_source("ghost", app=_app(loader))
        loader.lifecycle.unload.assert_awaited_once()

    @pytest.mark.parametrize(
        "quiescent,loaded",
        [(False, True), (False, False), (True, True)],
    )
    async def test_incomplete_uninstall_is_not_reported_as_success(
        self,
        quiescent,
        loaded,
    ):
        from qwenpaw.plugins.lifecycle import UnloadMode, UnloadReport

        loader = _loader_stub([], record=_record() if loaded else None)
        report = UnloadReport(
            plugin_id="plug",
            mode=UnloadMode.UNINSTALL,
            quiescent=quiescent,
            needs_restart=True,
        )
        loader.lifecycle.unload = AsyncMock(return_value=report)
        with pytest.raises(plugins_module.UnquiescentUnloadError) as caught:
            await uninstall_plugin_source("plug", app=_app(loader))
        assert caught.value.report is report
        assert caught.value.loaded is loaded


# ---------------------------------------------------------------------------
# install / uninstall / upload routes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("background", [False, True])
def test_dependency_upgrade_apply_response(monkeypatch, background):
    operation = {"id": "operation", "status": "needs_confirmation"}
    completed = {**operation, "status": "succeeded"}
    manager = SimpleNamespace(
        status=Mock(return_value=operation),
        apply=AsyncMock(return_value=completed),
    )
    monkeypatch.setattr(
        plugins_module,
        "_upgrade_manager",
        lambda request: manager,
    )

    with _client() as client:
        response = client.post(
            "/api/plugins/dependency-upgrades/operation/apply",
            params={"background": str(background).lower()},
        )
    assert response.status_code == (202 if background else 200)
    assert response.json() == (operation if background else completed)
    options = {"wait_for_readers": True} if background else {}
    manager.apply.assert_awaited_once_with("operation", **options)


class TestInstallPluginRoute:
    @pytest.mark.parametrize(
        "stage,error,status",
        [
            ("read", http.client.IncompleteRead(b"partial", 10), 400),
            ("open", PermissionError("permission denied"), 500),
            ("write", OSError("disk full"), 500),
        ],
    )
    def test_download_failure_mapping_and_cleanup(
        self,
        tmp_path,
        stage,
        error,
        status,
    ):
        download_dir = tmp_path / "download"
        download_dir.mkdir()
        loader = _loader_stub([])
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.side_effect = [b"partial", b""]
        if stage == "read":
            response.read.side_effect = [b"partial", error]
        file = MagicMock()
        file.__enter__.return_value = file
        file.write.side_effect = error if stage == "write" else None
        with (
            patch(
                "qwenpaw.app.routers.plugins.tempfile.mkdtemp",
                return_value=str(download_dir),
            ),
            patch(
                "qwenpaw.app.routers.plugins.urllib.request.urlopen",
                return_value=response,
            ),
            patch(
                "qwenpaw.app.routers.plugins.open",
                return_value=file,
                side_effect=error if stage == "open" else None,
            ),
        ):
            result = _client(loader).post(
                "/api/plugins/install",
                json={"source": "https://example.test/p.zip"},
            )
        prefix = (
            "Plugin download failed"
            if status == 400
            else "Plugin installation failed"
        )
        assert result.status_code == status
        assert result.json() == {"detail": f"{prefix}: {error}"}
        loader.load_plugin_from_path.assert_not_called()
        assert not download_dir.exists()

    @pytest.mark.parametrize(
        "diagnostics",
        [[], ["Existing files preserved at: /plugins/.plug.bak"]],
    )
    def test_success_payload(self, tmp_path, diagnostics):
        loader = _loader_stub([])
        record = _record("plug")
        record.diagnostics = diagnostics
        with patch(
            "qwenpaw.app.routers.plugins.install_plugin_source",
            new=AsyncMock(return_value=record),
        ):
            response = _client(loader).post(
                "/api/plugins/install",
                json={"source": str(tmp_path), "force": True},
            )
        assert response.status_code == 200
        assert response.json() == {
            "id": "plug",
            "name": "plug display name",
            "version": "1.2.3",
            "description": "desc",
            "author": "auth",
            "loaded": True,
            "status": "active",
            "enabled": True,
            "diagnostics": diagnostics,
            "message": "Plugin 'plug display name' installation: active.",
            "installation_origin": None,
        }

    @pytest.mark.parametrize(
        "error,status",
        [
            (ValueError("dup"), 409),
            (FileNotFoundError("gone"), 400),
            (RuntimeError("not ready"), 400),
            (OSError("disk"), 500),
        ],
    )
    def test_error_mapping(self, error, status):
        loader = _loader_stub([])
        with patch(
            "qwenpaw.app.routers.plugins.install_plugin_source",
            new=AsyncMock(side_effect=error),
        ):
            response = _client(loader).post(
                "/api/plugins/install",
                json={"source": "/tmp/x"},
            )
        assert response.status_code == status
        assert str(error) in response.json()["detail"]

    def test_http_exception_is_reraised_unchanged(self):
        loader = _loader_stub([])
        with patch(
            "qwenpaw.app.routers.plugins.install_plugin_source",
            new=AsyncMock(
                side_effect=HTTPException(status_code=418, detail="teapot"),
            ),
        ):
            response = _client(loader).post(
                "/api/plugins/install",
                json={"source": "/tmp/x"},
            )
        assert response.status_code == 418
        assert response.json()["detail"] == "teapot"

    async def test_source_helper_is_called_with_request_app(self):
        app = _app(_loader_stub([]))
        seen: dict[str, Any] = {}

        async def _fake(source, *, app, **kwargs):
            seen["source"] = source
            seen["app"] = app
            seen.update(kwargs)
            return _record("plug")

        with patch(
            "qwenpaw.app.routers.plugins.install_plugin_source",
            new=_fake,
        ):
            await install_plugin(
                plugins_module.InstallPluginRequest(
                    source="/tmp/x",
                    force=True,
                ),
                _request(app),
            )
        assert seen["source"] == "/tmp/x"
        assert seen["force"] is True
        assert seen["app"] is app
        assert sorted(seen) == ["app", "force", "source"]


class TestSetPluginEnabledRoute:
    @staticmethod
    def _disable_loader(
        monkeypatch,
        tmp_path,
        *,
        enabled=True,
        loaded=True,
        quiescent=True,
    ):
        from qwenpaw.plugins.lifecycle import UnloadMode, UnloadReport

        plugin_dir = tmp_path / "plug"
        plugin_dir.mkdir()
        (plugin_dir / "plugin.json").write_text("{}", encoding="utf-8")
        monkeypatch.setattr(
            "qwenpaw.config.utils.get_plugins_dir",
            lambda: tmp_path,
        )
        settings = {"enabled": enabled}
        monkeypatch.setattr(
            plugins_module,
            "_plugin_config_row",
            lambda _id: settings,
        )
        loader = _loader_stub([], record=_record() if loaded else None)

        async def disable(plugin_id, requested_enabled):
            assert plugin_id == "plug"
            assert requested_enabled is False
            if quiescent:
                settings["enabled"] = False
                loader.get_loaded_plugin.return_value = None
            return UnloadReport(
                plugin_id=plugin_id,
                mode=UnloadMode.UNLOAD,
                clean=quiescent,
                quiescent=quiescent,
                needs_restart=not quiescent,
                errors=[] if quiescent else ["connection still alive"],
            )

        loader.lifecycle.set_enabled = AsyncMock(side_effect=disable)
        return loader, settings

    def test_disable_and_repeat_report_persisted_disabled_state(
        self,
        monkeypatch,
        tmp_path,
    ):
        loader, settings = self._disable_loader(
            monkeypatch,
            tmp_path,
        )
        client = _client(loader)
        for _ in range(2):
            response = client.post(
                "/api/plugins/plug/enabled",
                json={"enabled": False},
            )
            assert response.status_code == 200
            assert settings["enabled"] is False
            payload = response.json()
            assert payload["enabled"] is False
            assert payload["loaded"] is False
            assert payload["clean"] and payload["quiescent"]
        assert loader.lifecycle.set_enabled.await_count == 2

    @pytest.mark.parametrize(
        "persisted_enabled,loaded",
        [(True, False), (False, True)],
    )
    def test_failed_disable_reports_settings_and_loaded_state_separately(
        self,
        monkeypatch,
        tmp_path,
        persisted_enabled,
        loaded,
    ):
        loader, settings = self._disable_loader(
            monkeypatch,
            tmp_path,
            enabled=persisted_enabled,
            loaded=loaded,
            quiescent=False,
        )
        response = _client(loader).post(
            "/api/plugins/plug/enabled",
            json={"enabled": False},
        )
        assert response.status_code == 409
        assert settings["enabled"] is persisted_enabled
        detail = response.json()["detail"]
        assert detail["enabled"] is persisted_enabled
        assert detail["loaded"] is loaded
        assert not detail["quiescent"]
        assert detail["needs_restart"]
        loader.lifecycle.set_enabled.assert_awaited_once_with("plug", False)


class TestUninstallPluginRoute:
    @pytest.mark.parametrize("endpoint", ["plugins", "pawapps"])
    @pytest.mark.parametrize("interrupt_tasks", [False, True])
    def test_busy_response_preserves_explicit_interrupt_option(
        self,
        endpoint,
        interrupt_tasks,
    ):
        from qwenpaw.plugins.activity import PluginBusyError

        loader = _loader_stub([], record=_record())
        error = PluginBusyError("plug", 1, can_interrupt=not interrupt_tasks)
        loader.lifecycle.unload.side_effect = error
        response = _client(loader).delete(
            f"/api/{endpoint}/plug"
            f"?interrupt_tasks={str(interrupt_tasks).lower()}",
        )
        assert response.status_code == 409
        assert response.json()["detail"] == error.detail
        assert (
            loader.lifecycle.unload.call_args.kwargs.get(
                "interrupt_tasks",
                False,
            )
            is interrupt_tasks
        )

    @pytest.mark.parametrize(
        "endpoint,kind",
        [("plugins", "Plugin"), ("pawapps", "PawApp")],
    )
    def test_stopped_but_unclean_uninstall_returns_failure(
        self,
        endpoint,
        kind,
    ):
        from qwenpaw.plugins.lifecycle import UnloadMode, UnloadReport

        loader = _loader_stub([])
        loader.lifecycle.unload = AsyncMock(
            return_value=UnloadReport(
                plugin_id="plug",
                mode=UnloadMode.UNINSTALL,
                clean=False,
                quiescent=True,
                needs_restart=False,
                errors=["agent.json: permission denied"],
            ),
        )
        response = _client(loader).delete(f"/api/{endpoint}/plug")
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["clean"] is False
        assert detail["quiescent"] is True
        assert detail["loaded"] is False
        assert detail["needs_restart"] is False
        assert detail["errors"] == ["agent.json: permission denied"]
        assert detail["message"].startswith(f"{kind} 'plug'")
        assert "success" not in detail["message"].lower()

    @pytest.mark.parametrize("quiescent,loaded", [(False, True), (True, True)])
    def test_incomplete_lifecycle_result_returns_structured_409(
        self,
        quiescent,
        loaded,
    ):
        from qwenpaw.plugins.lifecycle import UnloadMode, UnloadReport

        loader = _loader_stub([], record=_record() if loaded else None)
        loader.lifecycle.unload = AsyncMock(
            return_value=UnloadReport(
                plugin_id="plug",
                mode=UnloadMode.UNINSTALL,
                clean=False,
                quiescent=quiescent,
                needs_restart=True,
                errors=["connection still alive"],
            ),
        )
        response = _client(loader).delete("/api/plugins/plug")
        assert response.status_code == 409
        assert response.json()["detail"] == {
            "id": "plug",
            "loaded": loaded,
            "clean": False,
            "quiescent": quiescent,
            "needs_restart": True,
            "errors": ["connection still alive"],
            "message": (
                "Plugin 'plug' cleanup is incomplete."
                if quiescent
                else "Plugin 'plug' did not go quiescent."
            ),
        }

    @pytest.mark.p1
    @pytest.mark.parametrize(
        "method,endpoint,kind",
        [
            ("delete", "plugins/plug", "Plugin"),
            ("post", "plugins/plug/unload", "Plugin"),
            ("delete", "pawapps/plug", "PawApp"),
        ],
    )
    @pytest.mark.parametrize("loaded", [False, True])
    @pytest.mark.parametrize("memory_in_use", [False, True])
    def test_memory_conflict_is_classified_by_type(
        self,
        monkeypatch,
        tmp_path,
        method,
        endpoint,
        kind,
        loaded,
        memory_in_use,
    ):
        from qwenpaw.plugins.registry import MemoryBackendInUseError

        monkeypatch.setattr(
            "qwenpaw.app.routers.pawapps._get_apps_dir",
            lambda: tmp_path,
        )
        error = (
            MemoryBackendInUseError("backend still has active users")
            if memory_in_use
            else RuntimeError("memory backend is in use")
        )
        loader = _loader_stub([], record=_record() if loaded else None)
        loader.lifecycle.unload.side_effect = error
        client = _client(loader, raise_server_exceptions=False)
        response = client.request(method, f"/api/{endpoint}")
        assert response.status_code == (409 if memory_in_use else 500)
        if memory_in_use:
            assert response.json()["detail"] == {
                "id": "plug",
                "loaded": loaded,
                "clean": False,
                "quiescent": False,
                "needs_restart": True,
                "errors": [str(error)],
                "message": f"{kind} 'plug': {error}",
            }
        assert (loader.get_loaded_plugin("plug") is not None) is loaded
        loader.lifecycle.unload.assert_awaited_once()

    def test_busy_market_provider_returns_409(self):
        from qwenpaw.market.registry import MarketProviderBusyError

        loader = _loader_stub([], record=_record())
        loader.lifecycle.unload.side_effect = MarketProviderBusyError(
            "Hub plugin 'plug' is in use; please retry later",
        )
        response = _client(loader).delete("/api/plugins/plug")
        assert response.status_code == 409
        assert "please retry later" in response.json()["detail"]

    def test_success_payload(self):
        loader = _loader_stub([])
        with patch(
            "qwenpaw.app.routers.plugins.uninstall_plugin_source",
            new=AsyncMock(return_value=None),
        ):
            response = _client(loader).delete("/api/plugins/plug")
        assert response.status_code == 200
        assert response.json() == {
            "id": "plug",
            "message": "Plugin 'plug' uninstalled successfully.",
        }

    def test_unknown_plugin_is_404(self):
        loader = _loader_stub([])
        with patch(
            "qwenpaw.app.routers.plugins.uninstall_plugin_source",
            new=AsyncMock(
                side_effect=KeyError("Plugin 'ghost' is not loaded."),
            ),
        ):
            response = _client(loader).delete("/api/plugins/ghost")
        assert response.status_code == 404
        assert "ghost" in response.json()["detail"]

    def test_unexpected_error_is_500(self, caplog):
        loader = _loader_stub([])
        with patch(
            "qwenpaw.app.routers.plugins.uninstall_plugin_source",
            new=AsyncMock(side_effect=RuntimeError("disk on fire")),
        ):
            response = _client(loader).delete("/api/plugins/plug")
        assert response.status_code == 500
        assert "disk on fire" in response.json()["detail"]


class TestHarnessRuntimeReview:
    CODEX = Path(__file__).resolve().parents[4] / "plugins/harness/codex"

    @staticmethod
    def _prepare(tmp_path, monkeypatch, needs_cli=True, satisfied=False):
        from qwenpaw.plugins.architecture import PluginManifest

        def read(path):
            manifest = path / "plugin.json"
            return manifest, PluginManifest.model_validate_json(
                manifest.read_text(encoding="utf-8"),
            )

        for target, result in (
            ("harness_migration.needs_codex_cli", needs_cli),
            ("dependency_gate.is_requirement_satisfied", satisfied),
        ):
            monkeypatch.setattr(
                "qwenpaw.plugins." + target,
                lambda *_, result=result: result,
            )
        loader = _loader_stub([])
        loader.read_source_manifest.side_effect = read
        loader.find_installed_plugin_dir.return_value = tmp_path
        return loader, _client(loader)

    @pytest.mark.parametrize(
        "needs_cli,satisfied,notice",
        [(False, False, False), (True, True, False), (True, False, True)],
    )
    def test_review_precedes_install_even_for_renamed_zip(
        self,
        tmp_path,
        monkeypatch,
        needs_cli,
        satisfied,
        notice,
    ):
        loader, client = self._prepare(
            tmp_path,
            monkeypatch,
            needs_cli,
            satisfied,
        )
        manifest = (self.CODEX / "plugin.json").read_text("utf-8")
        payload = _zip_bytes({"plugin.json": manifest})

        def upload(review):
            return client.post(
                "/api/plugins/upload",
                files={"file": ("renamed.zip", payload, "application/zip")},
                headers={"X-QwenPaw-Runtime-Review": review},
            )

        response = upload("check")
        if notice:
            assert response.status_code == 409
            detail = response.json()["detail"]
            assert detail["code"] == "HARNESS_RUNTIME_CONFIRMATION_REQUIRED"
            assert detail["runtime"] == "codex"
            loader.load_plugin_from_path.assert_not_awaited()
            response = upload("codex")
        assert response.status_code == 200, response.text
        loader.load_plugin_from_path.assert_awaited_once()

    def test_codex_install_and_repair_wait_for_confirmation(
        self,
        tmp_path,
        monkeypatch,
    ):
        from qwenpaw.plugins import download_catalog, harness_migration

        loader, client = self._prepare(tmp_path, monkeypatch)
        for name in harness_migration._CODEX_FILES:
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            if name == harness_migration._CODEX_FRONTEND:
                (tmp_path / name).write_text("export {};")
            else:
                shutil.copyfile(self.CODEX / name, tmp_path / name)
        monkeypatch.setattr(harness_migration, "_CODEX_BUNDLE", tmp_path)
        monkeypatch.setattr(
            download_catalog,
            "_build_remote_plugin_catalog",
            lambda: {"plugins": []},
        )
        [entry] = [
            row
            for row in download_catalog.build_plugin_catalog()["plugins"]
            if row["plugin_id"] == "qwenpaw-harness-codex"
        ]
        assert entry["kind"] == "harness"
        assert entry["install_url"] == "bundled:qwenpaw-harness-codex"
        for route, body in (
            ("install", {"source": entry["install_url"]}),
            ("install", {"source": str(tmp_path), "force": True}),
            ("qwenpaw-harness-codex/repair-dependencies", None),
        ):
            response = client.post(
                "/api/plugins/" + route,
                json=body,
                headers={"X-QwenPaw-Runtime-Review": "check"},
            )
            assert response.status_code == 409, response.text
            assert response.json()["detail"]["runtime"] == "codex"
        loader.load_plugin_from_path.assert_not_awaited()
        loader.repair_dependencies.assert_not_called()


class TestUploadPluginRoute:
    @pytest.mark.parametrize(
        "diagnostics",
        [[], ["Existing files preserved at: /plugins/.plug.bak"]],
    )
    def test_success_payload(self, diagnostics):
        loader = _loader_stub([])
        record = _record("plug")
        record.diagnostics = diagnostics
        payload = _zip_bytes({"plugin.json": '{"id": "p"}'})
        with patch(
            "qwenpaw.app.routers.plugins."
            "_load_plugin_with_optional_force_reinstall",
            new=AsyncMock(return_value=record),
        ):
            response = _client(loader).post(
                "/api/plugins/upload?force=true",
                files={"file": ("plug.zip", payload, "application/zip")},
            )
        assert response.status_code == 200
        assert response.json()["id"] == "plug"
        assert response.json()["loaded"] is True
        assert response.json()["diagnostics"] == diagnostics

    def test_non_zip_filename_is_400(self):
        loader = _loader_stub([])
        response = _client(loader).post(
            "/api/plugins/upload",
            files={"file": ("plug.tar", b"nope")},
        )
        assert response.status_code == 400
        assert ".zip" in response.json()["detail"]

    async def test_empty_filename_is_rejected(self):
        """Probed at the handler: the multipart layer answers 422 for an
        empty filename before ``upload_plugin`` ever runs."""
        loader = _loader_stub([])
        upload = MagicMock()
        upload.filename = ""
        with pytest.raises(HTTPException) as exc_info:
            await upload_plugin(_request(_app(loader)), upload)
        assert exc_info.value.status_code == 400
        assert ".zip" in exc_info.value.detail

    def test_zip_slip_is_409(self):
        loader = _loader_stub([])
        payload = _zip_bytes({"../escape.txt": "evil"})
        with patch(
            "qwenpaw.app.routers.plugins._extract_plugin_zip_bytes",
            side_effect=ValueError("Zip Slip detected"),
        ):
            response = _client(loader).post(
                "/api/plugins/upload",
                files={"file": ("plug.zip", payload)},
            )
        assert response.status_code == 409
        assert "Zip Slip" in response.json()["detail"]

    def test_missing_manifest_is_400(self):
        loader = _loader_stub([])
        with patch(
            "qwenpaw.app.routers.plugins._extract_plugin_zip_bytes",
            side_effect=FileNotFoundError("no plugin.json"),
        ):
            response = _client(loader).post(
                "/api/plugins/upload",
                files={"file": ("plug.zip", _zip_bytes({"a.txt": "A"}))},
            )
        assert response.status_code == 400

    def test_manifest_without_entry_is_400(self, tmp_path, monkeypatch):
        monkeypatch.setattr(tempfile, "mkdtemp", lambda: str(tmp_path))
        from qwenpaw.plugins.loader import PluginLoader
        from qwenpaw.plugins.python_backend import PythonBackend

        async def validate_source(loader, request, source_path, **kwargs):
            # Real disk manifest reader and backend entry validator; no error stub.
            _, manifest = PluginLoader.__new__(
                PluginLoader,
            ).read_source_manifest(
                source_path,
            )
            PythonBackend.validate_entry_points(
                manifest.id,
                source_path / manifest.entry.backend
                if manifest.entry.backend
                else None,
                source_path / manifest.entry.frontend
                if manifest.entry.frontend
                else None,
            )
            pytest.fail("Entry-less manifest was accepted")

        payload = _zip_bytes(
            {
                "plugin.json": json.dumps(
                    {
                        "id": "no-entry",
                        "name": "No entry",
                        "version": "1.0.0",
                        "entry": {},
                    },
                ),
            },
        )
        with patch(
            "qwenpaw.app.routers.plugins."
            "_load_plugin_with_optional_force_reinstall",
            new=validate_source,
        ):
            response = _client(_loader_stub([])).post(
                "/api/plugins/upload",
                files={"file": ("no-entry.zip", payload, "application/zip")},
            )
        assert response.status_code == 400
        assert "no entry points declared" in response.json()["detail"]

    def test_unexpected_error_is_500(self):
        loader = _loader_stub([])
        with patch(
            "qwenpaw.app.routers.plugins._extract_plugin_zip_bytes",
            side_effect=OSError("disk full"),
        ):
            response = _client(loader).post(
                "/api/plugins/upload",
                files={"file": ("plug.zip", _zip_bytes({"a.txt": "A"}))},
            )
        assert response.status_code == 500
        assert "disk full" in response.json()["detail"]

    def test_http_exception_is_reraised_unchanged(self):
        loader = _loader_stub([])
        with patch(
            "qwenpaw.app.routers.plugins._extract_plugin_zip_bytes",
            side_effect=HTTPException(status_code=418, detail="teapot"),
        ):
            response = _client(loader).post(
                "/api/plugins/upload",
                files={"file": ("plug.zip", _zip_bytes({"a.txt": "A"}))},
            )
        assert response.status_code == 418


# ---------------------------------------------------------------------------
# search_market_plugins
# ---------------------------------------------------------------------------


class _FakeHttpxResponse:
    def __init__(self, payload: Any = None, status_error: Exception = None):
        self._payload = payload
        self._status_error = status_error

    def raise_for_status(self) -> None:
        if self._status_error is not None:
            raise self._status_error

    def json(self) -> Any:
        return self._payload


class _FakeAsyncClient:
    last: dict[str, Any] = {}

    def __init__(self, timeout=None):
        _FakeAsyncClient.last["timeout"] = timeout
        self._response = _FakeAsyncClient.response

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None:
        return None

    async def get(self, url, params=None):
        _FakeAsyncClient.last["url"] = url
        _FakeAsyncClient.last["params"] = params
        return self._response


class TestSearchMarketPlugins:
    def setup_method(self):
        _FakeAsyncClient.last = {}
        _FakeAsyncClient.response = _FakeHttpxResponse(payload={"ok": True})

    async def test_defaults_only_send_paging(self):
        with patch("httpx.AsyncClient", _FakeAsyncClient):
            result = await search_market_plugins()
        assert result == {"ok": True}
        assert _FakeAsyncClient.last["timeout"] == 15
        assert _FakeAsyncClient.last["url"] == (
            "https://platform.agentscope.io/openapi/v1/plugins"
        )
        assert _FakeAsyncClient.last["params"] == {
            "page_number": 1,
            "page_size": 20,
        }

    async def test_all_filters_are_forwarded(self):
        with patch("httpx.AsyncClient", _FakeAsyncClient):
            await search_market_plugins(
                page_number=3,
                page_size=5,
                search="git",
                category="dev",
                sort_by="stars",
                is_featured=True,
                is_trending=False,
            )
        assert _FakeAsyncClient.last["params"] == {
            "page_number": 3,
            "page_size": 5,
            "search": "git",
            "category": "dev",
            "sort_by": "stars",
            "is_featured": True,
            "is_trending": False,
        }

    async def test_empty_strings_are_not_forwarded(self):
        with patch("httpx.AsyncClient", _FakeAsyncClient):
            await search_market_plugins(search="", category="", sort_by="")
        assert _FakeAsyncClient.last["params"] == {
            "page_number": 1,
            "page_size": 20,
        }

    async def test_upstream_error_status_is_502(self, caplog):
        _FakeAsyncClient.response = _FakeHttpxResponse(
            status_error=RuntimeError("500 Server Error"),
        )
        with patch("httpx.AsyncClient", _FakeAsyncClient):
            with pytest.raises(HTTPException) as exc_info:
                await search_market_plugins()
        assert exc_info.value.status_code == 502
        assert "500 Server Error" in exc_info.value.detail
        assert "Plugin market search failed" in caplog.text

    async def test_transport_failure_is_502(self):
        class _Boom:
            def __init__(self, timeout=None):
                pass

            async def __aenter__(self):
                raise OSError("connection refused")

            async def __aexit__(self, *exc):
                return None

        with patch("httpx.AsyncClient", _Boom):
            with pytest.raises(HTTPException) as exc_info:
                await search_market_plugins()
        assert exc_info.value.status_code == 502
        assert "connection refused" in exc_info.value.detail


# ---------------------------------------------------------------------------
# remaining branches
# ---------------------------------------------------------------------------


class TestResidualBranches:
    async def test_catalog_route_proxies_the_fetcher(self):
        with patch(
            "qwenpaw.plugins.download_catalog.fetch_plugin_catalog_async",
            new=AsyncMock(return_value={"plugins": [{"id": "a"}]}),
        ) as fetch:
            assert await plugins_module.get_plugin_catalog() == {
                "plugins": [{"id": "a"}],
            }
        fetch.assert_awaited_once_with()

    async def test_ui_file_uses_the_loaded_record_source_path(
        self,
        tmp_path,
    ):
        (tmp_path / "ui").mkdir()
        asset = tmp_path / "ui" / "app.js"
        asset.write_text("console.log(1)", encoding="utf-8")
        loader = MagicMock()
        loader.get_loaded_plugin.return_value = _record("plug")
        loader.get_loaded_plugin.return_value.source_path = tmp_path
        response = await plugins_module.serve_plugin_ui_file(
            "plug",
            "ui/app.js",
            _request(_app(loader)),
        )
        assert Path(response.path) == asset
        assert response.media_type == "application/javascript"
        assert response.headers["Cache-Control"] == "no-cache"

    async def test_ui_file_serves_unknown_extensions(
        self,
        tmp_path,
    ):
        asset = tmp_path / "data.unknownext"
        asset.write_bytes(b"\x00\x01")
        loader = MagicMock()
        record = _record("plug")
        record.source_path = tmp_path
        loader.get_loaded_plugin.return_value = record
        response = await plugins_module.serve_plugin_ui_file(
            "plug",
            "data.unknownext",
            _request(_app(loader)),
        )
        assert Path(response.path) == asset
        assert response.headers["Cache-Control"] == "no-cache"


class TestPublicPluginAndFileContracts:
    def test_disk_pawapp_is_pending_only_during_startup(
        self,
        tmp_path,
        monkeypatch,
    ):
        from qwenpaw.plugins.settings import record_plugin_uninstall

        monkeypatch.setattr(
            "qwenpaw.config.utils.get_plugins_dir",
            lambda: tmp_path,
        )
        source = tmp_path / "creator"
        source.mkdir()
        (source / "plugin.json").write_text(
            json.dumps(
                {
                    "id": "creator",
                    "name": "Creator",
                    "version": "1.0.0",
                    "type": "app",
                    "entry": {"frontend": "ui/index.js"},
                    "meta": {"pawapp": {"entry_page": "/apps/creator"}},
                },
            ),
            encoding="utf-8",
        )
        client = _client(_loader_stub([]))
        client.app.state.pawapp_scan_pending = True
        url = "/api/frontend_plugin?pawapp_id=creator"

        assert client.get("/api/pawapps").json()["apps"][0]["id"] == "creator"
        assert client.get("/api/frontend_plugin").json() == []
        pending = client.get(url)
        assert pending.status_code == 503
        assert pending.json()["detail"]["code"] == "PAWAPP_DISCOVERING"

        client.app.state.pawapp_scan_pending = False
        assert client.get(url).json() == []

        client.app.state.pawapp_scan_pending = True
        record_plugin_uninstall("creator", plugins_dir=tmp_path)
        assert client.get(url).json() == []

    @pytest.mark.parametrize("records", [False, True])
    def test_frontend_list_contract(self, records):
        loader = _loader_stub([], record=_record() if records else None)
        response = _client(loader).get("/api/frontend_plugin")
        assert response.status_code == 200
        payload = response.json()
        assert isinstance(payload, list)
        assert len(payload) == int(records)
        for item in payload:
            assert isinstance(item.get("id"), str) and item["id"]
            assert isinstance(item.get("name"), str) and item["name"]

    def test_frontend_list_reports_declared_sdk(self):
        record = _record()
        record.manifest.sdk = {
            "version": "1.2.0",
            "capabilities": ["themeTokens"],
        }
        response = _client(_loader_stub([], record=record)).get(
            "/api/frontend_plugin",
        )
        assert response.status_code == 200
        item = response.json()[0]
        assert item["sdk_version"] == "1.2.0"
        assert item["sdk_capabilities"] == ["themeTokens"]

    def test_frontend_list_normalises_a_malformed_sdk_declaration(
        self,
        tmp_path,
    ):
        plugins = tmp_path / "plugins"
        plugins.mkdir()
        (plugins / "odd").mkdir()
        (plugins / "odd" / "plugin.json").write_text(
            json.dumps(
                {
                    "id": "odd",
                    "name": "Odd",
                    "version": "1.0.0",
                    "entry": {"frontend": "ui/index.js"},
                    "sdk": {
                        "version": "1.2.0",
                        "capabilities": "themeTokens",
                    },
                },
            ),
            encoding="utf-8",
        )
        with patch(
            "qwenpaw.config.utils.get_plugins_dir",
            return_value=plugins,
        ):
            response = _client(None).get("/api/frontend_plugin")
        assert response.status_code == 200
        item = response.json()[0]
        # A malformed declaration is not forwarded at all: the loader would
        # reject it, so the disk fallback reports "not declared" instead of
        # expanding the bare string into one entry per character.
        assert item["sdk_capabilities"] == []
        assert item["sdk_version"] is None

    @pytest.mark.parametrize("version", ["1.2.0rc1", "1.2.0.dev1"])
    def test_frontend_list_rejects_incompatible_prerelease_on_disk(
        self,
        tmp_path,
        version,
    ):
        """A pre-release below 1.2.0 may not carry `themeTokens`.

        The loader rejects that combination, so the disk fallback must reach
        the same verdict instead of forwarding it for the console to judge.
        """
        plugins = tmp_path / "plugins"
        plugins.mkdir()
        (plugins / "pre").mkdir()
        (plugins / "pre" / "plugin.json").write_text(
            json.dumps(
                {
                    "id": "pre",
                    "name": "Pre",
                    "version": "1.0.0",
                    "entry": {"frontend": "ui/index.js"},
                    "sdk": {
                        "version": version,
                        "capabilities": ["themeTokens"],
                    },
                },
            ),
            encoding="utf-8",
        )
        with patch(
            "qwenpaw.config.utils.get_plugins_dir",
            return_value=plugins,
        ):
            response = _client(None).get("/api/frontend_plugin")
        assert response.status_code == 200
        item = response.json()[0]
        assert item["sdk_version"] is None
        assert item["sdk_capabilities"] == []

    def test_frontend_list_keeps_a_prerelease_without_extended_capabilities(
        self,
        tmp_path,
    ):
        """Only the incompatible combination is downgraded, not pre-releases."""
        plugins = tmp_path / "plugins"
        plugins.mkdir()
        (plugins / "pre").mkdir()
        (plugins / "pre" / "plugin.json").write_text(
            json.dumps(
                {
                    "id": "pre",
                    "name": "Pre",
                    "version": "1.0.0",
                    "entry": {"frontend": "ui/index.js"},
                    "sdk": {"version": "1.2.0rc1", "capabilities": []},
                },
            ),
            encoding="utf-8",
        )
        with patch(
            "qwenpaw.config.utils.get_plugins_dir",
            return_value=plugins,
        ):
            response = _client(None).get("/api/frontend_plugin")
        assert response.status_code == 200
        item = response.json()[0]
        assert item["sdk_version"] == "1.2.0rc1"
        assert item["sdk_capabilities"] == []

    def test_frontend_list_applies_the_same_check_when_loaded(self):
        record = _record()
        record.manifest.sdk = {
            "version": "1.2.0rc1",
            "capabilities": ["themeTokens"],
        }
        response = _client(_loader_stub([], record=record)).get(
            "/api/frontend_plugin",
        )
        assert response.status_code == 200
        item = response.json()[0]
        assert item["sdk_version"] is None
        assert item["sdk_capabilities"] == []

    @pytest.mark.parametrize("surface", ["loaded", "disk"])
    def test_frontend_list_keeps_a_legacy_storage_declaration(
        self,
        tmp_path,
        surface,
    ):
        """A valid `legacy_storage` manifest must still declare `themeTokens`.

        ``_sdk_declaration`` called ``validate_sdk`` without the plugin id, so
        ``validate_sources`` compared the legacy path against ``None`` and
        rejected every declaration that carried one. The declaration was
        silently downgraded to "not declared", and ``overrideTokens`` refused
        roles such as ``accent`` for a manifest the loader had accepted.
        """
        sdk = {
            "version": "1.2.0",
            "capabilities": ["themeTokens"],
            "legacy_storage": {"custom": "plug/data"},
        }
        if surface == "loaded":
            record = _record()
            record.manifest.sdk = sdk
            response = _client(_loader_stub([], record=record)).get(
                "/api/frontend_plugin",
            )
        else:
            plugins = tmp_path / "plugins"
            plugins.mkdir()
            (plugins / "plug").mkdir()
            (plugins / "plug" / "plugin.json").write_text(
                json.dumps(
                    {
                        "id": "plug",
                        "name": "Plug",
                        "version": "1.0.0",
                        "entry": {"frontend": "ui/index.js"},
                        "sdk": sdk,
                    },
                ),
                encoding="utf-8",
            )
            with patch(
                "qwenpaw.config.utils.get_plugins_dir",
                return_value=plugins,
            ):
                response = _client(None).get("/api/frontend_plugin")
        assert response.status_code == 200
        item = response.json()[0]
        assert item["sdk_version"] == "1.2.0"
        assert item["sdk_capabilities"] == ["themeTokens"]

    def test_frontend_startup_tracks_activation_beyond_discovery(self):
        client = _client()
        state = client.app.state
        state.frontend_plugins_pending = True
        url = "/api/frontend_plugin?startup=1"
        with patch(
            "qwenpaw.app.routers.frontend_plugin._disk_frontends",
            return_value=[],
        ):
            assert client.get(url).json() == {"plugins": [], "pending": True}

        state.plugin_loader = _loader_stub([])
        assert client.get(url).json() == {"plugins": [], "pending": True}
        record = _record()
        record.status = "registered"
        state.plugin_loader = _loader_stub([], record=record)
        state.pawapp_scan_pending = False
        snapshot = client.get(url).json()
        assert snapshot["pending"] is True
        assert snapshot["plugins"][0]["status"] == "registered"

        record.status = "active"
        state.frontend_plugins_pending = False
        plugins = client.get("/api/frontend_plugin").json()
        assert plugins[0]["status"] == "active"
        assert client.get(url).json() == {"plugins": plugins, "pending": False}

    @pytest.mark.parametrize("endpoint", ["plugins", "frontend_plugin"])
    def test_unknown_plugin_file_is_404(self, endpoint):
        response = _client(_loader_stub([])).get(
            f"/api/{endpoint}/ghost/files/main.js",
        )
        assert response.status_code == 404
        if endpoint == "frontend_plugin":
            assert (
                response.json()["detail"] == "Plugin frontend is unavailable"
            )
        else:
            assert "not found" in response.text.lower()

    def test_existing_plugin_file_guards(self, tmp_path):
        from qwenpaw.plugins.architecture import PluginManifest

        source = tmp_path / "plug"
        source.mkdir()
        manifest_data = {
            "id": "plug",
            "name": "Plugin",
            "version": "1.0.0",
            "entry": {"frontend": "main.js"},
        }
        (source / "plugin.json").write_text(json.dumps(manifest_data))
        (source / "main.js").write_text("console.log(1)")
        record = _record()
        record.manifest = PluginManifest.from_dict(manifest_data)
        record.source_path = source
        client = _client(_loader_stub([], record=record))
        response = client.get("/api/plugins/plug/files/main.js")
        assert response.status_code == 200
        assert response.text == "console.log(1)"
        response = client.get(
            "/api/plugins/plug/files/%2e%2e/%2e%2e/%2e%2e/etc/passwd",
        )
        assert response.status_code == 403
        assert response.json()["detail"] == "Access denied"
        assert "root:" not in response.text
        response = client.get("/api/plugins/plug/files/no-such-asset.js")
        assert response.status_code == 404
        assert "File not found" in response.json()["detail"]

    def test_invalid_install_source_is_400(self, tmp_path):
        response = _client(_loader_stub([])).post(
            "/api/plugins/install",
            json={"source": str(tmp_path / "missing"), "force": False},
        )
        assert response.status_code == 400
        assert "Path not found" in response.json()["detail"]
