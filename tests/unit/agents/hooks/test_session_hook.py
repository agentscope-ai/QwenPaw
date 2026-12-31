# -*- coding: utf-8 -*-
"""Session hook persistence behavior."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from qwenpaw.agents.acp.meta import ACP_EPHEMERAL_META_KEY
from qwenpaw.exceptions import LegacyMigrationError
from qwenpaw.hooks.session.session_hook import SessionLoadHook, SessionSaveHook
from qwenpaw.runtime.console_turn_state import CLIENT_ID, REGENERATE_FROM
from qwenpaw._session_signals import (
    SESSION_SAVE_SUCCEEDED_KEY,
    TRANSCRIPT_RECORDING_READY_KEY,
    TRANSCRIPT_TURN_ID_CONTEXT_KEY,
)

pytestmark = [pytest.mark.unit, pytest.mark.p1]


class _FakeSession:
    def __init__(
        self,
        *,
        load_error: Exception | None = None,
        save_error: Exception | None = None,
    ) -> None:
        self.loaded = False
        self.saved = False
        self.load_payload = {}
        self.saved_payload = {}
        self.load_error = load_error
        self.save_error = save_error

    async def load_session_state(self, *args, **kwargs) -> None:
        del args
        if self.load_error is not None:
            raise self.load_error
        self.loaded = True
        kwargs["agent"].load_state_dict(self.load_payload)

    async def save_session_state(self, *args, **kwargs) -> None:
        del args
        if self.save_error is not None:
            raise self.save_error
        self.saved = True
        self.saved_payload = kwargs["agent"].state_dict()


def _ctx(session: _FakeSession, *, ephemeral: bool):
    return SimpleNamespace(
        request=SimpleNamespace(
            request_context={ACP_EPHEMERAL_META_KEY: ephemeral},
            user_id="acp_warmup",
            channel="",
        ),
        workspace=SimpleNamespace(session=session),
        agent=SimpleNamespace(state_dict=lambda: {"context": []}),
        session_id="warmup-session",
        mode_state={},
        extras={},
    )


async def test_ephemeral_request_skips_session_load_and_save():
    session = _FakeSession()
    ctx = _ctx(session, ephemeral=True)

    await SessionLoadHook().run(ctx)
    await SessionSaveHook().run(ctx)

    assert session.loaded is False
    assert session.saved is False
    assert ctx.extras[SESSION_SAVE_SUCCEEDED_KEY] is False


async def test_normal_request_loads_and_saves_session_state():
    session = _FakeSession()
    session.load_payload = {
        "mode_state": {"mission": {"active": True}},
    }
    ctx = _ctx(session, ephemeral=False)

    await SessionLoadHook().run(ctx)
    await SessionSaveHook().run(ctx)

    assert session.loaded is True
    assert session.saved is True
    assert ctx.extras[SESSION_SAVE_SUCCEEDED_KEY] is True
    assert ctx.mode_state == {"mission": {"active": True}}
    assert session.saved_payload["mode_state"] == ctx.mode_state


async def test_failed_session_save_does_not_mark_turn_as_persisted():
    session = _FakeSession(save_error=RuntimeError("save failed"))
    ctx = _ctx(session, ephemeral=False)

    with pytest.raises(RuntimeError, match="save failed"):
        await SessionSaveHook().run(ctx)

    assert session.saved is False
    assert ctx.extras[SESSION_SAVE_SUCCEEDED_KEY] is False


@pytest.mark.parametrize(
    "error",
    [
        LegacyMigrationError("legacy-session"),
        OSError("database unavailable"),
        KeyError("invalid state"),
    ],
)
async def test_session_load_failure_stops_agent_lifecycle(error):
    session = _FakeSession(load_error=error)
    ctx = _ctx(session, ephemeral=False)

    with pytest.raises(type(error)):
        await SessionLoadHook().run(ctx)


@pytest.mark.parametrize(
    "own, backend, appended",
    [
        (True, None, None),
        (True, "codex", None),
        (True, "codex", []),
        (False, "codex", []),
    ],
)
async def test_a_turn_that_ids_do_not_find_is_not_regenerated(
    own,
    backend,
    appended,
):
    """Only a chat that a user opened in the Console, and that ends with a
    Harness reply, reads the turn. The runtime names a handoff for it.

    A turn that saved its context elsewhere than at the end is refused there
    too. So is one that saved none, unless a Harness is known to have had it.
    """
    asks = own and backend
    reads = []

    def replaced_append(**turn):
        reads.append(turn)
        return appended

    answered = {"third_party_backend": backend} if backend else {}
    question = {"role": "user", "metadata": {CLIENT_ID: "other"}}
    context = [question, {"role": "assistant", "metadata": answered}]
    session = _FakeSession()
    session.load_payload = {"state": {"context": list(context)}}
    ctx = _ctx(session, ephemeral=False)
    ctx.request.channel = "console"
    if own:
        ctx.extras["harness_handoff"] = SimpleNamespace()
    ctx.request.request_context = {
        REGENERATE_FROM: "receipt",
        TRANSCRIPT_TURN_ID_CONTEXT_KEY: "turn",
        TRANSCRIPT_RECORDING_READY_KEY: True,
    }
    ctx.workspace.transcript_store = SimpleNamespace(
        replaced_append=replaced_append,
        replaces_unsaved_harness_turn=lambda **turn: False,
    )

    with pytest.raises(ValueError, match="no longer the last turn"):
        await SessionLoadHook().run(ctx)

    assert len(reads) == (1 if asks else 0)
    assert ctx.session_state["state"]["context"] == context


async def test_console_image_check_keeps_event_loop_responsive(monkeypatch):
    session = _FakeSession()
    session.load_payload = {"state": {"context": []}}
    ctx = _ctx(session, ephemeral=False)
    ctx.request.channel = "console"
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    completed = False

    def slow_repair(data):
        nonlocal completed
        assert data is ctx.session_state
        loop.call_soon_threadsafe(started.set)
        # A synchronous invocation must fail rather than hang the test suite.
        assert release.wait(timeout=3)
        completed = True

    monkeypatch.setattr(
        "qwenpaw.hooks.session.session_hook.repair_invalid_history_images",
        slow_repair,
    )
    task = asyncio.create_task(SessionLoadHook().run(ctx))
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        assert not task.done()
        assert not completed
    finally:
        release.set()
        await task
    assert completed


async def test_scheduled_usage_is_in_the_initial_session_save(monkeypatch):
    from agentscope.message import Msg

    from qwenpaw.token_usage import turn_usage
    from qwenpaw.runtime.turn_context import turn_usage_for

    session = _FakeSession()
    ctx = _ctx(session, ephemeral=False)
    ctx.workspace.agent_id = "default"
    message = Msg(
        name="assistant",
        content=[{"type": "text", "text": "done"}],
        role="assistant",
    )
    ctx.agent.state = SimpleNamespace(context=[message])
    ctx.agent.state_dict = lambda: {
        "state": {"context": [message.model_dump(mode="json")]},
    }
    usage = {"total_tokens": 12}
    monkeypatch.setattr(
        turn_usage.TokenRecordingModelWrapper,
        "pop_usage_for_session",
        lambda session_id: usage,
    )

    async def no_context_estimate(*args, **kwargs):
        return None

    monkeypatch.setattr(
        turn_usage,
        "snapshot_context_usage_for_state",
        no_context_estimate,
    )

    with turn_usage_for(ctx.request, scheduled=True):
        await SessionSaveHook().run(ctx)

    saved = session.saved_payload["state"]["context"][0]
    assert (
        saved["metadata"][turn_usage.TURN_USAGE_META_KEY]["usage"][
            "total_tokens"
        ]
        == 12
    )
