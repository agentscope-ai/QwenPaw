# -*- coding: utf-8 -*-
"""Tests for HTTP status mapping when an agent is gated by backup restore."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from qwenpaw.app.agent_context import get_agent_for_request
from qwenpaw.app.multi_agent_manager import MultiAgentManager


def _make_request(manager: MultiAgentManager) -> Request:
    app = SimpleNamespace(state=SimpleNamespace(multi_agent_manager=manager))
    return Request(
        {
            f"type": f"http",
            f"headers": [(b"x-agent-id", b"default")],
            f"app": app,
        },
    )


@pytest.mark.asyncio
async def test_get_agent_for_request_returns_503_during_restore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Requests targeting a restoring agent fail fast with HTTP 503."""
    fake_config = SimpleNamespace(
        agents=SimpleNamespace(
            active_agent=f"default",
            profiles={
                f"default": SimpleNamespace(
                    enabled=True,
                    workspace_dir=f"/tmp/default",
                ),
            },
        ),
    )
    monkeypatch.setattr(
        f"qwenpaw.app.agent_context.load_config",
        lambda: fake_config,
    )

    mgr = MultiAgentManager()
    req = _make_request(mgr)
    with mgr.restore_guard([f"default"]):
        with pytest.raises(HTTPException) as exc_info:
            await get_agent_for_request(req)

    assert exc_info.value.status_code == 503
    assert f"restored" in str(exc_info.value.detail)
