# -*- coding: utf-8 -*-
"""Provider wiring for the managed MLX engine."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from llamacpp.mlx import MlxServerSetupResult
from llamacpp.provider import LocalProvider


def _result(port, model_id, name):
    return MlxServerSetupResult(
        port=port,
        model_info=SimpleNamespace(
            id=model_id,
            name=name,
            model_type="chat",
            supports_multimodal=False,
            supports_image=False,
            supports_video=False,
            probe_source="probed",
        ),
    )


class _FakeManager:
    def __init__(self):
        self.engine = "mlx"
        self.status = {
            "running": False,
            "port": None,
            "model_name": None,
            "pid": None,
        }
        self.legacy_calls = []
        self.setup_calls = []

    def get_engine(self):
        return self.engine

    def get_engine_server_status(self, engine=None):
        assert engine == self.engine
        return dict(self.status)

    def get_server_status(self):
        self.legacy_calls.append("get_server_status")
        return {
            "running": False,
            "port": None,
            "model_name": None,
            "pid": None,
        }

    async def ensure_server(self, *_args, **_kwargs):
        self.legacy_calls.append("ensure_server")
        raise AssertionError("llama.cpp server path used for MLX")

    async def setup_server(self, model_id, engine=None, before_restart=None):
        del before_restart
        self.setup_calls.append((model_id, engine))
        self.status = {
            "running": True,
            "port": 5123,
            "model_name": model_id,
            "pid": 4321,
        }
        return _result(5123, model_id, model_id)


def _provider(manager):
    provider = LocalProvider(context=SimpleNamespace())
    provider._manager = manager
    provider._started = True
    provider.handle = SimpleNamespace(
        update=AsyncMock(),
        select=AsyncMock(),
        clear_selection=AsyncMock(),
        published_model_ids=["/models/demo"],
    )
    return provider


@pytest.mark.asyncio
async def test_connect_reuses_running_mlx_server():
    manager = _FakeManager()
    provider = _provider(manager)
    provider._server_info = _result(
        5100,
        "/models/demo",
        "mlx-community/demo",
    )
    manager.status = {
        "running": True,
        "port": 5100,
        "model_name": "mlx-community/demo",
        "pid": 77,
    }

    async with provider.connect(
        SimpleNamespace(connection_purpose="inference"),
        "/models/demo",
    ) as endpoint:
        assert endpoint == "http://127.0.0.1:5100/v1"

    async with provider.connect(
        SimpleNamespace(connection_purpose="check"),
        "/models/demo",
    ) as endpoint:
        assert endpoint == "http://127.0.0.1:5100/v1"

    assert manager.setup_calls == []
    assert manager.legacy_calls == []


@pytest.mark.asyncio
async def test_connect_restores_persisted_mlx_engine():
    manager = _FakeManager()
    provider = _provider(manager)

    async with provider.connect(
        SimpleNamespace(connection_purpose="inference"),
        "/models/demo",
    ) as endpoint:
        assert endpoint == "http://127.0.0.1:5123/v1"

    assert manager.setup_calls == [("/models/demo", "mlx")]
    assert manager.legacy_calls == []
    assert provider._server_info.engine == "mlx"
