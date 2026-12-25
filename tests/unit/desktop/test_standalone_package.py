"""Exercise the stock ZIP upload route with the shipped macOS executable."""
import platform
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from qwenpaw.app.routers.plugins import router
from qwenpaw.plugins.testing import PluginTestHost


@pytest.mark.skipif(
    sys.platform != "darwin"
    or int(platform.mac_ver()[0].split(".")[0] or 0) < 14,
    reason="the shipped recorder requires macOS 14+",
)
async def test_uploaded_recorder_is_available_through_reload(tmp_path):
    repo = Path(__file__).resolve().parents[3]
    plugin = "record-and-replay"
    dist = tmp_path / "dist"
    subprocess.run(
        [
            sys.executable,
            str(repo / "scripts/pack/generate_plugin_metadata.py"),
            "--plugins-root",
            str(repo / "plugins"),
            "--only",
            plugin,
            "--dist",
            str(dist),
        ],
        check=True,
    )
    (archive,) = (dist / "bundle" / plugin).glob("*.zip")
    async with PluginTestHost(tmp_path / "host") as host:
        host._http_app.state.plugin_loader = host._loader
        host._http_app.include_router(router, prefix="/api")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=host._http_app),
            base_url="http://host",
        ) as client:
            installed = await client.post(
                "/api/plugins/upload",
                files={
                    "file": (
                        archive.name,
                        archive.read_bytes(),
                        "application/zip",
                    ),
                },
            )
        assert (
            installed.status_code == 200 and installed.json()["loaded"]
        ), installed.text

        async def idle():
            response = await host.request("GET", f"/api/{plugin}/status")
            assert response.status == 200, response.text
            assert (
                response.json()["available"]
                and response.json()["state"] == "idle"
            )

        executable = (
            host._loader.get_loaded_plugin(plugin).source_path
            / "macos/QwenPaw Recorder.app/Contents/MacOS/qwenpaw-recorder"
        ).resolve()

        def recorder_pids():
            listing = subprocess.check_output(
                ["ps", "-axo", "pid=,command="], text=True
            )
            result = set()
            for line in listing.splitlines():
                pid, _, command = line.lstrip().partition(" ")
                if command.lstrip().startswith(f"{executable} "):
                    result.add(pid)
            return result

        await idle()
        initial = recorder_pids()
        assert len(initial) == 1
        assert (await host.update_config(plugin, {"revision": 1})).ok
        await idle()
        configured = recorder_pids()
        assert len(configured) == 1 and initial.isdisjoint(configured)
        assert (await host.reload(plugin)).ok
        await idle()
        reloaded = recorder_pids()
        assert len(reloaded) == 1 and configured.isdisjoint(reloaded)
        report = await host.uninstall(plugin)
        assert report.clean and report.quiescent
        assert not recorder_pids()
        assert (
            await host.request("GET", f"/api/{plugin}/status")
        ).status == 404
