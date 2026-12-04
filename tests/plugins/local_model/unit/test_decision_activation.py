# -*- coding: utf-8 -*-
"""A downloaded decision model keeps the chat default independent."""
# pylint: disable=protected-access

import importlib
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.config.config import ModelSlotConfig
from qwenpaw.plugins.local_model_legacy import bundled_local_source
from qwenpaw.plugins.registry import PluginRegistry
from qwenpaw.plugins.testing import PluginTestHost
from qwenpaw.providers import ProviderManager
from llamacpp.app import StartServerRequest


@pytest.mark.asyncio
async def test_start_restore_and_stop_local_decision_preserves_chat(
    tmp_path,
    monkeypatch,
):
    async with PluginTestHost(tmp_path / "host") as host:
        await host.load(
            bundled_local_source(),
            config={"data_dir": str(tmp_path / "models")},
        )
        binding = (
            PluginRegistry()
            .get_provider("qwenpaw-local")
            .provider_class._sdk_binding
        )
        runtime = binding.spec.connect.__self__
        manager = ProviderManager.get_instance()
        chat = ModelSlotConfig(provider_id="openai", model="chat-fixture")
        await manager.save_active_model_async(chat)
        model_id = "fixture/piccolo-gguf"
        package = type(runtime).__module__.rsplit(".", 1)[0]
        types = importlib.import_module(package + ".model_types")
        local_manager = await runtime.manager()
        setup = AsyncMock(
            return_value=types.LocalServerInfo(
                port=9001,
                model_info=types.LocalModelInfo(
                    id=model_id,
                    name="Piccolo fixture",
                    model_type="decision",
                ),
            ),
        )
        monkeypatch.setattr(local_manager, "ensure_server", setup)
        result = await host.request(
            "POST",
            "/api/local-models/server",
            json={"model_id": model_id},
        )
        slot = ModelSlotConfig(provider_id="qwenpaw-local", model=model_id)
        assert result.status == 200
        assert result.json()["model_info"]["model_type"] == "decision"
        assert manager.default_models["decision"] == slot
        assert manager.active_model == chat
        assert manager.load_active_model(model_type="decision") == slot
        assert binding.provider().base_url == "http://127.0.0.1:9001/v1"

        # Reconnecting retains the saved type, including user overrides.
        setup.return_value = replace(
            setup.return_value,
            model_info=replace(
                setup.return_value.model_info,
                model_type="chat",
            ),
        )
        await binding.restore_selected()
        assert setup.await_count == 2
        assert binding.provider().extra_models[0].model_type == "decision"
        assert manager.default_models["decision"] == slot
        assert manager.active_model == chat

        stopped = await host.request("DELETE", "/api/local-models/server")
        assert stopped.status == 200
        assert manager.default_models["decision"] is None
        assert manager.load_active_model(model_type="decision") is None
        assert manager.active_model == chat


def test_start_request_keeps_existing_shape():
    assert StartServerRequest(model_id="existing/model").model_dump() == {
        "model_id": "existing/model",
    }


@pytest.mark.asyncio
async def test_server_status_reports_an_adopted_server_available(
    tmp_path,
    monkeypatch,
):
    """The management page must not call an adopted server unavailable.

    Reproduces the review: the status endpoint said ``running=true`` while
    ``available=false`` with "llama.cpp server process was not created",
    because readiness was judged from the ``Popen`` an adopted server does not
    have. The backend is put in the adopted state and a real listener answers
    /health, so the whole endpoint is exercised.
    """
    import http.server
    import os
    import threading

    import psutil

    class _Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    listener = http.server.HTTPServer(("127.0.0.1", 0), _Health)
    thread = threading.Thread(target=listener.serve_forever, daemon=True)
    thread.start()
    port = listener.server_address[1]
    try:
        async with PluginTestHost(tmp_path / "host") as host:
            await host.load(
                bundled_local_source(),
                config={"data_dir": str(tmp_path / "models")},
            )
            runtime = (
                PluginRegistry()
                .get_provider("qwenpaw-local")
                .provider_class._sdk_binding.spec.connect.__self__
            )
            manager = await runtime.manager()
            monkeypatch.setattr(
                manager,
                "check_installability",
                lambda: (True, ""),
            )
            monkeypatch.setattr(
                manager,
                "check_installation",
                lambda: (True, ""),
            )
            backend = manager._llamacpp_backend
            backend._server_process = None
            backend._adopted_pid = os.getpid()
            backend._adopted_started_at = psutil.Process(
                os.getpid(),
            ).create_time()
            backend._server_port = port
            backend._server_model_name = "fixture-adopted"
            backend._server_transitioning = False

            # The adopted pid is this test process (its creation time is the
            # only one that can be read without a real server), so the host
            # teardown must not try to stop it.
            async def _keep_running():
                return None

            monkeypatch.setattr(backend, "shutdown_server", _keep_running)

            result = await host.request("GET", "/api/local-models/server")

            payload = result.json()
            assert payload["available"] is True, payload
            assert not payload["message"]
            assert payload["port"] == port
    finally:
        listener.shutdown()
        listener.server_close()
        thread.join(timeout=5)
