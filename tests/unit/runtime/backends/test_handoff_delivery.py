# -*- coding: utf-8 -*-
"""History is sent to a Harness only to close a gap in what it has seen."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.plugins.harnesses import (
    HarnessAttachment,
    HarnessAttachmentKind,
    HarnessCallContext,
    HarnessCapabilities,
    HarnessCommand,
    HarnessEvent,
    HarnessEventKind,
    HarnessPreparedTurn,
    HarnessRunRequest,
)
from qwenpaw.runtime.backends.execution import BackendExecution, HarnessResumeError
from qwenpaw.runtime.backends.session import resolve_chat_harness
from qwenpaw.schemas import AgentRequest, Message, TextContent

CHAT = dict(session_id="chat", user_id="owner", channel="console")


def said(message_id, text, role="user"):
    return Message(
        id=message_id, role=role, content=[TextContent(text=text)]
    ).completed()


def write(catalog, turn, harness, question, answer, *, legacy=False, cwd=None):
    catalog.start_turn(**CHAT, turn_id=turn, harness=None if legacy else harness)
    for ordinal, message in enumerate(
        (said(turn + "-q", question), said(turn + "-a", answer, "assistant"))
    ):
        catalog.upsert_message(
            **CHAT, turn_id=turn, ordinal=ordinal, message=message
        )
    if harness != "qwenpaw":
        thread = {"provider": harness, "external_session_id": harness + "-1"}
        if cwd is not None:
            thread.update(namespace="account", cwd=str(cwd))
        for kind, data in (
            ("session_bound", thread),
            ("turn_boundary", {**thread, "boundary_id": turn + "-done"}),
        ):
            catalog.record_provider_fact(
                **CHAT, turn_id=turn, kind=kind, data=data
            )
    catalog.finish_turn(**CHAT, turn_id=turn, status="completed")


@pytest.fixture(name="catalog")
def make_catalog(tmp_path):
    catalog = TranscriptCatalog(tmp_path)
    yield catalog
    catalog.close()


def gap(catalog, harness):
    """The handoff start the runtime derives for a Harness, or None."""
    state = catalog.harness_resume_state(**CHAT, harness=harness)
    return state.handoff_after


def test_gap_tracks_completed_turns_across_switches(catalog):
    assert gap(catalog, "codex") is None  # a new chat
    write(catalog, "t1", "codex", "Q1", "A1")
    assert gap(catalog, "codex") is None
    assert gap(catalog, "claude-agent") == 0  # first visit: everything
    write(catalog, "t2", "claude-agent", "Q2", "A2")
    assert gap(catalog, "claude-agent") is None
    assert gap(catalog, "codex") == 1
    write(catalog, "t3", "claude-agent", "继续", "A3")
    assert gap(catalog, "claude-agent") is None  # the same Harness, twice
    assert gap(catalog, "codex") == 1
    write(catalog, "t4", "codex", "Q4", "A4")
    assert gap(catalog, "codex") is None  # caught up after switching back
    assert gap(catalog, "claude-agent") == 3
    write(catalog, "t5", "qwenpaw", "Q5", "A5")
    assert gap(catalog, "codex") == 4 and gap(catalog, "claude-agent") == 3


async def test_preferences_preserve_legacy_routing_until_explicit_reset(
    catalog, tmp_path
):
    write(catalog, "old", "codex", "Q", "A", legacy=True)
    manager = ChatManager(repo=JsonChatRepository(tmp_path / "chats.json"))
    chat = await manager.create_chat(ChatSpec(**CHAT))
    await manager.set_session_backend(
        chat.id, "codex", preferences={"model": "small"}, preferences_only=True
    )
    saved = await manager.get_chat(chat.id)
    settings = saved.meta["runtime_context"]["harness_settings"]
    assert settings["codex"]["model"] == "small"
    assert await resolve_chat_harness("qwenpaw", saved, catalog) == "codex"

    await manager.set_session_backend(chat.id, None)
    saved = await manager.set_session_backend(
        chat.id,
        "qwenpaw",
        preferences={"model": "large"},
        preferences_only=True,
    )
    assert await resolve_chat_harness("qwenpaw", saved, catalog) == "qwenpaw"


async def run_command(catalog, cwd, command, *events):
    """Exercise command dispatch and recording with only the plugin stubbed."""
    capabilities = HarnessCapabilities(
        session_handoff=True,
        verified_resume=True,
        commands=(HarnessCommand(command),),
    )
    entry = SimpleNamespace(
        spec=SimpleNamespace(id="codex", capabilities=capabilities)
    )
    descriptor = SimpleNamespace(status="available", capabilities=capabilities)
    runtime = BackendExecution(
        cwd,
        workspace=SimpleNamespace(transcript_store=catalog),
        registry=SimpleNamespace(describe=lambda _: descriptor),
    )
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

    runtime._invocation = invocation  # pylint: disable=protected-access
    request = AgentRequest(
        **CHAT, request_id=command, input=[said(command, "/" + command)]
    )
    recorder = TranscriptRecorder(
        store=catalog, request=request, harness="codex"
    )
    await recorder.start()
    async for event in runtime._produce(
        entry, request, {}, cwd
    ):  # pylint: disable=protected-access
        await recorder.observe(event)
    assert recorder.finished and event.status == "completed", event
    backend.run_command.assert_awaited_once()
    return runtime


@pytest.mark.parametrize("replaced", [True, False])
async def test_diverged_thread_explains_why_a_new_thread_is_needed(
    catalog, tmp_path, replaced
):
    write(catalog, "old", "codex", "Q", "A", cwd=tmp_path)
    if replaced:
        catalog.start_turn(
            **CHAT, turn_id="new", replaces_turn_id="old", harness="qwenpaw"
        )
        catalog.finish_turn(**CHAT, turn_id="new", status="completed")
    else:
        catalog.start_turn(**CHAT, turn_id="new", harness="codex")
        catalog.record_provider_fact(
            **CHAT, turn_id="new", kind="turn_boundary",
            data={
                "provider": "codex",
                "external_session_id": "codex-1",
                "boundary_id": "partial",
            },
        )
        catalog.finish_turn(**CHAT, turn_id="new", status="failed")
    descriptor = SimpleNamespace(
        status="available",
        capabilities=HarnessCapabilities(
            session_handoff=True, verified_resume=True
        ),
    )
    runtime = BackendExecution(
        tmp_path,
        workspace=SimpleNamespace(transcript_store=catalog),
        registry=SimpleNamespace(describe=lambda _: descriptor),
    )
    with pytest.raises(HarnessResumeError) as changed:
        await runtime.resume_binding("codex", CHAT, cwd=tmp_path)
    detail = changed.value.detail()
    assert detail["action"] == (
        "replace_diverged_thread" if replaced else "replace_incomplete_thread"
    )
    assert detail["replacement"]["project"] == str(tmp_path)


async def test_compact_advances_native_receipt_without_closing_gap(
    catalog, tmp_path
):
    write(catalog, "t1", "codex", "already seen", "A1", cwd=tmp_path)
    write(catalog, "t2", "claude-agent", "missing condition", "A2")
    runtime = await run_command(
        catalog,
        tmp_path,
        "compact",
        HarnessEvent(
            HarnessEventKind.SESSION_BOUND,
            data={"external_session_id": "codex-1"},
        ),
        HarnessEvent(
            HarnessEventKind.TURN_BOUNDARY,
            data={
                "external_session_id": "codex-1",
                "boundary_id": "compacted",
            },
        ),
    )
    binding = await runtime.resume_binding("codex", CHAT, cwd=tmp_path)
    assert binding.thread_id == "codex-1" and binding.receipt == "compacted"
    with pytest.raises(HarnessResumeError) as changed:
        await runtime.resume_binding("codex", CHAT, cwd=tmp_path / "other")
    detail = changed.value.detail()
    assert detail["previous_project"] == str(tmp_path)
    assert detail["replacement"]["project"] == str(tmp_path / "other")
    assert gap(catalog, "codex") == 1
    prompt = await deliver(
        catalog, "continue", after_turn=gap(catalog, "codex")
    )
    assert (
        prompt.count("missing condition") == 1 and "already seen" not in prompt
    )
    write(catalog, "t4", "codex", "continue", "A4", cwd=tmp_path)
    assert gap(catalog, "codex") is None


async def test_sessionless_command_allows_first_send_but_not_lost_binding(
    catalog, tmp_path
):
    runtime = await run_command(
        catalog,
        tmp_path,
        "status",
        HarnessEvent(
            HarnessEventKind.SESSION_BOUND, data={"external_session_id": ""}
        ),
    )
    assert await runtime.resume_binding("codex", CHAT, cwd=tmp_path) is None
    catalog.start_turn(**CHAT, turn_id="lost", harness="codex")
    catalog.finish_turn(**CHAT, turn_id="lost", status="completed")
    with pytest.raises(HarnessResumeError, match="No original thread"):
        await runtime.resume_binding("codex", CHAT, cwd=tmp_path)


@pytest.mark.parametrize("status", ["failed", "cancelled"])
async def test_only_dispatched_foreign_failure_opens_gap(catalog, status):
    write(catalog, "t1", "codex", "Q1", "A1")
    for turn, harness, dispatched, replaces in (
        ("retry", "claude-agent", True, "t1"),
        ("draft", "claude-agent", False, None),
        ("own", "codex", True, None),
        ("foreign", "claude-agent", True, None),
    ):
        assert gap(catalog, "codex") is None
        catalog.start_turn(
            **CHAT, turn_id=turn, harness=harness, replaces_turn_id=replaces
        )
        catalog.upsert_message(
            **CHAT,
            turn_id=turn,
            ordinal=0,
            message=said(turn, turn + " action"),
        )
        if dispatched:
            catalog.record_delivery(
                **CHAT,
                turn_id=turn,
                phase="dispatch",
                data={"harness": harness},
            )
        catalog.finish_turn(**CHAT, turn_id=turn, status=status)
    assert gap(catalog, "codex") == 1
    prompt = await deliver(
        catalog, "continue", after_turn=gap(catalog, "codex")
    )
    assert (
        "status=unconfirmed" in prompt and "Not confirmed finished" in prompt
    )
    assert prompt.count("foreign action") == 1 and "draft action" not in prompt
    assert "retry action" not in prompt
    write(catalog, "t6", "codex", "continue", "A6")
    assert gap(catalog, "codex") is None


class Backend:
    def __init__(self):
        self.prompts = []

    @asynccontextmanager
    async def prepare_turn(self, context, binding):
        self.open_turn = HarnessPreparedTurn("account", "thread-1", handle=object())
        try:
            yield self.open_turn
        finally:
            self.open_turn = None

    async def run_turn(self, context, request):
        assert request.prepared is self.open_turn and self.open_turn is not None
        self.request = request
        self.prompts.append(request.prompt)
        yield HarnessEvent(HarnessEventKind.COMPLETED)


class InjectingBackend(Backend):
    """A runtime that can store quoted history as thread items."""

    def __init__(self, accepts=True):
        super().__init__()
        self.accepts, self.injected = accepts, []

    async def inject_history(self, context, prepared, messages):
        assert prepared.thread_id == "thread-1" and not self.prompts
        self.injected.append(messages)
        return self.accepts


async def deliver(catalog, prompt, backend=None, *, harness="codex", capabilities=None, **arguments):
    """Run the host's prepared-turn path and return what the plugin received."""
    execution = object.__new__(BackendExecution)
    execution._store = catalog  # pylint: disable=protected-access
    execution._recall_mcp = None  # pylint: disable=protected-access
    capabilities = capabilities or HarnessCapabilities(
        session_handoff=True, verified_resume=True,
        handoff_transport=(
            "native" if isinstance(backend, InjectingBackend)
            else "document" if isinstance(backend, DocumentBackend)
            else "inline"
        ),
        attachments=True,
    )
    execution._entry = lambda harness: SimpleNamespace(  # pylint: disable=protected-access
        spec=SimpleNamespace(capabilities=capabilities)
    )
    backend = backend or Backend()
    context = SimpleNamespace(**CHAT, cwd="/project", thread_binding=None)
    events = [
        event
        async for event in execution._run_prepared(  # pylint: disable=protected-access
            harness, backend, context, HarnessRunRequest(prompt), **arguments
        )
    ]
    assert events[0].kind == HarnessEventKind.SESSION_BOUND
    [received] = backend.prompts
    return received


async def test_fresh_acp_after_restart_gets_prior_same_harness_turn(tmp_path):
    catalog = TranscriptCatalog(tmp_path)
    write(catalog, "acp-1", "acp", "Use release B", "The rollback file is ready")
    catalog.close()
    catalog = TranscriptCatalog(tmp_path)
    try:
        assert gap(catalog, "acp") is None
        received = await deliver(
            catalog, "continue", harness="acp", after_turn=None,
            capabilities=HarnessCapabilities(session_handoff=True),
        )
        assert received.count("Use release B") == 1
        assert received.count("The rollback file is ready") == 1
        assert "recall_history" not in received
        assert received.endswith("</system-info>\n\ncontinue")
    finally:
        catalog.close()


def test_legacy_continuity_ends_at_first_foreign_dispatch(catalog):
    write(catalog, "old", "codex", "original question", "original answer", legacy=True)
    state = lambda: catalog.harness_resume_state(**CHAT, harness="codex")
    assert state().legacy_codex
    write(catalog, "again", "codex", "continue", "next answer")
    assert state().legacy_codex and state().covered == 2
    catalog.start_turn(**CHAT, turn_id="foreign", harness="claude-agent")
    assert state().legacy_codex
    catalog.record_delivery(
        **CHAT, turn_id="foreign", phase="dispatch", data={"harness": "claude-agent"}
    )
    assert not state().legacy_codex
    catalog.finish_turn(**CHAT, turn_id="foreign", status="failed")
    assert not state().legacy_codex


async def test_plugin_receives_the_user_text_unchanged_without_a_gap(catalog):
    write(catalog, "t1", "codex", "只读检查，必须保留回滚脚本。", "A1")
    write(catalog, "t2", "codex", "Q2", "A2")
    for text in ("继续", "continue", "先讨论方案，不要动文件。"):
        received = await deliver(catalog, text, after_turn=gap(catalog, "codex"))
        assert received.encode() == text.encode()


def test_a_harness_without_an_attachment_channel_is_told_where_files_are(tmp_path):
    from qwenpaw.plugins._harness_http import _console_capabilities

    stored = tmp_path / "media" / ("a" * 32 + "_spec.txt")
    picture = tmp_path / "media" / ("b" * 32 + "_图.png")
    files = (
        HarnessAttachment(HarnessAttachmentKind.FILE, stored, "spec.txt"),
        # Without a display name, the stored name loses its random prefix.
        HarnessAttachment(HarnessAttachmentKind.IMAGE, picture, picture.name),
    )
    notes = (
        f'User uploaded a file "spec.txt", downloaded to {stored}\n'
        f'User uploaded a file "图.png", downloaded to {picture}'
    )
    named = BackendExecution._name_uploads(HarnessRunRequest("看附件", files))
    assert named.prompt == "看附件\n" + notes and named.attachments == ()
    # A message that is only files still says something.
    assert BackendExecution._name_uploads(HarnessRunRequest("", files)).prompt == notes
    for native, paths in ((True, False), (False, True), (False, False)):
        shown = _console_capabilities(
            HarnessCapabilities(attachments=native, session_handoff=True, attachment_paths=paths)
        )
        assert shown["attachments"] is (native or paths)


async def test_plugin_receives_only_the_turns_it_missed(catalog):
    write(catalog, "t1", "codex", "Q1-from-codex-thread", "A1-from-codex-thread")
    write(catalog, "t2", "claude-agent", "Q2-missed", "A2-missed")
    write(catalog, "t3", "qwenpaw", "Q3-missed", "A3-missed")
    assert gap(catalog, "codex") == 1
    received = await deliver(catalog, "继续", after_turn=gap(catalog, "codex"))
    assert received.startswith(
        "<system-info>\n[chat history] The turns below happened in this chat since "
        "your last turn. They remain durable in conversation history. This is "
        "ARCHIVED HISTORY for reference only — NOT the live conversation."
    )
    # The block closes after the seam, and the user's text follows as written.
    assert received.endswith(
        "═ END OF ARCHIVED HISTORY ═══════════════\n\nThe CURRENT LIVE TURN is the "
        "message that follows this block. Answer the USER message there.\n"
        "</system-info>\n\n继续"
    )
    assert received.count("— seq=#") == 4 and "not shown below" not in received
    for text in ("Q2-missed", "A2-missed", "Q3-missed", "A3-missed"):
        assert received.count(text) == 1
    assert "from-codex-thread" not in received
    assert "recall_history" not in received  # this plugin has no recall tool

    # A first visit, a confirmed replacement thread and a regeneration start
    # from the first visible turn.
    first_visit = await deliver(catalog, "继续", after_turn=0)
    replaced = await deliver(
        catalog, "继续", after_turn=1, replacement={"previous_thread_id": "old"}
    )
    for whole in (first_visit, replaced):
        assert whole.count("— seq=#") == 6
        assert "[chat history] The turns below are earlier turns of this chat." in whole
        assert "Q1-from-codex-thread" in whole

    # After the catch-up turn completes, the next message is sent as written.
    write(catalog, "t4", "codex", "继续", "A4")
    assert await deliver(catalog, "next", after_turn=gap(catalog, "codex")) == "next"


async def test_history_becomes_thread_items_when_the_runtime_can_store_them(catalog):
    write(catalog, "t1", "codex", "Q1-own", "A1-own")
    write(catalog, "t2", "claude-agent", "Q2-missed", "A2-missed")
    backend = InjectingBackend()
    received = await deliver(catalog, "继续", backend, after_turn=gap(catalog, "codex"))
    assert received == "继续"
    [items] = backend.injected
    assert [role for role, _ in items] == ["user", "user", "assistant"]
    note, question, answer = (text for _, text in items)
    assert note.startswith(
        "<system-info>\n[chat history] The turns below happened in this chat since"
    )
    assert note.endswith("</system-info>") and "not shown below" not in note
    assert question == "— seq=#2.0.0 role=user\nQ2-missed"
    assert answer == "— seq=#2.1.0 role=assistant\nA2-missed"
    assert not any(
        "CURRENT LIVE TURN" in text or "END OF ARCHIVED HISTORY" in text
        for _, text in items
    )
    # Nothing to close: the runtime is not asked to store anything.
    backend = InjectingBackend()
    assert await deliver(catalog, "继续", backend, after_turn=None) == "继续"
    assert not backend.injected


@pytest.mark.parametrize("accepts", [True, False])
async def test_native_budget_keeps_middle_of_large_record(catalog, accepts):
    class SizedBackend(InjectingBackend):
        @asynccontextmanager
        async def prepare_turn(self, context, binding):
            self.open_turn = HarnessPreparedTurn(
                "account", "thread-1", object(), handoff_budget=budget
            )
            yield self.open_turn

    original = "清单" * 12000 + "红杉-1358" + "清单" * 12000
    write(catalog, "a", "claude-agent", original, "已收")
    budget = AsyncMock(return_value=180000)
    backend = SizedBackend(accepts)
    received = await deliver(catalog, "查贴纸", backend, after_turn=0)
    budget.assert_awaited_once_with("查贴纸")
    assert original in backend.injected[0][1][1]
    if accepts:
        assert received == "查贴纸"
    else:
        assert original in received and received.endswith("查贴纸")
    budget.return_value = 0
    backend = SizedBackend()
    await deliver(catalog, "继续", backend, after_turn=0)
    assert not any("红杉-1358" in text for _, text in backend.injected[0])


async def test_unconfirmed_native_write_never_resubmits_history_inline(catalog):
    from qwenpaw.plugins.errors import SDKError

    write(catalog, "t1", "claude-agent", "question", "answer")
    backend = InjectingBackend(accepts=None)
    with pytest.raises(SDKError, match="inject_history"):
        await deliver(catalog, "继续", backend, after_turn=0)
    assert len(backend.injected) == 1
    assert not backend.prompts


async def test_history_falls_back_to_text_when_it_cannot_be_stored(catalog):
    write(catalog, "t1", "codex", "Q1-own", "A1-own")
    write(catalog, "t2", "claude-agent", "Q2-missed", "A2-missed")
    declined = InjectingBackend(accepts=False)
    received = await deliver(catalog, "继续", declined, after_turn=1)
    assert len(declined.injected) == 1
    assert received.startswith("<system-info>\n[chat history] ")
    assert received.endswith("</system-info>\n\n继续")
    assert received.count("Q2-missed") == 1
    assert "harness=" not in received
    # An earlier injection into this thread never got its confirmation.
    skipped = InjectingBackend()
    inline = await deliver(catalog, "继续", skipped, after_turn=1, allow_injection=False)
    assert not skipped.injected and inline == received


async def test_declined_injection_records_actual_inline_delivery(catalog, tmp_path):
    write(catalog, "earlier", "claude-agent", "question", "answer")
    catalog.start_turn(**CHAT, turn_id="now", harness="codex", claim_delivery=True)
    catalog.record_provider_fact(
        **CHAT, turn_id="now", kind="session_bound",
        data={"provider": "codex", "external_session_id": "thread-1"},
    )
    prompt = await deliver(
        catalog, "continue", InjectingBackend(accepts=False), after_turn=0, turn_id="now"
    )
    catalog.finish_turn(**CHAT, turn_id="now", status="failed")
    with sqlite3.connect(next((tmp_path / "transcripts").glob("*.db"))) as db:
        facts = [
            (kind, json.loads(payload)) for kind, payload in db.execute(
                "SELECT event_type, payload_json FROM event_log WHERE turn_id='now' "
                "AND event_type IN ('harness.dispatch', 'harness.fallback') ORDER BY seq"
            )
        ]
    assert [kind for kind, _ in facts] == ["harness.dispatch", "harness.fallback"]
    assert facts[0][1]["handoff_delivery"] == "native"
    actual = facts[1][1]
    assert actual["handoff_delivery"] == "inline"
    prefix = prompt.removesuffix("continue")
    assert actual["handoff_sha256"] == hashlib.sha256(prefix.encode()).hexdigest()
    assert catalog.delivery_status(**CHAT, turn_id="now") == "unknown"
    assert not catalog.harness_resume_state(**CHAT, harness="codex").injection_unconfirmed


def test_an_interrupted_injection_is_remembered_until_the_thread_catches_up(catalog):
    write(catalog, "t1", "codex", "Q1", "A1")
    write(catalog, "t2", "claude-agent", "Q2", "A2")
    assert not catalog.harness_resume_state(**CHAT, harness="codex").injection_unconfirmed
    catalog.start_turn(**CHAT, turn_id="t3", harness="codex")
    catalog.upsert_message(**CHAT, turn_id="t3", ordinal=0, message=said("t3-q", "继续"))
    catalog.record_delivery(
        **CHAT,
        turn_id="t3",
        phase="dispatch",
        data={"harness": "codex", "thread_id": "codex-1", "handoff_delivery": "native"},
    )
    catalog.finish_turn(**CHAT, turn_id="t3", status="failed")
    state = catalog.harness_resume_state(**CHAT, harness="codex")
    assert state.injection_unconfirmed and state.needs_handoff and state.covered == 1
    # Text delivery leaves no such doubt, and a completed turn settles it.
    assert not catalog.harness_resume_state(**CHAT, harness="claude-agent").injection_unconfirmed
    write(catalog, "t4", "codex", "继续", "A4")
    assert not catalog.harness_resume_state(**CHAT, harness="codex").injection_unconfirmed


class DocumentBackend(Backend):
    def __init__(self, limit):
        super().__init__()
        self.budget = AsyncMock(return_value=limit)

    @asynccontextmanager
    async def prepare_turn(self, context, binding):
        yield HarnessPreparedTurn(
            "account", "thread-1", object(), handoff_budget=self.budget
        )

    async def run_turn(self, context, request):
        self.request = request
        self.prompts.append(request.prompt)
        yield HarnessEvent(HarnessEventKind.COMPLETED)


def test_transport_is_explicit_and_requires_handoff():
    from qwenpaw.plugins.errors import SDKError

    with pytest.raises(SDKError, match="transport"):
        HarnessCapabilities(session_handoff=True, handoff_transport="invalid")
    for mode in ("document", "native"):
        with pytest.raises(SDKError, match="session_handoff"):
            HarnessCapabilities(handoff_transport=mode)


async def test_budget_alone_does_not_opt_in_to_document_transport(catalog):
    write(catalog, "t1", "qwenpaw", "code?", "redwood-1358")
    backend = DocumentBackend(65536)
    prompt = await deliver(
        catalog, "continue", backend, harness="text-only", after_turn=0,
        capabilities=HarnessCapabilities(session_handoff=True, verified_resume=True),
    )
    assert prompt.count("redwood-1358") == 1 and prompt.endswith("continue")
    assert not backend.request.history and backend.request.history_path is None


@pytest.mark.parametrize("transport", ["inline", "native", "document"])
async def test_same_gap_for_a_new_plugin_without_a_budget_callback(catalog, transport):
    write(catalog, "one", "third-party", "seen-question", "seen-answer")
    write(catalog, "two", "qwenpaw", "missed-question", "missed-answer")
    backend = InjectingBackend()
    capabilities = HarnessCapabilities(
        session_handoff=True, verified_resume=True, handoff_transport=transport,
    )
    await deliver(
        catalog, "continue", backend, harness="third-party",
        after_turn=gap(catalog, "third-party"), capabilities=capabilities,
    )
    request = backend.request
    content = {
        "inline": request.prompt.removesuffix("continue"),
        "native": "".join(text for items in backend.injected for _, text in items),
        "document": request.history,
    }
    assert request.prompt.endswith("continue")
    assert [k for k, value in content.items() if value] == [transport]
    assert "seen-" not in content[transport]
    assert content[transport].count("missed-question") == 1
    assert content[transport].count("missed-answer") == 1


async def test_document_delivers_the_whole_gap_or_a_private_file(
    catalog, tmp_path
):
    write(catalog, "old", "claude-agent", "seen", "already delivered")
    original = "首行\n" + "纸" * 60000 + "\n最后一行"
    write(
        catalog, "a", "codex", 'Q1 {"access_token":"MUST_NOT_LEAK"}', original
    )
    write(catalog, "b", "qwenpaw", "Q2", "A2")
    gap_start = gap(catalog, "claude-agent")
    backend = DocumentBackend(300000)
    assert (
        await deliver(catalog, "只改标题", backend, after_turn=gap_start) == "只改标题"
    )
    req = backend.request
    backend.budget.assert_awaited_once_with("只改标题")
    assert req.history_path is None and "seen" not in req.history
    assert (
        "MUST_NOT_LEAK" not in req.history
        and "[secret redacted]" in req.history
    )
    assert original in req.history and req.history.endswith("第3轮·助手：A2\n")
    assert not list(tmp_path.rglob("*.handoff-*.txt"))
    raw = req.history.encode()
    backend = DocumentBackend(len(raw) - 1)
    await deliver(catalog, "只改标题", backend, after_turn=gap_start)
    req = backend.request
    file = req.history_path
    assert file.parent == tmp_path / "transcripts"
    assert file.read_bytes() == raw and "首行" not in req.history
    assert (
        req.prompt == "只改标题"
        and "2～3" in req.history
        and str(file) in req.history
    )
    assert not file.stat().st_mode & 0o222
    exact = catalog.handoff_document(
        **CHAT, budget=len(raw), after_turn=gap_start
    )
    assert (
        exact.path is None and exact.sha256 == hashlib.sha256(raw).hexdigest()
    )
    backend = DocumentBackend(0)
    await deliver(catalog, "继续", backend, after_turn=None)
    backend.budget.assert_not_awaited()
    assert backend.request.prompt == "继续" and not backend.request.history
    assert file.read_bytes() == raw
    staged = catalog.stage_session_deletion(**CHAT)
    assert not file.exists()
    catalog.restore_staged_session_deletion(staged)
    assert file.read_bytes() == raw
    catalog.write_runtime_state(**CHAT, state={}, reset_context=True)
    assert not file.exists()
    assert catalog.handoff_document(**CHAT, budget=1, after_turn=0) is None
    write(catalog, "fresh", "codex", "new question", "new answer")
    fresh = catalog.handoff_document(**CHAT, budget=1, after_turn=0)
    assert "首行" not in fresh.path.read_text(encoding="utf-8")
    assert catalog.delete_session(**CHAT) and not fresh.path.exists()


async def test_snapshot_grants_follow_only_the_verified_thread(catalog, tmp_path):
    write(catalog, "a", "codex", "earlier", "answer")
    catalog.start_turn(**CHAT, turn_id="t", harness="claude-agent", claim_delivery=True)
    backend = DocumentBackend(0)
    await deliver(
        catalog, "continue", backend, harness="claude-agent", after_turn=0, turn_id="t"
    )
    path = backend.request.history_path
    info = path.lstat()
    expected = {str(path): (info.st_dev, info.st_ino, info.st_ctime_ns)}

    def bind(turn, thread, account="account", project="/project"):
        for kind in ("session_bound", "turn_boundary"):
            catalog.record_provider_fact(
                **CHAT,
                turn_id=turn,
                kind=kind,
                data=dict(
                    provider="claude-agent", namespace=account, cwd=project,
                    external_session_id=thread, boundary_id=turn,
                ),
            )
        catalog.finish_turn(**CHAT, turn_id=turn, status="completed")

    bind("t", "thread-1")
    reopened = TranscriptCatalog(tmp_path)
    try:
        def grants(harness="claude-agent"):
            return reopened.harness_resume_state(**CHAT, harness=harness).history_files

        assert grants() == expected
        assert not grants("codex")
        catalog.start_turn(**CHAT, turn_id="next", harness="claude-agent")
        bind("next", "thread-1")
        assert grants() == expected
        for turn, thread, account, project in (
            ("moved", "thread-1", "account", "/different"),
            ("logout", "thread-1", "other", "/project"),
            ("new", "thread-2", "account", "/project"),
        ):
            catalog.start_turn(**CHAT, turn_id=turn, harness="claude-agent")
            bind(turn, thread, account, project)
            assert not grants()
        catalog.write_runtime_state(**CHAT, state={}, reset_context=True)
        assert not grants() and not path.exists()
    finally:
        reopened.close()


def test_retry_cleans_only_the_staged_chat_snapshot(catalog):
    write(catalog, "q", "codex", "question", "answer")
    snap = catalog.handoff_document(**CHAT, budget=0, after_turn=0)
    storage_id = catalog.storage_id_for(**CHAT)
    staged = catalog.stage_session_deletion(**CHAT)
    leftover = dict(staged.files)[snap.path]
    assert leftover.exists()
    catalog.restore_staged_session_deletion(staged)
    assert catalog.delete_session(**CHAT)
    # A failed unlink left just the archive after removing the staged DB.
    leftover.write_text("leftover", encoding="utf-8")
    other = leftover.with_name(".deleting-other.db.handoff-test.txt")
    other.write_text("other", encoding="utf-8")
    catalog.cleanup_deletion_target({**CHAT, "storage_id": storage_id})
    assert not leftover.exists() and other.exists()


def test_handoff_document_excludes_replaced_and_refused_turns(catalog):
    write(catalog, "old", "codex", "Q1", "discard this")
    catalog.start_turn(
        **CHAT, turn_id="new", replaces_turn_id="old", harness="codex"
    )
    catalog.upsert_message(
        **CHAT,
        turn_id="new",
        ordinal=0,
        message=said("new-answer", "kept", "assistant"),
    )
    catalog.finish_turn(**CHAT, turn_id="new", status="completed")
    catalog.start_turn(
        **CHAT, turn_id="rejected", harness="codex", claim_delivery=True
    )
    catalog.upsert_message(
        **CHAT,
        turn_id="rejected",
        ordinal=0,
        message=said("reject", "excluded"),
    )
    catalog.record_delivery(
        **CHAT, turn_id="rejected", phase="dispatch", data={"harness": "codex"}
    )
    catalog.finish_turn(
        **CHAT,
        turn_id="rejected",
        status="failed",
        error={"code": "harness_provider_refusal"},
    )
    archive = catalog.handoff_document(**CHAT, budget=0, after_turn=0)
    assert archive.path.read_text(encoding="utf-8") == "第2轮·助手：kept\n"
