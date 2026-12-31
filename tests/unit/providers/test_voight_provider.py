# -*- coding: utf-8 -*-
"""Tests for the Voight built-in provider."""
from __future__ import annotations

import httpx
import pytest

from qwenpaw.providers.provider_manager import ProviderManager
from qwenpaw.providers.services import voight
from qwenpaw.providers.services.voight import VoightProvider


@pytest.fixture
def isolated_secret_dir(monkeypatch, tmp_path):
    """Keep the provider state of the test away from the real one."""
    from qwenpaw.providers import provider_manager as manager_module

    secret_dir = tmp_path / ".qwenpaw.secret"
    monkeypatch.setattr(manager_module, "SECRET_DIR", secret_dir)
    return secret_dir


def test_voight_registered_in_provider_manager(isolated_secret_dir) -> None:
    provider = ProviderManager().get_provider("voight")

    assert isinstance(provider, VoightProvider)
    assert provider.base_url == "https://gateway.voight.xyz/v1"
    assert provider.freeze_url is True
    assert provider.support_model_discovery is True
    assert [model.id for model in provider.models] == [
        "qwen/qwen4-35b-a3b",
        "qwen/qwen3.8-27b",
        "z-ai/glm-5.4",
    ]
    assert all(model.supports_image for model in provider.models)
    assert all(model.supports_tool_calling for model in provider.models)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "expected"),
    [("vk_good", True), ("vk_bad", False)],
)
async def test_voight_check_connection_asks_the_key_endpoint(
    monkeypatch,
    key: str,
    expected: bool,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://gateway.voight.xyz/v1/key"
        good = request.headers["authorization"] == "Bearer vk_good"
        return httpx.Response(200 if good else 401, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(
        voight.httpx,
        "AsyncClient",
        lambda timeout: client,
    )
    provider = VoightProvider(
        id="voight",
        name="Voight",
        base_url="https://gateway.voight.xyz/v1",
        api_key=key,
    )

    ok, message = await provider.check_connection()

    assert ok is expected
    assert ("status=401" in message) is not expected


@pytest.mark.asyncio
async def test_voight_check_connection_reports_an_unreachable_service(
    monkeypatch,
) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(fail))
    monkeypatch.setattr(
        voight.httpx,
        "AsyncClient",
        lambda timeout: client,
    )
    provider = VoightProvider(
        id="voight",
        name="Voight",
        base_url="https://gateway.voight.xyz/v1",
        api_key="vk_key",
    )

    ok, message = await provider.check_connection()

    assert ok is False
    assert "no route" in message
