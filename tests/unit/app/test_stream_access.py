"""The stream boundary fails closed without delaying ordinary HTTP responses."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from starlette.responses import FileResponse, JSONResponse

from qwenpaw.access.stream_revocation import _listeners
from qwenpaw.app import stream_access


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["exception", "timeout"])
async def test_database_check_failure_closes_idle_and_ready_streams(monkeypatch, failure):
    async def unavailable(*_):
        if failure == "exception":
            raise ConnectionError()
        await asyncio.Event().wait()

    monkeypatch.setattr(stream_access, "_still_authorized", unavailable)
    monkeypatch.setattr(stream_access, "CHECK_TIMEOUT_SECONDS", 0.03)
    authenticated = SimpleNamespace(
        session=SimpleNamespace(id=uuid4()),
        user=SimpleNamespace(id=uuid4(), platform_role="member"),
    )
    scope = {"type": "http", "state": {"authenticated_session": authenticated}}
    entered = asyncio.Event()
    finished = asyncio.Event()

    async def route(_scope, _receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        try:
            entered.set()
            await send(
                {"type": "http.response.body", "body": b"data: private\n\n", "more_body": True}
            )
            await asyncio.Event().wait()
        finally:
            finished.set()

    guard = stream_access.StreamAccessMiddleware(route)
    sent = AsyncMock()
    await asyncio.wait_for(guard(scope, AsyncMock(), sent), 1)
    assert entered.is_set() and finished.is_set()
    assert [args.args[0].get("body") for args in sent.await_args_list] == [None, b""]
    assert not guard.watches
    assert not any(listener.session_id == authenticated.session.id for listener in _listeners)


@pytest.mark.asyncio
async def test_knowledge_download_sends_the_complete_denial_response(monkeypatch):
    device = AsyncMock(return_value=True)
    monkeypatch.setattr(stream_access, "_still_authorized", device)
    knowledge = AsyncMock(return_value=False)
    authenticated = SimpleNamespace(
        session=SimpleNamespace(id=uuid4()),
        user=SimpleNamespace(id=uuid4(), platform_role="member"),
    )
    scope = {"type": "http", "state": {"authenticated_session": authenticated}}

    async def denied(request_scope, receive, send):
        request_scope["state"]["knowledge_access_recheck"] = knowledge
        response = JSONResponse({"detail": "library_document_not_found"}, status_code=404)
        await response(request_scope, receive, send)

    sent = AsyncMock()
    await stream_access.StreamAccessMiddleware(denied)(scope, AsyncMock(), sent)
    start, body = [call.args[0] for call in sent.await_args_list]
    assert start["status"] == 404
    assert body["body"] == b'{"detail":"library_document_not_found"}'
    knowledge.assert_not_awaited()
    device.assert_not_awaited()


@pytest.mark.asyncio
async def test_many_chunks_and_two_tabs_share_a_device_check(monkeypatch):
    check = AsyncMock(return_value=True)
    monkeypatch.setattr(stream_access, "_still_authorized", check)
    authenticated = SimpleNamespace(
        session=SimpleNamespace(id=uuid4()),
        user=SimpleNamespace(id=uuid4(), platform_role="member"),
    )
    arrived = 0
    both_open = asyncio.Event()

    async def route(_scope, _receive, send):
        nonlocal arrived
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        arrived += 1
        if arrived == 2:
            both_open.set()
        await both_open.wait()
        for _ in range(100):
            await send({"type": "http.response.body", "body": b"data: test\n\n", "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    guard = stream_access.StreamAccessMiddleware(route)
    scope = {"type": "http", "state": {"authenticated_session": authenticated}}
    out = [AsyncMock(), AsyncMock()]
    await asyncio.wait_for(asyncio.gather(*(guard(scope, AsyncMock(), sink) for sink in out)), 2)
    assert all(sink.await_count == 102 for sink in out)
    check.assert_awaited_once()
    assert not guard.watches


@pytest.mark.asyncio
async def test_knowledge_revocation_blocks_the_next_already_buffered_sse_frame(monkeypatch):
    monkeypatch.setattr(stream_access, "_still_authorized", AsyncMock(return_value=True))
    authenticated = SimpleNamespace(
        session=SimpleNamespace(id=uuid4()),
        user=SimpleNamespace(id=uuid4(), platform_role="member"),
    )
    knowledge = AsyncMock(side_effect=[True, False])
    scope = {"type": "http", "state": {
        "authenticated_session": authenticated,
        "knowledge_access_recheck": knowledge,
    }}

    async def replay(_scope, _receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")]})
        for frame in (b"first authorized frame", b"cached private content"):
            await send({"type": "http.response.body", "body": frame, "more_body": True})

    sent = AsyncMock()
    await asyncio.wait_for(stream_access.StreamAccessMiddleware(replay)(scope, AsyncMock(), sent), 1)
    assert [call.args[0].get("body") for call in sent.await_args_list] == [
        None, b"first authorized frame", b"",
    ]
    assert knowledge.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("range_request", [None, b"bytes=4-13"])
async def test_knowledge_download_rechecks_body_and_never_uses_pathsend(monkeypatch, tmp_path, range_request):
    device = AsyncMock(return_value=True)
    monkeypatch.setattr(stream_access, "_still_authorized", device)
    monkeypatch.setattr(stream_access, "FILE_KNOWLEDGE_RECHECK_SECONDS", 0)
    original = tmp_path / "report.pdf"
    original.write_bytes(b"abcdefghijklmnop")
    knowledge = AsyncMock(side_effect=[True, False])
    authenticated = SimpleNamespace(
        session=SimpleNamespace(id=uuid4()),
        user=SimpleNamespace(id=uuid4(), platform_role="member"),
    )
    scope = {
        "type": "http", "method": "GET", "headers": [(b"range", range_request)] if range_request else [],
        "path": f"/api/knowledge-sharing/versions/{uuid4()}/download",
        "extensions": {"http.response.pathsend": {}, "other_extension": {}},
        "state": {"authenticated_session": authenticated, "agent_access": object()},
    }

    async def download(request_scope, receive, send):
        assert request_scope["extensions"] == {"other_extension": {}}
        request_scope["state"]["knowledge_access_recheck"] = knowledge
        response = FileResponse(original)
        response.chunk_size = 4
        await response(request_scope, receive, send)

    sent = AsyncMock()
    guard = stream_access.StreamAccessMiddleware(download)
    await asyncio.wait_for(guard(scope, AsyncMock(), sent), 1)
    start, allowed = [call.args[0] for call in sent.await_args_list]
    assert start["type"] == "http.response.start"
    assert start["status"] == (206 if range_request else 200)
    assert allowed["type"] == "http.response.body"
    assert allowed["body"] == (b"efgh" if range_request else b"abcd")
    assert allowed["more_body"] is True
    assert knowledge.await_count == 2
    device.assert_awaited_once_with(authenticated, (), None)
    assert not guard.watches
