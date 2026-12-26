# -*- coding: utf-8 -*-
"""ChatGPT request session affinity uses isolated conversation context."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from qwenpaw.providers import chatgpt_provider as model_module
from qwenpaw.providers.adapters.request_context import (
    model_session,
    session_header,
)


@pytest.mark.asyncio
async def test_chatgpt_requests_are_scoped_to_each_conversation(monkeypatch):
    requests = []

    def transport(request):
        requests.append(request.headers.get("session-id"))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text='data: {"type":"response.completed","response":{"id":"r","output":[]}}\n\n',
        )

    original = model_module.AsyncOpenAI
    monkeypatch.setattr(
        model_module,
        "AsyncOpenAI",
        lambda **kwargs: original(
            **kwargs,
            http_client=httpx.AsyncClient(
                transport=httpx.MockTransport(transport),
            ),
        ),
    )
    model = model_module.ChatGPTModel("account-model")

    async def parse_stream(_started, stream):
        async with stream:
            async for _ in stream:
                pass
        if False:
            yield None

    monkeypatch.setattr(model, "_parse_stream_response", parse_stream)
    monkeypatch.setattr(
        model,
        "_parse_completion_response",
        lambda *_args: SimpleNamespace(content=[]),
    )

    async def call(session):
        with model_session({"session_id": session}, "unused"):
            expected = session_header("unused")
            await asyncio.sleep(0)
            _ = [
                item
                async for item in model._plan_stream(
                    {"model": "account-model", "input": [], "stream": True},
                    "oauth",
                    None,
                )
            ]
            return expected

    first, second = await asyncio.gather(call("first"), call("second"))
    await call("first")
    assert all(requests)
    assert first != second
    assert requests.count(first) == 2
    assert requests.count(second) == 1

    # A direct call without a conversation must not share another call's key.
    for _ in range(2):
        _ = [
            item
            async for item in model._plan_stream(
                {"model": "account-model", "input": [], "stream": True},
                "oauth",
                None,
            )
        ]
    assert requests[3] and requests[4] and requests[3] != requests[4]
