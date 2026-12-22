# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""History is sent to a Harness only to close a gap in what it has seen."""

import hashlib
import json
import sqlite3
from contextlib import asynccontextmanager
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.plugins.errors import SDKError
from qwenpaw.plugins.harnesses import (
    HarnessCallContext,
    HarnessCapabilities,
    HarnessCommand,
    HarnessEvent,
    HarnessEventKind,
    HarnessPreparedTurn,
    HarnessRunRequest,
)
from qwenpaw.runtime.backends.execution import (
    BackendExecution,
    HarnessResumeError,
)
from qwenpaw.runtime.backends.session import resolve_chat_harness
from qwenpaw.schemas import AgentRequest
from tests.unit.app.harness_chat import CHAT, HarnessChat, said


@pytest.fixture(name="chat")
def make_chat(tmp_path):
    chat = HarnessChat(tmp_path)
    yield chat
    chat.catalog.close()


def managed(**capabilities):
    return HarnessCapabilities(
        session_handoff=True,
        verified_resume=True,
        **capabilities,
    )


def execution(chat, cwd, **capabilities):
    descriptor = SimpleNamespace(
        status="available",
        capabilities=managed(**capabilities),
    )
    return BackendExecution(
        cwd,
        workspace=SimpleNamespace(transcript_store=chat.catalog),
        registry=SimpleNamespace(describe=lambda _: descriptor),
    )


@pytest.fixture
def resume(chat, tmp_path):
    """Find the Codex thread to continue, for the first project by default."""
    runtime = execution(chat, tmp_path)

    async def find(cwd=tmp_path):
        return await runtime.resume_binding("codex", CHAT, cwd=cwd)

    return find


def gap(chat, harness="codex"):
    """The handoff start the runtime derives for a Harness, or None."""
    return chat.resume(harness).handoff_after


class Backend:
    """A plugin that also stores quoted history as thread items."""

    def __init__(self, accepts=True, budget=None):
        self.accepts, self.budget = accepts, budget
        self.prompts, self.injected = [], []

    @asynccontextmanager
    async def prepare_turn(self, context, binding):
        self.open_turn = HarnessPreparedTurn(
            "account",
            "thread-1",
            handle=object(),
            handoff_budget=self.budget,
        )
        yield self.open_turn
        self.open_turn = None

    async def inject_history(self, context, prepared, messages):
        assert prepared is self.open_turn and not self.prompts
        self.injected.append(messages)
        return self.accepts

    async def run_turn(self, context, request):
        assert request.prepared is self.open_turn is not None
        self.prompts.append(request.prompt)
        yield HarnessEvent(HarnessEventKind.COMPLETED)


async def deliver(
    chat,
    prompt,
    backend=None,
    *,
    harness="codex",
    transport=None,
    after_turn=...,
    **arguments,
):
    """Run the host's prepared-turn path and return what the plugin received."""
    runtime = object.__new__(BackendExecution)
    runtime._store, runtime._recall_mcp = chat.catalog, None
    transport = transport or ("native" if backend else "inline")
    spec = SimpleNamespace(capabilities=managed(handoff_transport=transport))
    runtime._entry = lambda _: SimpleNamespace(spec=spec)
    backend = backend or Backend()
    events = [
        event
        async for event in runtime._run_prepared(
            harness,
            backend,
            SimpleNamespace(**CHAT, cwd="/project", thread_binding=None),
            HarnessRunRequest(prompt),
            after_turn=gap(chat, harness) if after_turn is ... else after_turn,
            **arguments,
        )
    ]
    assert events[0].kind == HarnessEventKind.SESSION_BOUND
    [received] = backend.prompts
    return received


def test_gap_tracks_completed_turns_across_switches(chat):
    def gaps():
        return gap(chat, "codex"), gap(chat, "claude-agent")

    assert gaps() == (None, None)  # a new chat
    for turn, harness, expected in (
        ("t1", "codex", (None, 0)),  # first visit: everything
        ("t2", "claude-agent", (1, None)),
        ("t3", "claude-agent", (1, None)),  # the same Harness, twice
        ("t4", "codex", (None, 3)),  # caught up after switching back
        ("t5", "qwenpaw", (4, 3)),
    ):
        chat.write(turn, harness, "Q", "A")
        assert gaps() == expected


async def test_preferences_preserve_legacy_routing_until_explicit_reset(
    chat,
    tmp_path,
):
    chat.write("old", "codex", "Q", "A", legacy=True)
    manager = ChatManager(repo=JsonChatRepository(tmp_path / "chats.json"))
    chat_id = (await manager.create_chat(ChatSpec(**CHAT))).id
    preference = dict(preferences={"model": "small"}, preferences_only=True)
    await manager.set_session_backend(chat_id, "codex", **preference)
    saved = await manager.get_chat(chat_id)
    settings = saved.meta["runtime_context"]["harness_settings"]
    assert settings["codex"]["model"] == "small"
    routed = await resolve_chat_harness("qwenpaw", saved, chat.catalog)
    assert routed == "codex"

    await manager.set_session_backend(chat_id, None)
    saved = await manager.set_session_backend(chat_id, "qwenpaw", **preference)
    routed = await resolve_chat_harness("qwenpaw", saved, chat.catalog)
    assert routed == "qwenpaw"


async def run_command(chat, cwd, command, *events):
    """Exercise command dispatch and recording with only the plugin stubbed."""
    runtime = execution(chat, cwd, commands=(HarnessCommand(command),))
    result = (
        *events,
        HarnessEvent(HarnessEventKind.TEXT_DELTA, text="done"),
        HarnessEvent(HarnessEventKind.COMPLETED),
    )
    backend = SimpleNamespace(run_command=AsyncMock(return_value=result))

    @asynccontextmanager
    async def invocation(entry, settings, **kwargs):
        yield backend, HarnessCallContext(
            kwargs["request_id"],
            **CHAT,
            cwd=cwd,
            settings=settings,
            runtime_capabilities=None,
            resources=None,
        )

    runtime._invocation = invocation
    request = AgentRequest(
        **CHAT,
        request_id=command,
        input=[said("/" + command)],
    )
    recorder = TranscriptRecorder(
        store=chat.catalog,
        request=request,
        harness="codex",
    )
    await recorder.start()
    spec = runtime._registry.describe("codex")
    entry = SimpleNamespace(
        spec=SimpleNamespace(id="codex", capabilities=spec.capabilities),
    )
    async for event in runtime._produce(entry, request, {}, cwd):
        await recorder.observe(event)
    assert recorder.finished and event.status == "completed", event
    backend.run_command.assert_awaited_once()


async def test_an_old_plugin_must_be_updated_to_continue_its_thread(
    chat,
    tmp_path,
):
    runtime = execution(chat, tmp_path)
    runtime._registry.describe("codex").capabilities = HarnessCapabilities()
    assert await runtime.resume_binding("codex", CHAT) is None
    chat.write("old", "codex", "Q", "A", legacy=True)
    with pytest.raises(HarnessResumeError) as blocked:
        await runtime.resume_binding("codex", CHAT)
    detail = blocked.value.detail()
    assert detail["action"] == "update_plugin" and "replacement" not in detail


async def test_consent_to_a_new_thread_covers_only_the_reviewed_history(
    chat,
    tmp_path,
    resume,
):
    async def refused():
        with pytest.raises(HarnessResumeError) as error:
            await resume(project)
        return error.value.detail()

    project = tmp_path / "other"
    chat.write("t1", "codex", "Q1", "A1", cwd=tmp_path)
    assert chat.resume().binding["external_session_id"] == "codex-1"
    other = chat.harness_resume_state(user_id="two", harness="codex")
    assert other.binding is None
    detail = await refused()
    assert detail["previous_project"] == str(tmp_path)
    assert detail["replacement"]["project"] == str(project)
    revision = detail["replacement"]["revision"]
    consent = dict(harness="codex", revision=revision, cwd=str(project))
    for _ in range(2):  # a repeated click changes nothing
        chat.authorize_harness_replacement(**consent)
    assert await resume(project) is None
    assert chat.resume().replacement["previous_thread_id"] == "codex-1"

    chat.write("t2", "qwenpaw", "Q2", "A2")
    assert (await refused())["replacement"]["revision"] != revision
    assert (await resume()).thread_id == "codex-1"
    # A cleared chat starts over, whatever its past turns recorded.
    chat.write_runtime_state(state={}, reset_context=True)
    cleared = chat.resume()
    assert cleared.binding is cleared.receipt is cleared.replacement is None
    assert not cleared.has_history and await resume(project) is None
    with pytest.raises(ValueError, match="chat changed"):
        chat.authorize_harness_replacement(**consent)
    assert list(chat.read_provider_state()["boundaries"]) == ["t1"]


@pytest.mark.parametrize("replaced", [True, False])
async def test_diverged_thread_explains_why_a_new_thread_is_needed(
    chat,
    tmp_path,
    replaced,
    resume,
):
    chat.write("old", "codex", "Q", "A", cwd=tmp_path)
    if replaced:
        chat.write("new", "claude-agent", replaces_turn_id="old")
        revised = chat.resume("claude-agent")
        assert not revised.diverged and revised.receipt == "new-done"
    else:
        chat.begin("new", "codex")
        chat.native("new", "codex", "turn_boundary", boundary_id="partial")
        chat.end("new", "failed")
    with pytest.raises(HarnessResumeError) as changed:
        await resume()
    detail = changed.value.detail()
    assert detail["action"] == (
        "replace_diverged_thread" if replaced else "replace_incomplete_thread"
    )
    assert detail["replacement"]["project"] == str(tmp_path)


@pytest.mark.parametrize("status", ["failed", "cancelled"])
async def test_only_dispatched_foreign_failure_opens_gap(chat, status):
    chat.write("t1", "codex", "Q1", "A1")
    for turn, harness, dispatch, replaces in (
        ("retry", "claude-agent", {}, "t1"),
        ("draft", "claude-agent", None, None),
        ("own", "codex", {}, None),
        ("foreign", "claude-agent", {}, None),
    ):
        assert gap(chat) is None
        chat.begin(
            turn,
            harness,
            turn + " action",
            dispatch=dispatch,
            replaces_turn_id=replaces,
        )
        chat.end(turn, status)
    assert gap(chat) == 1
    prompt = await deliver(chat, "continue")
    assert "status=unconfirmed" in prompt
    assert "Not confirmed finished" in prompt
    assert prompt.count("foreign action") == 1
    assert "draft action" not in prompt and "retry action" not in prompt


def test_legacy_continuity_ends_at_first_foreign_dispatch(chat):
    chat.write("old", "codex", "Q", "A", legacy=True)
    assert chat.resume().legacy_codex
    chat.write("again", "codex", "continue", "next answer")
    assert chat.resume().legacy_codex and chat.resume().covered == 2
    chat.begin("foreign", "claude-agent")
    assert chat.resume().legacy_codex
    dispatch = {"harness": "claude-agent"}
    chat.record_delivery(turn_id="foreign", phase="dispatch", data=dispatch)
    assert not chat.resume().legacy_codex
    chat.end("foreign", "failed")
    assert not chat.resume().legacy_codex


async def test_commands_record_native_facts_without_closing_the_gap(
    chat,
    tmp_path,
    resume,
):
    # A command can complete before the user has ever opened a thread. A
    # completed message without a thread has lost its binding.
    unbound = {"external_session_id": ""}
    await run_command(
        chat,
        tmp_path,
        "status",
        HarnessEvent(HarnessEventKind.SESSION_BOUND, data=unbound),
    )
    assert await resume() is None
    chat.begin("lost", "codex")
    chat.end("lost", "completed")
    with pytest.raises(HarnessResumeError, match="No original thread"):
        await resume()

    chat.write("t3", "codex", "already seen", "A3", cwd=tmp_path)
    chat.write("t4", "claude-agent", "missing condition", "A4")
    thread = {"external_session_id": "codex-1"}
    receipt = {**thread, "boundary_id": "compacted"}
    await run_command(
        chat,
        tmp_path,
        "compact",
        HarnessEvent(HarnessEventKind.SESSION_BOUND, data=thread),
        HarnessEvent(HarnessEventKind.TURN_BOUNDARY, data=receipt),
    )
    binding = await resume()
    assert binding.thread_id == "codex-1" and binding.receipt == "compacted"
    assert gap(chat) == 3
    prompt = await deliver(chat, "continue")
    assert prompt.count("missing condition") == 1
    assert "already seen" not in prompt


async def test_plugin_receives_only_the_turns_it_missed(chat):
    send = partial(deliver, chat, harness="third-party")
    chat.write("t1", "third-party", "Q1-seen", "A1-seen")
    # Without a gap, the plugin gets the user's text unchanged.
    for text in ("继续", "continue", "先讨论方案，不要动文件。"):
        assert await send(text) == text
    chat.write("t2", "claude-agent", "Q2-missed", "A2-missed")
    chat.write("t3", "qwenpaw", "Q3-missed", "A3-missed")
    received = await send("继续")
    assert received.startswith("<system-info>\n[chat history]")
    assert received.endswith("</system-info>\n\n继续")
    assert received.count("— seq=#") == 4 and "not shown below" not in received
    for text in ("Q2-missed", "A2-missed", "Q3-missed", "A3-missed"):
        assert received.count(text) == 1
    assert "-seen" not in received
    assert "recall_history" not in received  # this plugin has no recall tool

    # A first visit, a confirmed replacement thread and a regeneration start
    # from the first visible turn.
    replacement = {"previous_thread_id": "old"}
    for start in ({"after_turn": 0}, {"replacement": replacement}):
        whole = await send("继续", **start)
        assert whole.count("— seq=#") == 6 and "Q1-seen" in whole
        assert "The turns below are earlier turns of this chat." in whole

    # After the catch-up turn completes, the next message is sent as written.
    chat.write("t4", "third-party", "继续", "A4")
    assert await send("next") == "next"


async def test_history_becomes_thread_items_when_the_runtime_can_store_them(
    chat,
    tmp_path,
):
    send = partial(deliver, chat, "继续", harness="third-party")
    chat.write("t1", "third-party", "Q1-own", "A1-own")
    # Nothing to close: the runtime is not asked to store anything.
    backend = Backend()
    assert await send(backend) == "继续"
    assert not backend.injected

    chat.write("t2", "claude-agent", "Q2-missed", "A2-missed")
    assert await send(backend := Backend()) == "继续"
    [((role, note), *items)] = backend.injected
    assert role == "user" and note.startswith(
        "<system-info>\n[chat history] The turns below happened in this chat since",
    )
    assert note.endswith("</system-info>") and "not shown below" not in note
    assert "CURRENT LIVE TURN" not in note and "END OF ARCHIVED" not in note
    assert items == [
        ("user", "— seq=#2.0.0 role=user\nQ2-missed"),
        ("assistant", "— seq=#2.1.0 role=assistant\nA2-missed"),
    ]

    # When the thread cannot store it, the same history goes as text.
    chat.begin("now", "third-party", claim_delivery=True)
    chat.native("now", "third-party", "session_bound", thread="thread-1")
    received = await send(declined := Backend(accepts=False), turn_id="now")
    assert len(declined.injected) == 1
    assert received.startswith("<system-info>\n[chat history] ")
    assert received.endswith("</system-info>\n\n继续")
    assert received.count("Q2-missed") == 1 and "harness=" not in received
    chat.end("now", "failed")
    with sqlite3.connect(next((tmp_path / "transcripts").glob("*.db"))) as db:
        rows = db.execute(
            "SELECT event_type, payload_json FROM event_log WHERE turn_id='now' "
            "AND event_type IN ('harness.dispatch', 'harness.fallback') ORDER BY seq",
        )
        sent = [(kind, json.loads(fact)) for kind, fact in rows]
    assert [(kind, fact["handoff_delivery"]) for kind, fact in sent] == [
        ("harness.dispatch", "native"),
        ("harness.fallback", "inline"),
    ]
    prefix = received.removesuffix("继续").encode()
    assert sent[1][1]["handoff_sha256"] == hashlib.sha256(prefix).hexdigest()
    assert chat.delivery_status(turn_id="now") == "unknown"
    assert not chat.resume("third-party").injection_unconfirmed

    # An earlier injection into this thread never got its confirmation.
    skipped = Backend()
    assert await send(skipped, allow_injection=False) == received
    assert not skipped.injected
    # An unknown outcome must not send the history twice.
    uncertain = Backend(accepts=None)
    with pytest.raises(SDKError, match="inject_history"):
        await send(uncertain)
    assert len(uncertain.injected) == 1 and not uncertain.prompts


@pytest.mark.parametrize("accepts", [True, False])
async def test_native_budget_keeps_middle_of_large_record(chat, accepts):
    original = "清单" * 12000 + "红杉-1358" + "清单" * 12000
    chat.write("a", "claude-agent", original, "已收")
    budget = AsyncMock(return_value=180000)
    backend = Backend(accepts, budget)
    received = await deliver(chat, "查贴纸", backend)
    budget.assert_awaited_once_with("查贴纸")
    assert original in backend.injected[0][1][1]
    assert received.endswith("查贴纸")
    assert (original in received) is not accepts
    budget.return_value = 0
    backend = Backend(budget=budget)
    await deliver(chat, "继续", backend)
    assert "红杉-1358" not in str(backend.injected)


NATIVE = {"thread_id": "codex-1", "handoff_delivery": "native"}


@pytest.mark.parametrize(
    "early_boundary, status, receipt, confirmed",
    [
        (False, "cancelled", "stop", True),
        (True, "cancelled", "stop", True),
        (True, "failed", "stop", False),
        (True, "cancelled", "wrong", False),
        (True, "cancelled", None, False),
    ],
)
async def test_only_a_confirmed_stop_covers_the_history_it_was_given(
    chat,
    tmp_path,
    resume,
    early_boundary,
    status,
    receipt,
    confirmed,
):
    chat.write("first", "codex", "Q", "A", cwd=tmp_path)
    chat.write("other", "qwenpaw", "Q2", "A2")
    chat.begin("stopped", "codex", dispatch=NATIVE)
    if early_boundary:
        chat.native("stopped", "codex", "turn_boundary", boundary_id="stop")
    if receipt:
        data = {"harness": "codex", "receipt": receipt}
        chat.record_delivery(turn_id="stopped", phase="interrupted", data=data)
    chat.end("stopped", status)
    state = chat.resume()
    assert state.interrupted is confirmed and state.diverged is not confirmed
    assert state.covered == (3 if confirmed else 1)
    if confirmed:
        binding = await resume()
        assert binding.interrupted and binding.receipt == "stop"
        assert binding.thread_id == "codex-1" and gap(chat) is None
        chat.write("later", "qwenpaw", "Q3", "A3")
        assert gap(chat) == 3
        chat.write("resumed", "codex", "Q4", "A4", cwd=tmp_path)
        binding = await resume()
        assert not binding.interrupted and binding.receipt == "resumed-done"


def test_an_interrupted_injection_is_remembered_until_the_thread_catches_up(
    chat,
):
    chat.write("t1", "codex", "Q1", "A1")
    chat.write("t2", "claude-agent", "Q2", "A2")
    assert not chat.resume().injection_unconfirmed
    chat.begin("t3", "codex", "继续", dispatch=NATIVE)
    chat.end("t3", "failed")
    state = chat.resume()
    assert state.injection_unconfirmed and state.handoff_after == 1
    # Text delivery leaves no such doubt, and a completed turn settles it.
    assert not chat.resume("claude-agent").injection_unconfirmed
    chat.write("t4", "codex", "继续", "A4")
    assert not chat.resume().injection_unconfirmed


def test_transport_is_explicit_and_requires_handoff():
    for match, capabilities in (
        ("transport", dict(session_handoff=True, handoff_transport="invalid")),
        ("verified_resume", dict(session_handoff=True)),
        ("session_handoff", dict(handoff_transport="native")),
    ):
        with pytest.raises(SDKError, match=match):
            HarnessCapabilities(**capabilities)
