# -*- coding: utf-8 -*-
"""Context.dev web_search integration and credential boundaries."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from qwenpaw.agents.tools.websearch import contextdev, factory
from qwenpaw.agents.tools.web_search import web_search


@pytest.fixture
def selected(monkeypatch):
    config = SimpleNamespace(
        tools=SimpleNamespace(
            builtin_tools={
                "web_search": SimpleNamespace(
                    config={"provider": "contextdev"},
                ),
            },
        ),
    )
    monkeypatch.setattr(factory, "get_current_agent_id", lambda: "research")
    monkeypatch.setattr(factory, "load_agent_config", lambda _: config)
    reader = AsyncMock(return_value="test-credential")
    monkeypatch.setattr(contextdev, "read_optional_api_key", reader)
    return reader


def transport(monkeypatch, handler):
    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: client(
            transport=httpx.MockTransport(handler),
            **kwargs,
        ),
    )


@pytest.mark.asyncio
async def test_search_returns_sources_only(selected, monkeypatch):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://example.org/doc",
                        "title": "Guide",
                        "description": "A summary",
                    },
                    {"url": "http://127.1", "title": "Local"},
                    {"url": "https://bad@example.org", "title": "Secret"},
                    {"url": "https://example.org", "title": "test-credential"},
                    {"url": "file:///tmp/private", "title": "File"},
                    {"url": "https://example.org/extra", "title": "Extra"},
                ],
            },
        )

    transport(monkeypatch, respond)
    response = await web_search(search_term="release notes")
    assert (
        response.content[0].text.strip()
        == "[1] Guide\n    URL: https://example.org/doc\n    A summary"
    )
    selected.assert_awaited_with("tool/web_search/contextdev")
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.context.dev/v1/search"
    assert request.headers["authorization"] == "Bearer test-credential"

    assert json.loads(request.content) == {
        "query": "release notes",
        "limit": 5,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [None, "", " ", "bad\nkey"])
async def test_missing_key_stops_before_network(selected, monkeypatch, key):
    selected.return_value = key
    network = AsyncMock()
    monkeypatch.setattr(contextdev, "_search", network)
    result = await web_search(search_term="release notes")
    assert "Set a Context.dev API key" in result.content[0].text
    assert "curl" not in result.content[0].text
    network.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [302, 401, 403, 429, 500])
async def test_errors_do_not_retry_or_echo_credentials(
    selected,
    monkeypatch,
    status,
):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(
            status,
            text="test-credential",
            headers={"Location": "https://example.org"},
        )

    transport(monkeypatch, respond)
    result = await web_search(search_term="release notes")
    text = result.content[0].text
    assert str(status) in text
    assert "test-credential" not in text and "curl" not in text
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_revoked_during_request(selected, monkeypatch):
    selected.side_effect = ["test-credential", None]
    transport(monkeypatch, lambda _: httpx.Response(200, json={"results": []}))
    with pytest.raises(
        contextdev.ContextSearchError,
        match="credentials changed",
    ):
        await factory.get_search_provider().search("release notes")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [b"not JSON", b"{}", b"x" * 1001],
    ids=["invalid", "missing", "large"],
)
async def test_invalid_responses(selected, monkeypatch, response):
    monkeypatch.setattr(contextdev, "_MAX_BYTES", 1000)
    transport(monkeypatch, lambda _: httpx.Response(200, content=response))
    with pytest.raises(contextdev.ContextSearchError):
        await factory.get_search_provider().search("release notes")


@pytest.mark.asyncio
async def test_timeout_and_cancellation(selected, monkeypatch):
    def timeout(request):
        raise httpx.ReadTimeout("test-credential")

    transport(monkeypatch, timeout)
    provider = factory.get_search_provider()
    with pytest.raises(contextdev.ContextSearchError, match="timed out"):
        await provider.search("query")
    monkeypatch.setattr(
        contextdev,
        "_search",
        AsyncMock(side_effect=asyncio.CancelledError),
    )
    with pytest.raises(asyncio.CancelledError):
        await provider.search("query")
