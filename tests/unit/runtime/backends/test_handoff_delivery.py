# -*- coding: utf-8 -*-
"""History is sent to a Harness only to close a gap in what it has seen."""

from __future__ import annotations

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
    return state["covered"] if state.get("needs_handoff") else None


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
        native_history_injection=isinstance(backend, InjectingBackend), attachments=True,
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
    assert state()["legacy_codex"]
    write(catalog, "again", "codex", "continue", "next answer")
    assert state()["legacy_codex"] and state()["covered"] == 2
    catalog.start_turn(**CHAT, turn_id="foreign", harness="claude-agent")
    assert state()["legacy_codex"]
    catalog.record_delivery(
        **CHAT, turn_id="foreign", phase="dispatch", data={"harness": "claude-agent"}
    )
    assert not state()["legacy_codex"]
    catalog.finish_turn(**CHAT, turn_id="foreign", status="failed")
    assert not state()["legacy_codex"]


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


async def test_history_falls_back_to_text_when_it_cannot_be_stored(catalog):
    write(catalog, "t1", "codex", "Q1-own", "A1-own")
    write(catalog, "t2", "claude-agent", "Q2-missed", "A2-missed")
    declined = InjectingBackend(accepts=False)
    received = await deliver(catalog, "继续", declined, after_turn=1)
    assert len(declined.injected) == 1
    assert received.startswith("<system-info>\n[chat history] ")
    assert received.endswith("</system-info>\n\n继续")
    assert received.count("Q2-missed") == 1
    # An earlier injection into this thread never got its confirmation.
    skipped = InjectingBackend()
    inline = await deliver(catalog, "继续", skipped, after_turn=1, allow_injection=False)
    assert not skipped.injected and inline == received


def test_an_interrupted_injection_is_remembered_until_the_thread_catches_up(catalog):
    write(catalog, "t1", "codex", "Q1", "A1")
    write(catalog, "t2", "claude-agent", "Q2", "A2")
    assert not catalog.harness_resume_state(**CHAT, harness="codex")["injection_unconfirmed"]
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
    assert state["injection_unconfirmed"] and state["needs_handoff"] and state["covered"] == 1
    # Text delivery leaves no such doubt, and a completed turn settles it.
    assert not catalog.harness_resume_state(**CHAT, harness="claude-agent")["injection_unconfirmed"]
    write(catalog, "t4", "codex", "继续", "A4")
    assert not catalog.harness_resume_state(**CHAT, harness="codex")["injection_unconfirmed"]
