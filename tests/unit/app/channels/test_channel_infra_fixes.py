# -*- coding: utf-8 -*-
"""Unit tests for Phase 2 host infrastructure fixes."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from qwenpaw.app.channels.unified_queue_manager import UnifiedQueueManager
from qwenpaw.plugins.workspace_projector import WorkspaceProjector


@pytest.mark.asyncio
async def test_unified_queue_cancel_channel_avoids_queue_unavailable():
    """cancel_channel drains, evicts dead consumers, and allows re-admit."""
    started = asyncio.Event()
    other_done = asyncio.Event()
    received_after: list[str] = []

    async def consumer(queue, ch_id, _sid, _prio):
        while True:
            item = await queue.get()
            if ch_id == "qq" and item == "stuck":
                started.set()
                try:
                    await asyncio.sleep(60.0)
                finally:
                    # Simulate a consumer that raises before task_done.
                    pass
            elif ch_id == "qq":
                received_after.append(item)
                queue.task_done()
            else:
                other_done.set()
                queue.task_done()

    qm = UnifiedQueueManager(consumer_fn=consumer)
    try:
        await qm.enqueue("qq", "sess1", 20, "stuck")
        await started.wait()
        await qm.enqueue("qq", "sess1", 20, "queued-1")
        await qm.enqueue("qq", "sess1", 20, "queued-2")
        await qm.enqueue("feishu", "sess-f", 20, "sibling")
        await other_done.wait()

        assert qm.has_pending_for_channel("qq")
        assert not qm.has_pending_for_channel("feishu")

        interrupted, settled = await qm.cancel_channel(
            "qq",
            grace_timeout=2.0,
        )
        assert settled is True
        assert interrupted == 3
        assert not qm.has_pending_for_channel("qq")

        # Re-admitting to the same (channel_id, session_id) must succeed and
        # not fail with QUEUE_UNAVAILABLE.
        result = await qm.admit("qq", "sess1", 20, "after-restart")
        assert result.accepted is True
        assert await qm.drain("qq", timeout=2.0)
        assert received_after == ["after-restart"]
    finally:
        await qm.stop_all()


@pytest.mark.asyncio
async def test_workspace_projector_single_channel_bind_and_clear():
    """bind_workspace_token and clear_workspace_binding sync revoke paths."""
    revoked: list[object] = []
    ws = SimpleNamespace(agent_id="agent-a")
    projector = WorkspaceProjector(live_workspaces=lambda: [ws])

    projector.intend(
        "channel",
        "qq",
        "qq",
        apply=lambda _ws: None,
        revoke=lambda _ws, token: revoked.append(token),
    )

    token1 = object()
    assert projector.bind_workspace_token(
        "channel",
        "qq",
        "qq",
        ws,
        token=token1,
    )

    # Replacing token works after bind_workspace_token.
    token2 = object()
    assert projector.replace_binding(
        "channel",
        "qq",
        "qq",
        ws,
        expected=token1,
        token=token2,
    )

    # Revoking the plugin now sees token2 and revokes it cleanly.
    await projector.revoke("channel", "qq", "qq")
    assert revoked == [token2]

    # Re-register intent and verify clear_workspace_binding skips revoke.
    revoked.clear()
    projector.intend(
        "channel",
        "qq",
        "qq",
        apply=lambda _ws: None,
        revoke=lambda _ws, token: revoked.append(token),
    )
    token3 = object()
    assert projector.bind_workspace_token(
        "channel",
        "qq",
        "qq",
        ws,
        token=token3,
    )
    assert projector.clear_workspace_binding(
        "channel",
        "qq",
        "qq",
        ws,
        expected=token3,
    )
    await projector.revoke("channel", "qq", "qq")
    assert revoked == []
