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

from agentscope.state import AgentState

from qwenpaw._session_signals import (
    TRANSCRIPT_RECORDING_READY_KEY,
    TRANSCRIPT_TURN_ID_CONTEXT_KEY,
    TURN_COMMIT_KEY,
)
from qwenpaw.agents.react_agent import QwenPawAgent
from qwenpaw.app.chats.harness_history import budget_for_window
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.app.chats.session import DatabaseSession, SafeJSONSession
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.hooks.session.session_hook import SessionLoadHook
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
from qwenpaw.runtime.backends.handoff import build_handoff
from qwenpaw.runtime._state_utils import StateProxy
from qwenpaw.runtime.backends.session import (
    HarnessSessionBridge,
    resolve_chat_harness,
)
from qwenpaw.runtime.console_turn_state import CLIENT_ID, REGENERATE_FROM
from qwenpaw.runtime.hooks import HookContext
from qwenpaw.runtime.message_convert import _request_input_to_msgs
from qwenpaw.runtime.runtime import Runtime
from qwenpaw.schemas import AgentRequest, AgentResponse, Message
from tests.unit.app.harness_chat import CHAT, HarnessChat, fork, said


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


def says(text, ending=HarnessEventKind.COMPLETED):
    """What a plugin reports for a turn that writes ``text`` and then ends."""
    written = HarnessEvent(HarnessEventKind.TEXT_DELTA, text=text)
    return [written, HarnessEvent(ending)]


class Backend:
    """A plugin that also stores quoted history as thread items."""

    def __init__(self, accepts=True, budget=None, reply=None, thread=None):
        self.accepts, self.budget = accepts, budget
        self.reply = reply or [HarnessEvent(HarnessEventKind.COMPLETED)]
        self.thread = thread or "thread-1"
        self.prompts, self.injected = [], []

    @asynccontextmanager
    async def prepare_turn(self, context, binding):
        self.open_turn = HarnessPreparedTurn(
            "account",
            self.thread,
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
        self.cwd = context.cwd
        for event in self.reply:
            yield event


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


async def send(
    chat,
    cwd,
    text,
    backend,
    context=None,
    *,
    workspace=None,
    session=None,
    ends="completed",
    leaves=False,
    who=CHAT,
    **capabilities,
):
    """Send one Console message through the host. Only the plugin is a stub.

    The agent's ``workspace`` is the chat's project unless another is given.
    With a ``session``, the turn is also saved for the built-in agent.
    A browser that ``leaves`` has the whole answer, and closes the stream
    before the response that ends the turn. ``who`` sends it in another chat.
    """
    runtime = execution(chat, workspace or cwd, **capabilities)
    if session is not None:
        runtime._session_bridge = HarnessSessionBridge(session)
    spec = runtime._registry.describe("codex")
    entry = SimpleNamespace(
        spec=SimpleNamespace(id="codex", capabilities=spec.capabilities),
    )
    runtime._entry = lambda _: entry

    @asynccontextmanager
    async def invocation(entry, settings, **kwargs):
        yield backend, HarnessCallContext(
            kwargs["request_id"],
            **who,
            cwd=kwargs["cwd"],
            settings=settings,
            runtime_capabilities=None,
            resources=None,
        )

    runtime._invocation = invocation
    request = AgentRequest(
        **who,
        request_id=text,
        input=[said(text)],
        request_context=context or {},
    )
    recorder = TranscriptRecorder(
        store=chat.catalog,
        request=request,
        harness="codex",
    )
    await recorder.start()
    stream = runtime._produce(entry, request, {}, cwd)
    async for event in stream:
        await recorder.observe(event)
        whole = isinstance(event, Message) and event.status == "completed"
        if leaves and whole:
            # The host settles a stream that was left as a stopped turn.
            await stream.aclose()
            await recorder.finish("cancelled")
            break
    assert recorder.finished and event.status == ends, event
    return event


async def loaded(chat, session, who=CHAT, budget=16 * 1024, state=None):
    """The built-in agent as its next turn in a chat, or a copy, starts.

    It loads what was saved, or the ``state`` its hook loaded, and is handed
    the turns it missed.
    """
    resume = chat.catalog.harness_resume_state(**who, harness="qwenpaw")
    handoff = build_handoff(
        chat.catalog,
        who,
        after_turn=resume.handoff_after,
        transport="native",
        budget=budget,
        foreign_only=True,
    )
    if state is None:
        saved = (await session.get_session_state_dict(**who)).get("agent")
        state = (saved or {}).get("state") or {}
    agent = object.__new__(QwenPawAgent)
    agent.state = AgentState.model_validate(state)
    formatter = SimpleNamespace(supported_input_media_types=[])
    agent.model = SimpleNamespace(formatter=formatter)
    agent._harness_handoff = list(handoff.messages)
    agent._sanitize_loaded_context()
    return agent


async def built_in(chat, session, turn, question, answer, prompt=None, **load):
    """Answer one turn as the built-in agent does, and save its context.

    It adds its own copies of the question and the answer, under other ids.
    A plugin can put a ``prompt`` of its own in front of the question.
    """
    agent = await loaded(chat, session, **load)
    answer = said(answer, "assistant")
    # Only the turn's input matters to what the runtime does with a prompt.
    asked = HookContext(
        *[None] * 8,
        input_msgs=_request_input_to_msgs([question]),
    )
    if prompt:
        asked.inject_context(prompt)
    Runtime._apply_context_injections(asked)
    await agent._handle_incoming_messages(asked.input_msgs)
    agent.state.context.extend(_request_input_to_msgs([answer]))
    chat.begin(turn, "qwenpaw", question, answer)
    proxy = StateProxy()
    proxy.data = {"state": agent.state.model_dump(mode="json")}
    await session.save_turn_session_state(**CHAT, turn_id=turn, agent=proxy)
    chat.end(turn, "completed")


def regeneration(chat, card, attempt):
    """What the Console sends to regenerate the turn that a card shows.

    The card may be that of an earlier attempt. ``attempt`` names this one.
    """
    original = chat.regeneration_input(turn_id=card)
    target = original["client_message_id"] or {
        "message_id": original["message_id"],
    }
    return {REGENERATE_FROM: target, "delivery_id": attempt}


async def regenerating(chat, session, again, question="Q"):
    """Start a regeneration as the built-in agent does.

    Its turn is recorded, then the saved context is loaded without the turn
    that is replaced. Returns the turn's recorder and what its hook loaded.
    """
    asked = [said(question)]
    request = AgentRequest(**CHAT, input=asked, request_context=again)
    recorder = TranscriptRecorder(
        store=chat.catalog,
        request=request,
        harness="qwenpaw",
    )
    await recorder.start()
    workspace = SimpleNamespace(session=session, transcript_store=chat.catalog)
    ctx = SimpleNamespace(
        request=request,
        workspace=workspace,
        session_id=CHAT["session_id"],
        mode_state={},
    )
    await SessionLoadHook().run(ctx)
    return recorder, ctx


async def run_command(chat, cwd, command, *events, who=CHAT, **context):
    """Exercise command dispatch and recording with only the plugin stubbed."""
    result = (*events, *says("done"))
    backend = SimpleNamespace(run_command=AsyncMock(return_value=result))
    turn = dict(who=who, commands=(HarnessCommand(command),))
    await send(chat, cwd, "/" + command, backend, context, **turn)
    backend.run_command.assert_awaited_once()


def older(chat, turn, facts, thread="codex-1", who=CHAT):
    """Save a turn as the released version did: its facts, in their order.

    After the question comes the thread it was ``bound`` to, the ``receipt``
    of that thread or of one ``elsewhere``, and the ``reply``.
    """
    store, turn_id = chat.catalog, dict(who, turn_id=turn)
    store.start_turn(**turn_id)
    store.upsert_message(**turn_id, ordinal=0, message=said("Q"))
    for fact in facts.split():
        if fact == "reply":
            reply = said("A", "assistant")
            store.upsert_message(**turn_id, ordinal=1, message=reply)
            continue
        on = "other" if fact == "elsewhere" else thread
        data = {"provider": "codex", "external_session_id": on}
        if fact != "bound":
            data["boundary_id"] = turn + "-done"
        kind = "session_bound" if fact == "bound" else "turn_boundary"
        store.record_provider_fact(**turn_id, kind=kind, data=data)
    store.finish_turn(**turn_id, status="completed")


# An ordinary turn reported where its thread ends before any reply. /skills
# and /status looked something up, and reported only the thread.
ANSWERED, COMMAND = "bound receipt reply", "bound reply"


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


@pytest.mark.parametrize("channel", ["console", "telegram"])
async def test_a_command_leaves_a_legacy_thread_trusted(
    chat,
    tmp_path,
    channel,
):
    """A thread bound before accounts were recorded has only its receipt."""
    who = dict(CHAT, channel=channel)
    older(chat, "old", ANSWERED, who=who)
    thread = {"external_session_id": "codex-1", "namespace": None}
    bound = HarnessEvent(HarnessEventKind.SESSION_BOUND, data=thread)
    await run_command(chat, tmp_path, "skills", bound, who=who)
    # The command tells nothing new about the thread.
    state = chat.catalog.harness_resume_state(**who, harness="codex")
    assert state.legacy_codex and "cwd" not in state.binding
    # On every channel, only its mark says that the turn was a command.
    with sqlite3.connect(next((tmp_path / "transcripts").glob("*.db"))) as db:
        marks = db.execute(
            "SELECT json_extract(payload_json,'$.managed_command') "
            "FROM event_log WHERE event_type='harness.dispatch'",
        ).fetchall()
    assert marks == [(1,)]


@pytest.mark.parametrize(
    "turns, forked, trusted",
    [
        # Commands only looked something up, in the chat or in a copy of it.
        ([ANSWERED, COMMAND, COMMAND], False, True),
        ([ANSWERED, COMMAND, COMMAND], True, True),
        # A command does not explain the unanswered question before it.
        ([ANSWERED, "bound", COMMAND], False, False),
        # A reply saved before the thread was reported is not a command's.
        ([ANSWERED, "reply bound"], False, False),
        # The turn went to another thread.
        ([ANSWERED, "bound elsewhere reply"], False, False),
        # No turn ever reported where the thread ends.
        ([COMMAND, COMMAND], False, False),
    ],
)
def test_an_older_thread_stays_trusted_while_only_commands_follow_its_receipt(
    chat,
    turns,
    forked,
    trusted,
):
    """Each turn is the facts that the released version saved for it."""
    store, who, thread = chat.catalog, CHAT, "codex-1"
    for number, facts in enumerate(turns, 1):
        older(chat, f"t{number}", facts, thread, who)
        if forked and number == 1:
            # A copy up to this turn has its receipt, and a thread of its own.
            who, thread = fork(chat, "t1"), "child"
            data = {"provider": "codex", "external_session_id": thread}
            store.record_provider_fact(**who, kind="session_bound", data=data)
    state = store.harness_resume_state(**who, harness="codex")
    assert state.legacy_codex is trusted
    if trusted:
        # The thread still ends with the first turn, and has missed nothing.
        assert (state.receipt, state.covered) == ("t1-done", 1)
        assert state.handoff_after is None
        assert state.legacy_fork_parent == ("codex-1" if forked else None)


@pytest.mark.parametrize("console", [False, True])
def test_only_a_recorded_dispatch_ends_an_older_thread(chat, console):
    """A reply that reached no model. Only the Console records its dispatch:
    elsewhere Codex continues its thread. Either way it is handed that turn."""
    older(chat, "old", ANSWERED)
    sent = {} if console else None
    chat.begin("local", "qwenpaw", "/help", "listed", dispatch=sent)
    unread = {"harness": "qwenpaw"}
    chat.record_delivery(turn_id="local", phase="unread", data=unread)
    chat.end("local", "completed")
    state = chat.resume()
    assert state.legacy_codex is not console and state.handoff_after == 1


@pytest.mark.parametrize(
    "message, command, receipt, covered",
    [
        (None, True, "inherited", 1),
        ("failed", False, "inherited", 1),
        ("completed", True, "own", 2),
    ],
)
async def test_a_forked_thread_keeps_the_receipt_it_inherited(
    chat,
    tmp_path,
    message,
    command,
    receipt,
    covered,
):
    """A command or a message binds the thread again, and names no receipt."""
    # What a native fork leaves in the copy: the turn its parent ended with,
    # and a thread of its own that is known by the receipt of that turn.
    place = {"namespace": "account", "cwd": str(tmp_path)}
    last = {"boundary_id": "inherited"}
    chat.begin("t1", "codex", "Q1", "A1")
    chat.native("t1", "codex", "turn_boundary", "parent", **last)
    chat.end("t1", "completed")
    forked = {"fork_receipt": "inherited", **place}
    chat.native(None, "codex", "session_bound", "child", **forked)
    thread = {"external_session_id": "child"}
    if message:
        # Only a message that completes reports a receipt of the thread's own.
        own = {**thread, "boundary_id": "own"}
        reply = says("partial", HarnessEventKind.ERROR)
        if message == "completed":
            done = HarnessEvent(HarnessEventKind.TURN_BOUNDARY, data=own)
            reply = [done, *says("A2")]
        backend = Backend(reply=reply, thread="child")
        await send(chat, tmp_path, "Q2", backend, ends=message)
    if command:
        bound = HarnessEvent(HarnessEventKind.SESSION_BOUND, data=thread)
        await run_command(chat, tmp_path, "skills", bound)
    state = chat.resume()
    assert state.binding["fork_receipt"] == "inherited"
    assert (state.receipt, state.covered) == (receipt, covered)


async def test_a_forked_thread_ends_when_the_turn_it_inherited_is_replaced(
    chat,
    tmp_path,
    resume,
):
    """The copy's thread still holds the answer that was regenerated."""
    place = {"namespace": "account", "cwd": str(tmp_path)}
    last = {"boundary_id": "inherited"}
    chat.begin("t1", "codex", "Q", "OLD")
    chat.native("t1", "codex", "turn_boundary", "parent", **last)
    chat.end("t1", "completed")
    forked = {"fork_receipt": "inherited", **place}
    chat.native(None, "codex", "session_bound", "child", **forked)
    assert (await resume()).thread_id == "child"
    chat.write("new", "qwenpaw", "Q", "NEW", replaces_turn_id="t1")
    state = chat.resume()
    assert state.superseded and state.diverged
    with pytest.raises(HarnessResumeError) as changed:
        await resume()
    assert changed.value.detail()["action"] == "replace_diverged_thread"
    # The thread that takes its place is handed the chat as it is now.
    replacement = {"previous_thread_id": "child"}
    handed = await deliver(chat, "continue", replacement=replacement)
    assert handed.count("NEW") == 1 and "OLD" not in handed


@pytest.mark.parametrize("harness", ["codex", "qwenpaw"])
@pytest.mark.parametrize("receipt", [False, True])
@pytest.mark.parametrize(
    "answers, later",
    [(["A"], False), ([], False), (["A"], True)],
)
async def test_regeneration_moves_a_legacy_chat_to_a_recorded_thread(
    chat,
    tmp_path,
    harness,
    receipt,
    answers,
    later,
):
    """Whether the browser names the question by its receipt or by its id.

    The built-in agent takes such a turn out of its context as well.
    """
    session = DatabaseSession(
        catalog=chat.catalog,
        legacy_save_dir=str(tmp_path / "sessions"),
    )

    async def old(turn, answers):
        """Save a turn as it was then: the question under an id of its own."""
        question = said("Q")
        if receipt:
            question.metadata = {CLIENT_ID: turn}
        chat.begin(turn, None, question, *answers)
        chat.bind(turn, "codex", turn + "-done")
        ready = {
            TRANSCRIPT_TURN_ID_CONTEXT_KEY: turn,
            TRANSCRIPT_RECORDING_READY_KEY: True,
        }
        asked = SimpleNamespace(role="user", content="Q")
        request = SimpleNamespace(**CHAT, input=[asked], request_context=ready)
        replies = [said(answer, "assistant") for answer in answers]
        await HarnessSessionBridge(session).append_turn(
            request=request,
            response=AgentResponse(output=replies),
            backend="codex",
        )
        chat.end(turn, "completed")

    async def saved():
        return (await session.get_session_state_dict(**CHAT))["agent"]

    def texts(state):
        return [m["content"][0]["text"] for m in state["state"]["context"]]

    # The same question twice, and the same answer: no text tells the turn
    # that is regenerated from the one before it.
    await old("t1", ["A"])
    await old("t2", answers)
    state = await saved()
    context = state["state"]["context"]
    assert context[2]["metadata"] == {"third_party_backend": "codex"}
    if later:
        # What was saved after the turn would stay next to its replacement.
        context.append(context[1])
        proxy = StateProxy()
        proxy.data = state
        await session.save_session_state(**CHAT, agent=proxy)
    # The new thread opens in the chat's project, under a known account. The
    # old one was started in the agent's own directory.
    project, workspace = tmp_path / "project", tmp_path / "workspace"
    again = regeneration(chat, "t2", "again")
    assert isinstance(again[REGENERATE_FROM], str) is receipt
    refused = "The regeneration target is no longer the last turn"
    if harness == "qwenpaw":
        if later:
            with pytest.raises(ValueError, match=refused):
                await regenerating(chat, session, again)
        else:
            _, ctx = await regenerating(chat, session, again)
            assert texts(ctx.session_state) == ["Q", "A"]
        return
    backend = Backend(reply=says("NEW"))
    ended = await send(
        chat,
        project,
        "Q",
        backend,
        again,
        workspace=workspace,
        session=session,
        ends="failed" if later else "completed",
    )
    kept = texts(await saved())
    if later:
        assert ended.error["message"] == refused
        assert not backend.prompts and kept == ["Q", "A", "Q", "A", "A"]
        return
    # Only the last turn went, with every answer it had.
    assert kept == ["Q", "A", "Q", "NEW"]
    assert len(backend.prompts) == 1 and backend.cwd == project
    runtime = execution(chat, workspace)
    binding = await runtime.resume_binding("codex", CHAT, cwd=project)
    assert (binding.thread_id, binding.namespace) == ("thread-1", "account")
    assert not binding.legacy
    assert chat.resume().binding["cwd"] == str(project)


async def test_regeneration_never_leaves_the_old_answer_saved(chat, tmp_path):
    session = DatabaseSession(
        catalog=chat.catalog,
        legacy_save_dir=str(tmp_path / "sessions"),
    )

    async def saved():
        state = (await session.get_session_state_dict(**CHAT))["agent"]
        return [m["content"][0]["text"] for m in state["state"]["context"]]

    # The built-in agent saves its own copies of a turn, under other ids.
    # Without a receipt from the browser, that saved turn cannot be found to
    # take it out. Nothing is sent: a plugin without a single method is never
    # called. Asking again from the failed attempt asks for the same turn.
    await built_in(chat, session, "native", said("Q1"), "A1")
    for attempt, card in (("one", "native"), ("two", "delivery_id:one")):
        refused = await send(
            chat,
            tmp_path,
            "Q1",
            SimpleNamespace(),
            regeneration(chat, card, attempt),
            session=session,
            ends="failed",
        )
        assert refused.error["message"] == (
            "The regeneration target is no longer the last turn"
        )
        assert await saved() == ["Q1", "A1"]
        assert chat.latest_delivery_notice() == "not_sent"
    assert "A1" in chat.public_handoff(budget=4096)
    # A reply that reached no model saved nothing, so there is nothing to
    # take out. Its replacement is sent and added.
    chat.write("direct", "qwenpaw", "Q2", "A2")
    backend = Backend()
    retry = regeneration(chat, "direct", "three")
    await send(chat, tmp_path, "Q2", backend, retry, session=session)
    assert len(backend.prompts) == 1
    assert await saved() == ["Q1", "A1", "Q2"]


async def test_only_a_console_chat_regenerates_through_a_harness(
    chat,
    tmp_path,
):
    """A request from another channel can carry what the Console asks with."""
    session = DatabaseSession(
        catalog=chat.catalog,
        legacy_save_dir=str(tmp_path / "sessions"),
    )
    other = dict(CHAT, channel="dingtalk")
    turn = dict(session=session, who=other)
    await send(chat, tmp_path, "Q", Backend(reply=says("A")), **turn)
    saved = await session.get_session_state_dict(**other)
    asked = chat.catalog.get_page(**other).messages[0]
    again = {REGENERATE_FROM: {"message_id": asked.id}}
    backend = Backend(reply=says("NEW"), thread="again")
    refused = await send(
        chat,
        tmp_path,
        "Q",
        backend,
        again,
        ends="failed",
        **turn,
    )
    assert refused.error["message"] == (
        "This Harness cannot regenerate this request"
    )
    # Nothing was sent, and the turn that was answered is still saved.
    assert not backend.prompts
    assert await session.get_session_state_dict(**other) == saved


@pytest.mark.parametrize("harness", ["codex", "qwenpaw"])
async def test_a_regeneration_that_is_left_keeps_the_saved_turn(
    chat,
    tmp_path,
    harness,
):
    """The new context was ready to save when the browser left."""
    session = DatabaseSession(
        catalog=chat.catalog,
        legacy_save_dir=str(tmp_path / "sessions"),
    )

    async def saved():
        state = (await session.get_session_state_dict(**CHAT))["agent"]
        return [m["content"][0]["text"] for m in state["state"]["context"]]

    async def codex(reply, thread=None, **turn):
        backend = Backend(reply=says(reply), thread=thread)
        await send(chat, tmp_path, "Q", backend, session=session, **turn)

    await codex("A", context={"delivery_id": "first"})
    again = regeneration(chat, "delivery_id:first", "one")
    if harness == "codex":
        await codex("PARTIAL", "again", context=again, leaves=True)
    else:
        recorder, ctx = await regenerating(chat, session, again)
        new = _request_input_to_msgs([said("Q"), said("PARTIAL", "assistant")])
        proxy = StateProxy()
        proxy.data = ctx.session_state
        proxy.data["state"]["context"] += [
            message.model_dump(mode="json") for message in new
        ]
        await session.save_turn_session_state(
            **CHAT,
            turn_id=recorder.turn_id,
            agent=proxy,
            pending_commit=ctx.request.request_context[TURN_COMMIT_KEY],
        )
        await recorder.finish("cancelled")
    # The turn that stopped replaced nothing: the context and the thread to
    # continue are those of the answer that is still shown.
    assert await saved() == ["Q", "A"]
    assert not chat.turn_context_exists(turn_id="delivery_id:one")
    assert chat.resume().binding["external_session_id"] == "thread-1"
    # Asking again from its card replaces the turn that it left in place.
    retry = regeneration(chat, "delivery_id:one", "two")
    await codex("NEW", "again", context=retry)
    assert await saved() == ["Q", "NEW"]


@pytest.mark.parametrize(
    "ends, estimate",
    [("cancelled", 100), ("failed", 100), ("completed", 6000)],
)
async def test_a_regeneration_that_stops_keeps_the_estimate_of_what_is_saved(
    chat,
    tmp_path,
    ends,
    estimate,
):
    """What the turn used is recorded however it ends."""
    session = DatabaseSession(
        catalog=chat.catalog,
        legacy_save_dir=str(tmp_path / "sessions"),
    )
    first = {"delivery_id": "first"}
    backend = Backend(reply=says("A"))
    await send(chat, tmp_path, "Q", backend, first, session=session)
    stays = {"estimated_tokens": 100}
    await session.set_current_usage(**CHAT, usage=None, context_usage=stays)
    again = regeneration(chat, "delivery_id:first", "one")
    recorder, ctx = await regenerating(chat, session, again)
    staged = ctx.request.request_context[TURN_COMMIT_KEY]
    proxy = StateProxy()
    proxy.data = ctx.session_state
    await session.save_turn_session_state(
        **CHAT,
        turn_id=recorder.turn_id,
        agent=proxy,
        pending_commit=staged,
    )
    # The workspace measures the context that is staged for the replacement.
    used = {"total_tokens": 7, "session_cache_read_tokens": 3}
    staged["usage"] = {
        "usage": used,
        "context_usage": {"estimated_tokens": 6000},
    }
    await recorder.observe(said("NEW", "assistant"))
    await recorder.finish(ends)
    _, current = await session.get_current_usage(**CHAT)
    # Only a replacement that completes changes the size of the context.
    assert current["context_usage"] == {"estimated_tokens": estimate}
    # What the turn used counts for the chat, and is shown on its reply.
    assert current["usage"] == used
    reply = chat.get_page().messages[-1]
    assert reply.metadata["qwenpaw_turn_usage"] == staged["usage"]


@pytest.mark.parametrize("prompt", [None, "PLUGIN-PROMPT"])
@pytest.mark.parametrize(
    "first_try, ends",
    [
        (None, None),
        (HarnessEventKind.ERROR, "failed"),
        (HarnessEventKind.CANCELLED, "cancelled"),
    ],
)
async def test_a_regenerated_turn_is_saved_once_among_the_turns_before_it(
    chat,
    tmp_path,
    first_try,
    ends,
    prompt,
):
    """Whoever answered those turns, and however the first try ended.

    A plugin's prompt for the turn that is regenerated changes nothing.
    """
    session = DatabaseSession(
        catalog=chat.catalog,
        legacy_save_dir=str(tmp_path / "sessions"),
    )

    async def codex(text, reply, retry=None, **turn):
        # A turn is regenerated on a new thread.
        backend = Backend(reply=reply, thread="again" if retry else None)
        turn.update(context=retry, session=session)
        await send(chat, tmp_path, text, backend, **turn)

    await codex("Q1", says("A1"))
    await built_in(chat, session, "t2", said("Q2"), "A2")
    await codex("Q3", says("A3"))
    question = said("Q4")
    question.metadata = {CLIENT_ID: "receipt"}
    await built_in(chat, session, "t4", question, "A4", prompt)
    card = "t4"
    if first_try:
        # A try that went wrong replaces nothing. The next one is started
        # from its card, and still replaces the turn that was answered.
        retry = regeneration(chat, card, "one")
        await codex("Q4", says("partial", first_try), retry, ends=ends)
        card = "delivery_id:one"
    await codex("Q4", says("NEW4"), regeneration(chat, card, "two"))
    handed = chat.public_handoff(budget=4096)
    assert handed.count("Q4") == handed.count("NEW4") == 1
    assert "A4" not in handed and "partial" not in handed
    # Back with the built-in agent, each turn is in its context once: the
    # replaced turn took with it the history it had been handed.
    await built_in(chat, session, "t5", said("Q5"), "A5")
    state = (await session.get_session_state_dict(**CHAT))["agent"]["state"]
    context = "\n".join(m["content"][0]["text"] for m in state["context"])
    for text in ("Q1", "A1", "Q2", "A2", "Q3", "A3", "Q4", "NEW4", "Q5", "A5"):
        assert context.count(text) == 1, text
    assert "A4" not in context and "partial" not in context
    # The prompt is left where it was, as when the built-in agent regenerates.
    assert not prompt or context.count(prompt) == 1


@pytest.mark.parametrize("window", [262144, 32768])
async def test_a_regenerated_built_in_turn_is_handed_its_history_again(
    chat,
    tmp_path,
    window,
):
    """The agent's model may have changed: the history is cut for it anew."""
    session = DatabaseSession(
        catalog=chat.catalog,
        legacy_save_dir=str(tmp_path / "sessions"),
    )
    wide, budget = budget_for_window(262144), budget_for_window(window)
    long = "A3 " + "long " * 8000
    question = said("Q4")
    question.metadata = {CLIENT_ID: "receipt"}
    prompt = "PLUGIN-PROMPT"

    async def saved():
        state = (await session.get_session_state_dict(**CHAT))["agent"]
        return [m["content"][0]["text"] for m in state["state"]["context"]]

    async def codex(text, answer):
        backend = Backend(reply=says(answer))
        await send(chat, tmp_path, text, backend, session=session)

    async def again(card, attempt, ends):
        """Answer turn 4 again, with the window the model has now."""
        retry = regeneration(chat, card, attempt)
        recorder, ctx = await regenerating(chat, session, retry, "Q4")
        state = ctx.session_state["state"]
        agent = await loaded(chat, session, budget=budget, state=state)
        agent._request_context = retry
        new = [question, said("NEW4", "assistant")]
        asked, answer = _request_input_to_msgs(new)
        await agent._handle_incoming_messages([asked])
        agent.state.context.append(answer)
        proxy = StateProxy()
        proxy.data = {"state": agent.state.model_dump(mode="json")}
        await session.save_turn_session_state(
            **CHAT,
            turn_id=recorder.turn_id,
            agent=proxy,
            pending_commit=ctx.request.request_context[TURN_COMMIT_KEY],
        )
        await recorder.finish(ends)

    await codex("Q1", "A1")
    await built_in(chat, session, "t2", said("Q2"), "A2", budget=wide)
    await codex("Q3", long)
    await built_in(chat, session, "t4", question, "A4", prompt, budget=wide)
    before = await saved()
    # A replacement that stops leaves the turn with the history it was handed.
    await again("t4", "one", "cancelled")
    assert await saved() == before
    await again("delivery_id:one", "two", "completed")
    *earlier, asked_with, asked, answer = await saved()
    # The prompt is left where it was: after the history, before the question.
    assert [asked_with, asked, answer] == [prompt, "Q4", "NEW4"]
    # What turn 2 was handed stays. Turn 3 is handed again, once, as far as
    # the window allows now.
    assert earlier[:4] == before[:4] and "A1" in earlier[1]
    handed = "".join(earlier[4:])
    assert handed.count("Q3") == 1 and "A4" not in handed
    assert len(handed.encode()) <= budget
    assert handed.count(long) == (1 if len(long) < budget else 0)


@pytest.mark.parametrize("before", ["qwenpaw", "codex"])
@pytest.mark.parametrize("turn", ["cancelled", "failed", "older", "answered"])
async def test_the_built_in_agent_regenerates_a_harness_turn_that_saved_nothing(
    chat,
    tmp_path,
    before,
    turn,
):
    """Only the record that a Harness was given the turn proves that."""
    session = DatabaseSession(
        catalog=chat.catalog,
        legacy_save_dir=str(tmp_path / "sessions"),
    )

    async def again(card, attempt):
        """Ask the built-in agent again. Nothing saved is taken out."""
        retry = regeneration(chat, card, attempt)
        recorder, ctx = await regenerating(chat, session, retry)
        context = ctx.session_state["state"]["context"]
        assert [m["content"][0]["text"] for m in context] == ["Q1", "A1"]
        return recorder

    # The turn before was saved by the built-in agent, or for it by Codex.
    if before == "qwenpaw":
        await built_in(chat, session, "t1", said("Q1"), "A1")
    else:
        backend = Backend(reply=says("A1"))
        await send(chat, tmp_path, "Q1", backend, session=session)
    card = "lost"
    if turn == "answered":
        # The built-in agent saved the turn under other ids. That Codex then
        # failed to replace it tells nothing about what the turn saved.
        await built_in(chat, session, "lost", said("Q"), "A")
        retry = {"replaces_turn_id": "lost", "claim_delivery": True}
        chat.begin("try", "codex", "Q", **retry)
        chat.end("try", "failed")
        card = "try"
    elif turn == "older":
        # Such a turn does not say that a Harness was given it.
        chat.begin("lost", None, "Q")
        chat.end("lost", "failed")
    else:
        # A turn that was recorded with its question, and stopped there.
        chat.begin("lost", "codex", "Q", claim_delivery=True)
        chat.end("lost", turn)
    if turn in ("older", "answered"):
        refused = "The regeneration target is no longer the last turn"
        with pytest.raises(ValueError, match=refused):
            await again(card, "one")
        return
    recorder = await again(card, "one")
    # The replacement fails as well. Its card asks for the same turn again.
    await recorder.finish("failed")
    await again("delivery_id:one", "two")


async def test_a_copy_keeps_what_was_sent_but_not_the_thread_it_went_to(
    chat,
    tmp_path,
):
    # A command that opened no thread, then a request that failed once sent.
    unbound = {"external_session_id": ""}
    await run_command(
        chat,
        tmp_path,
        "status",
        HarnessEvent(HarnessEventKind.SESSION_BOUND, data=unbound),
    )
    chat.write("own", "qwenpaw", "Q1", "A1")
    lost = Backend(reply=says("partial", HarnessEventKind.ERROR))
    failed = {"ends": "failed", "handoff_transport": "native"}
    await send(chat, tmp_path, "delete the logs", lost, **failed)
    chat.write("next", "qwenpaw", "Q2", "A2")
    copy = fork(chat, "next")
    runtime = execution(chat, tmp_path)

    async def thread(who):
        binding = await runtime.resume_binding("codex", who, cwd=tmp_path)
        return binding and binding.thread_id

    # The copy has yet to open a thread. The request may have had effects, so
    # whoever answers next in the copy is told about it as well.
    assert await thread(CHAT) == "thread-1" and await thread(copy) is None
    for who in (CHAT, copy):
        state = chat.catalog.harness_resume_state(**who, harness="codex")
        assert state.first_visit
        assert state.injection_unconfirmed is (who is CHAT)
        assert chat.catalog.read_provider_state(**who)["has_failed_delivery"]
        handed = chat.catalog.public_handoff(**who, budget=4096)
        assert "Not confirmed finished: turn 3." in handed
        assert handed.count("delete the logs") == 1


@pytest.mark.parametrize("whole", [False, True])
@pytest.mark.parametrize(
    "prepared, dispatch, notice",
    [(True, None, "not_sent"), (True, {}, "unknown"), (False, None, None)],
)
def test_a_copy_keeps_whether_a_stopped_turn_was_sent(
    chat,
    whole,
    prepared,
    dispatch,
    notice,
):
    """An older turn never said that it was prepared, and shows no notice."""
    start = {"dispatch": dispatch, "claim_delivery": prepared}
    chat.begin("stopped", "codex", "Q", **start)
    chat.end("stopped", "cancelled")
    for who in (CHAT, fork(chat, None if whole else "stopped")):
        assert chat.catalog.latest_delivery_notice(**who) == notice
        status = chat.catalog.delivery_status(**who, turn_id="stopped")
        assert status == (notice or "unknown")


@pytest.mark.parametrize(
    "command, reported",
    [
        ("skills", ["session_bound"]),
        ("compact", ["turn_boundary"]),
        ("review", ["session_bound", "turn_boundary"]),
    ],
)
async def test_a_copy_hands_on_a_command_that_reached_a_thread(
    chat,
    tmp_path,
    command,
    reported,
):
    thread = {"external_session_id": "codex-1"}
    facts = {
        "session_bound": thread,
        "turn_boundary": {**thread, "boundary_id": "receipt"},
    }
    events = [
        HarnessEvent(HarnessEventKind(kind), data=facts[kind])
        for kind in reported
    ]
    await run_command(chat, tmp_path, command, *events, delivery_id="asked")
    asked = "delivery_id:asked"
    # Copies that end with the command: up to its turn, of the whole chat, and
    # of that copy. Then one made after the built-in agent has answered.
    whole = fork(chat, name="whole")
    copies = [fork(chat, asked), whole, fork(chat, asked, whole, "again")]
    chat.write("own", "qwenpaw", "Q1", "A1")
    answered = fork(chat, "own", name="answered")
    runtime = execution(chat, tmp_path)
    for copy in (*copies, answered):
        state = partial(chat.catalog.harness_resume_state, **copy)
        # The command is a turn of Codex in the copy as well. Its thread is
        # not the copy's, so Codex continues there only on a new one.
        codex = state(harness="codex")
        assert codex.has_history and not codex.first_visit
        assert codex.binding is None
        with pytest.raises(HarnessResumeError, match="No original thread"):
            await runtime.resume_binding("codex", copy, cwd=tmp_path)
        # The built-in agent is handed the result once, until it has answered.
        own = state(harness="qwenpaw")
        assert own.has_external_history
        assert own.handoff_after == (None if copy is answered else 0)
        handed = build_handoff(
            chat.catalog,
            copy,
            after_turn=own.handoff_after,
            transport="inline",
            foreign_only=True,
        )
        assert handed.prefix.count("done") == (0 if copy is answered else 1)


async def test_a_copy_of_the_whole_chat_keeps_who_answered_an_older_turn(
    chat,
    tmp_path,
):
    """Such a turn names its Harness only in the receipt it ended with."""
    session = DatabaseSession(
        catalog=chat.catalog,
        legacy_save_dir=str(tmp_path / "sessions"),
    )
    chat.write("old", "codex", "Q-old", "A-old", legacy=True)
    # The built-in agent's context had its own copy of the turn back then.
    await HarnessSessionBridge(session).append_turn(
        request=AgentRequest(**CHAT, input=[said("Q-old")]),
        response=AgentResponse(output=[said("A-old", "assistant")]),
        backend="codex",
    )
    receipt = {"external_session_id": "codex-1", "boundary_id": "compacted"}
    compacted = HarnessEvent(HarnessEventKind.TURN_BOUNDARY, data=receipt)
    await run_command(chat, tmp_path, "compact", compacted)
    chat.begin("unknown", None, "Q-unknown", "A-unknown")
    chat.end("unknown", "completed")
    whole = fork(chat, name="whole")
    # Only a copy of the whole chat has to say who answered. One made up to a
    # turn takes the receipt along, as the chat itself has it. A look-up names
    # the same Harness from either.
    for copy in (
        CHAT,
        fork(chat, "unknown"),
        whole,
        fork(chat, source=whole, name="again"),
    ):
        answers = {
            match["excerpt"]: match.get("harness")
            for match in chat.catalog.read_public_history(
                **copy,
                query="A-",
                include_harness=True,
            )["matches"]
        }
        assert answers == {"A-old": "codex", "A-unknown": None}, copy
        # The built-in agent drops its old copy and is handed the turn once.
        agent = await loaded(chat, session, copy)
        agent._write_harness_handoff(agent._harness_handoff)
        context = agent.state.model_dump(mode="json")["context"]
        text = "\n".join(message["content"][0]["text"] for message in context)
        for once in ("Q-old", "A-old", "done"):
            assert text.count(once) == 1, (copy, once)
        assert "A-unknown" not in text, copy


@pytest.mark.parametrize("then", [None, "another Harness", "last receipt"])
async def test_a_chat_saved_as_json_keeps_who_answered_its_turns(
    chat,
    tmp_path,
    then,
):
    """Such a turn names Codex only in the copy the built-in agent was left."""
    saved = str(tmp_path / "sessions")
    old = HarnessSessionBridge(SafeJSONSession(saved))
    for turn in ("1", "2"):
        await old.append_turn(
            request=AgentRequest(**CHAT, input=[said("Q" + turn)]),
            response=AgentResponse(output=[said("A" + turn, "assistant")]),
            backend="codex",
        )
    session = DatabaseSession(catalog=chat.catalog, legacy_save_dir=saved)
    await session.ensure_legacy_migrated(**CHAT)
    if then == "another Harness":
        chat.write("t3", "claude-agent", "Q3", "A3")
    elif then:
        # Codex found only the turn that its thread ends with.
        chat.native("legacy:2", "codex", "turn_boundary", boundary_id="found")
    assert chat.resume("qwenpaw").has_external_history
    # The built-in agent drops its copies and is handed each turn once.
    agent = await loaded(chat, session)
    agent._write_harness_handoff(agent._harness_handoff)
    context = agent.state.model_dump(mode="json")["context"]
    text = "\n".join(message["content"][0]["text"] for message in context)
    for once in ("Q1", "A1", "Q2", "A2"):
        assert text.count(once) == 1, once


def test_an_older_command_is_handed_on_by_the_thread_it_was_bound_to(chat):
    """Such a turn names its Harness only there, and has no receipt."""
    chat.write("before", "codex", "Q1", "A1", legacy=True)
    chat.begin("asked", None, "/skills", "done")
    chat.native("asked", "codex", "session_bound")
    chat.end("asked", "completed")
    chat.write("after", "codex", "Q2", "A2", legacy=True)
    whole = fork(chat, name="whole")
    # A copy of the whole chat leaves the thread behind, so it says who
    # answered. A copy of that copy has only what the first one said.
    for copy in (CHAT, whole, fork(chat, source=whole, name="again")):
        state = partial(chat.catalog.harness_resume_state, **copy)
        assert (state(harness="codex").binding is None) is (copy is not CHAT)
        own = state(harness="qwenpaw")
        assert own.has_external_history and own.handoff_after == 0
        handed = build_handoff(
            chat.catalog,
            copy,
            after_turn=own.handoff_after,
            transport="inline",
            foreign_only=True,
        ).prefix
        assert handed.count("/skills") == handed.count("done") == 1, copy
        found = chat.catalog.read_public_history(
            **copy,
            query="done",
            include_harness=True,
        )["matches"]
        assert [reply.get("harness") for reply in found] == ["codex"], copy
    # A copy up to a turn says no more than the chat did: an older chat is
    # known by its first turn, which names no Harness.
    upto = chat.catalog.read_provider_state(**fork(chat, "after"))
    assert upto["turn_harnesses"] == {}


@pytest.mark.parametrize("whole", [False, True])
async def test_a_copy_that_lost_its_clear_record_still_hides_what_was_cleared(
    chat,
    tmp_path,
    monkeypatch,
    whole,
):
    chat.write("t1", "qwenpaw", "Q1-cleared", "A1-cleared")
    plugin = SimpleNamespace(reset_session=AsyncMock())
    await send(chat, tmp_path, "/clear", plugin, {"delivery_id": "wipe"})
    wipe = "delivery_id:wipe"
    save = TranscriptStore.write_runtime_state

    def old_copy(name, turn):
        """Copy up to a turn, saving what a clear turn saved as any other.

        Copies were made that way before they kept the record of a clear.
        """

        def plain(store, **saved):
            return save(store, **dict(saved, reset_context=False))

        with monkeypatch.context() as earlier:
            earlier.setattr(TranscriptStore, "write_runtime_state", plain)
            copy = fork(chat, None if whole else turn, name=name)
        file = chat.catalog.storage_id_for(**copy) + ".db"
        with sqlite3.connect(tmp_path / "transcripts" / file) as db:
            reasons = db.execute(
                "SELECT json_extract(payload_json,'$.reason') FROM event_log "
                "WHERE event_type='runtime.committed'",
            ).fetchall()
        # Only the command's reply still says that the context was cleared.
        assert reasons and ("clear",) not in reasons
        return copy

    def shown(who, last):
        """What Codex is handed, a search finds and can be asked again."""
        store = chat.catalog
        after = store.harness_resume_state(**who, harness="codex")
        handed = build_handoff(
            store,
            who,
            after_turn=after.handoff_after,
            transport="inline",
            budget=4096,
        )
        found = store.read_public_history(**who, query="cleared")["matches"]
        again = store.regeneration_input(**who, turn_id=last)
        return handed.prefix, found, again

    ended = old_copy("ended", wipe)
    assert shown(ended, wipe) == shown(CHAT, wipe) == ("", [], None)
    chat.write("t3", "qwenpaw", "Q2-kept", "A2-kept")
    handed, found, again = shown(old_copy("later", "t3"), "t3")
    assert (handed, found, again) == shown(CHAT, "t3")
    assert "Q2-kept" in handed and "cleared" not in handed and again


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


@pytest.mark.parametrize("confirmed", [True, False])
def test_a_confirmed_stop_leaves_an_older_thread_trusted(chat, confirmed):
    """The thread then ends with the stopped turn, which has no reply."""
    older(chat, "old", ANSWERED)
    chat.begin("stopped", "codex", "Q2", dispatch=NATIVE)
    chat.native("stopped", "codex", "turn_boundary", boundary_id="stop")
    if confirmed:
        data = {"harness": "codex", "receipt": "stop"}
        chat.record_delivery(turn_id="stopped", phase="interrupted", data=data)
    chat.end("stopped", "cancelled")
    state = chat.resume()
    assert state.legacy_codex is state.interrupted is confirmed
    assert (state.receipt, state.covered) == ("stop", 2 if confirmed else 1)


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
