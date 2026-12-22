# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""History is sent to a Harness only to close a gap in what it has seen."""

import hashlib
import json
import sqlite3
from contextlib import asynccontextmanager
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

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
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.hooks.session.session_hook import SessionLoadHook
from qwenpaw.plugins._harness_http import _console_capabilities
from qwenpaw.plugins.errors import SDKError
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
    HarnessThreadBinding,
)
from qwenpaw.runtime.backends.execution import (
    BackendExecution,
    HarnessResumeError,
)
from qwenpaw.runtime.backends.handoff import build_handoff
from qwenpaw.runtime._state_utils import StateProxy
from qwenpaw.runtime.backends.session import (
    HarnessSessionBridge,
    own_console_chat,
    resolve_chat_harness,
)
from qwenpaw.runtime.console_turn_state import CLIENT_ID, REGENERATE_FROM
from qwenpaw.runtime.hooks import HookContext
from qwenpaw.runtime.message_convert import _request_input_to_msgs
from qwenpaw.runtime.runtime import Runtime
from qwenpaw.schemas import (
    AgentRequest,
    AgentResponse,
    ImageContent,
    Message,
)
from tests.unit.app.harness_chat import (
    CHAT,
    Chats,
    HarnessChat,
    choose_harness,
    fork,
    said,
)


@pytest.fixture(name="chat")
def make_chat(tmp_path):
    chat = HarnessChat(tmp_path)
    yield chat
    chat.catalog.close()


def managed(verified_resume=True, **capabilities):
    return HarnessCapabilities(
        session_handoff=True,
        verified_resume=verified_resume,
        **capabilities,
    )


def execution(chat, cwd, chats=None, **capabilities):
    """The host's runtime. Users opened its chats, unless ``chats`` differ."""
    descriptor = SimpleNamespace(
        status="available",
        capabilities=managed(**capabilities),
    )
    workspace = SimpleNamespace(
        transcript_store=chat.catalog,
        chat_manager=chats or Chats(),
    )
    return BackendExecution(
        cwd,
        workspace=workspace,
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

    def __init__(
        self,
        accepts=True,
        budget=None,
        reply=None,
        thread=None,
        account="account",
    ):
        self.accepts, self.budget, self.account = accepts, budget, account
        self.reply = reply or [HarnessEvent(HarnessEventKind.COMPLETED)]
        self.thread = thread or "thread-1"
        self.prompts, self.injected = [], []

    @asynccontextmanager
    async def prepare_turn(self, context, binding):
        # A thread from before accounts were recorded is not attested.
        self.open_turn = HarnessPreparedTurn(
            None if binding and binding.legacy else self.account,
            self.thread,
            handle=object(),
            handoff_budget=self.budget,
            account=self.account,
        )
        yield self.open_turn
        self.open_turn = None

    async def inject_history(self, context, prepared, messages):
        assert prepared is self.open_turn and not self.prompts
        self.injected.append(messages)
        return self.accepts

    async def run_turn(self, context, request):
        assert request.prepared is self.open_turn is not None
        self.request = request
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
    verified_resume=True,
    **arguments,
):
    """Run the host's prepared-turn path and return what the plugin received."""
    runtime = object.__new__(BackendExecution)
    runtime._store, runtime._recall_mcp = chat.catalog, None
    transport = transport or ("native" if backend else "inline")
    spec = SimpleNamespace(
        capabilities=managed(verified_resume, handoff_transport=transport),
    )
    runtime._entry = lambda _: SimpleNamespace(spec=spec)
    backend = backend or Backend()
    events = [
        event
        async for event in runtime._run_prepared(
            harness,
            backend,
            HarnessCallContext(
                "one",
                **CHAT,
                cwd="/project",
                settings={},
                runtime_capabilities=None,
                resources=None,
            ),
            HarnessRunRequest(prompt),
            state=chat.resume(harness),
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
    await choose_harness(manager, chat_id, "codex", **preference)
    saved = await manager.get_chat(chat_id)
    settings = saved.meta["runtime_context"]["harness_settings"]
    assert settings["codex"]["model"] == "small"
    routed = await resolve_chat_harness("qwenpaw", saved, chat.catalog)
    assert routed == "codex"

    await choose_harness(manager, chat_id, None)
    saved = await choose_harness(manager, chat_id, "qwenpaw", **preference)
    routed = await resolve_chat_harness("qwenpaw", saved, chat.catalog)
    assert routed == "qwenpaw"


async def test_an_older_chat_runs_on_what_answered_it_last(chat):
    """The Agent went back to the built-in agent, and the chat with it."""
    routed = partial(resolve_chat_harness, "qwenpaw", ChatSpec(**CHAT))
    for turn, harness in (("1", "codex"), ("2", "qwenpaw"), ("3", "codex")):
        chat.write(turn, harness, "Q", "A", legacy=True)
        assert await routed(chat.catalog) == harness


async def test_the_first_visit_to_a_harness_asks_nothing(chat, resume):
    """No thread was ever opened there, whoever answered the older turns."""
    chat.write("old", "qwenpaw", "Q1", "A1", legacy=True)
    for turn in ("legacy:1", "new"):
        assert await resume() is None and gap(chat) == 0
        chat.write(turn, "qwenpaw", "Q2", "A2", legacy=turn != "new")
    assert await resume() is None


async def test_a_chat_imports_its_history_before_its_harness_is_resolved(chat):
    """The legacy binding is read from the imported history. A chat that
    chose a Harness waits for no import."""
    own, unused = ChatSpec(**CHAT), AsyncMock()

    async def migrated(**identity):
        assert identity == CHAT
        chat.write("old", "codex", "Q", "A", legacy=True)

    routed = partial(resolve_chat_harness, "qwenpaw")
    assert await routed(own, chat.catalog, migrated) == "codex"
    own.meta = {"runtime_context": {"backend": "qwenpaw"}}
    assert await routed(own, chat.catalog, unused) == "qwenpaw"
    unused.assert_not_awaited()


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
    chats=None,
    **capabilities,
):
    """Send one Console message through the host. Only the plugin is a stub.

    The agent's ``workspace`` is the chat's project unless another is given.
    With a ``session``, the turn is also saved for the built-in agent.
    A browser that ``leaves`` has the whole answer, and closes the stream
    before the response that ends the turn. ``who`` sends it in another chat,
    which a user opened unless the host's ``chats`` differ.
    """
    runtime = execution(chat, workspace or cwd, chats, **capabilities)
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
        harness="codex" if await runtime.own_chat(**who) else None,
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
        form="built_in",
        after_turn=resume.handoff_after,
        budget=budget,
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
        # The runtime names a handoff for a chat that a user opened.
        extras={"harness_handoff": SimpleNamespace()},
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


@pytest.mark.parametrize(
    "text, refused",
    [("continue", True), ("/new", False), ("/clear now", False)],
)
async def test_new_and_clear_leave_a_thread_that_cannot_continue(
    chat,
    tmp_path,
    monkeypatch,
    text,
    refused,
):
    """A failed turn ends its thread. Only a request that leaves the thread
    is let through to be recorded."""
    from qwenpaw.app.workspace import workspace as module

    chat.write("t1", "codex", "Q", "A", cwd=tmp_path)
    chat.begin("t2", "codex", "Q", dispatch={})
    chat.bind("t2", "codex", "t2-done", namespace="account", cwd=str(tmp_path))
    chat.end("t2", "failed")
    profile = SimpleNamespace(backend="codex", backend_settings={})
    monkeypatch.setattr(
        module,
        "load_agent_config_async",
        AsyncMock(return_value=profile),
    )

    class Recorded(Exception):
        pass

    monkeypatch.setattr(
        module,
        "TranscriptRecorder",
        Mock(side_effect=Recorded),
    )
    runtime = execution(chat, tmp_path)
    runtime.stream = Mock()
    workspace = SimpleNamespace(
        agent_id="agent",
        workspace_dir=tmp_path,
        chat_manager=Chats(),
        chat_harness=AsyncMock(return_value="codex"),
        # The project it ran in is gone. That stops only what continues it.
        harness_project=AsyncMock(
            side_effect=None if refused else ValueError,
            return_value=tmp_path,
        ),
        backend_runtime=runtime,
        transcript_store=chat.catalog,
        session=SimpleNamespace(),
    )
    request = AgentRequest(**CHAT, input=[said(text)])
    with pytest.raises(HarnessResumeError if refused else Recorded):
        await anext(module.Workspace._stream_query(workspace, request))
    attached = said("/new", "user", ImageContent(image_url="/tmp/a.png"))
    assert not runtime.leaves_thread(attached.content)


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


@pytest.mark.parametrize(
    "failure, stored, handed_over",
    [
        ("provider_refusal", "harness_provider_refusal", False),
        ("provider_quota", "harness_provider_quota", False),
        # Any other failure says nothing against the request.
        ("provider_timeout", "harness_error", True),
        (None, "harness_error", True),
    ],
)
async def test_what_a_provider_declined_is_not_handed_to_another_harness(
    chat,
    tmp_path,
    failure,
    stored,
    handed_over,
):
    """From what the plugin reports, through the saved chat, to the next one."""
    await send(chat, tmp_path, "Q1", Backend(reply=says("A1")))
    data = {"failure": failure} if failure else {}
    error = HarnessEvent(HarnessEventKind.ERROR, text="No.", data=data)
    await send(chat, tmp_path, "Q2", Backend(reply=[error]), ends="failed")
    with sqlite3.connect(next((tmp_path / "transcripts").glob("*.db"))) as db:
        [[saved]] = db.execute(
            "SELECT error_json FROM transcript_turns WHERE status='failed'",
        )
    assert json.loads(saved)["code"] == stored
    prompt = await deliver(chat, "Q3", harness="claude-agent")
    assert "A1" in prompt
    assert ("Not confirmed finished: turn 2." in prompt) is (
        failure != "provider_quota"
    )
    assert ("Q2" in prompt) is handed_over


@pytest.mark.parametrize("ends", ["completed", "failed", "unread"])
def test_a_turn_that_names_another_harness_leaves_an_older_thread_trusted(
    chat,
    ends,
):
    """Such a turn was never the thread's, also when it failed or reached no
    model. The thread is handed it, and continues as it did before."""
    older(chat, "old", ANSWERED)
    chat.begin("away", "qwenpaw", "Q2", "A2", dispatch={})
    assert chat.resume().legacy_codex and gap(chat) is None
    if ends == "unread":
        unread = {"harness": "qwenpaw"}
        chat.record_delivery(turn_id="away", phase="unread", data=unread)
    chat.end("away", "failed" if ends == "failed" else "completed")
    state = chat.resume()
    assert state.legacy_codex and state.handoff_after == 1
    chat.write("back", "codex", "Q3", "A3")
    state = chat.resume()
    assert state.legacy_codex and state.covered == 3
    assert state.handoff_after is None


def test_a_boundary_found_later_for_an_older_turn_is_not_the_tip(chat):
    chat.begin("t1", "codex", "Q1", "A1")
    chat.native("t1", "codex", "session_bound")
    chat.end("t1", "completed")
    chat.write("t2", "codex", "Q2", "A2")
    # The first turn is matched to the thread only now.
    chat.native("t1", "codex", "turn_boundary", boundary_id="t1-found")
    assert chat.resume().receipt == "t2-done"


async def test_a_command_leaves_a_legacy_thread_trusted(chat, tmp_path):
    """A thread bound before accounts were recorded has only its receipt."""
    older(chat, "old", ANSWERED)
    thread = {"external_session_id": "codex-1", "namespace": None}
    bound = HarnessEvent(HarnessEventKind.SESSION_BOUND, data=thread)
    await run_command(chat, tmp_path, "skills", bound)
    # The command tells nothing new about the thread.
    state = chat.resume()
    assert state.legacy_codex and "cwd" not in state.binding
    # Only its mark says that the turn was a command.
    with sqlite3.connect(next((tmp_path / "transcripts").glob("*.db"))) as db:
        marks = db.execute(
            "SELECT json_extract(payload_json,'$.managed_command') "
            "FROM event_log WHERE event_type='harness.dispatch'",
        ).fetchall()
    assert marks == [(1,)]


class Plain:
    """A plugin as another channel runs it: it keeps the thread itself."""

    def __init__(self, reply="A", ending=HarnessEventKind.COMPLETED):
        self.reply, self.bound, self.prompts = says(reply, ending), [], []

    async def bind_session(self, context, thread):
        self.bound.append(thread)

    async def run_turn(self, context, request):
        assert request.prepared is None and not context.managed_session
        self.prompts.append(request.prompt)
        thread = {"external_session_id": "codex-1"}
        yield HarnessEvent(HarnessEventKind.SESSION_BOUND, data=thread)
        for event in self.reply:
            yield event


@pytest.mark.parametrize(
    "channel, source",
    [
        ("telegram", "chat"),
        # A scheduled job's chat in the Console, and a session without one.
        ("console", "cron"),
        ("console", None),
    ],
)
async def test_a_chat_no_user_opened_continues_its_thread_unchecked(
    chat,
    tmp_path,
    channel,
    source,
):
    """Nobody can be asked there: its thread is resumed as it always was."""
    other, chats = dict(CHAT, channel=channel), Chats(source)
    turn = dict(who=other, chats=chats, fork_mode="turn")
    await send(chat, tmp_path, "Q1", Plain(), **turn)
    failed = Plain(ending=HarnessEventKind.ERROR)
    await send(chat, tmp_path, "Q2", failed, ends="failed", **turn)
    # No delivery was claimed for it, so nothing is asked about that turn.
    assert chat.catalog.latest_delivery_notice(**other) is None
    # In a chat a user opened in the Console, the thread of a turn that
    # failed is not continued.
    runtime = execution(chat, tmp_path, chats)
    assert await runtime.resume_binding("codex", other, cwd="/moved") is None
    backend = Plain()
    await send(chat, tmp_path, "Q3", backend, **turn)
    assert backend.bound == ["codex-1"] and backend.prompts == ["Q3"]


async def test_an_older_thread_leaves_the_workspace_only_when_asked(
    chat,
    tmp_path,
):
    """It lives in the workspace. A project elsewhere, be it the Agent's or
    one chosen for the chat, needs the user to agree to a new thread there."""
    older(chat, "old", ANSWERED)
    # The agent's own path leads there through a link. A project's path is
    # resolved, and so is the workspace where it is offered as one.
    link = tmp_path.with_name(tmp_path.name + "-link")
    link.symlink_to(tmp_path, target_is_directory=True)
    runtime = execution(chat, link)
    find = partial(runtime.resume_binding, "codex", CHAT, allow_legacy=True)
    with pytest.raises(HarnessResumeError) as moved:
        await find(cwd="/project")
    asked = moved.value.detail()
    assert asked["previous_project"] == str(tmp_path.resolve())
    assert asked["replacement"]["project"] == "/project"
    # Choosing the workspace again continues the thread, however it is
    # spelled.
    for workspace in (tmp_path, link):
        assert (await find(cwd=workspace)).legacy


@pytest.mark.parametrize("old", [False, True])
async def test_a_project_is_the_same_only_where_the_filesystem_says_so(
    chat,
    tmp_path,
    monkeypatch,
    old,
):
    """A thread's project is found again by another path that leads there."""
    project, other = tmp_path / "project", tmp_path / "other"
    project.mkdir()
    other.mkdir()
    link = tmp_path / "link"
    link.symlink_to(project, target_is_directory=True)
    if old:
        older(chat, "t1", ANSWERED)
    else:
        chat.write("t1", "codex", "Q", "A", cwd=project)
    runtime = execution(chat, project)
    find = partial(runtime.resume_binding, "codex", CHAT, allow_legacy=True)
    for spelling in (project, link):
        assert (await find(cwd=spelling)).thread_id == "codex-1"
    for elsewhere in (other, tmp_path, tmp_path / "gone"):
        with pytest.raises(HarnessResumeError, match="project differs"):
            await find(cwd=elsewhere)
    # A mount that numbers nothing tells no two directories apart.
    monkeypatch.setattr(
        "qwenpaw.runtime.backends.execution.dir_stat",
        lambda _: (True, None),
    )
    assert await find(cwd=project)
    for unproven in (link, other, project.with_name("Project")):
        with pytest.raises(HarnessResumeError, match="project differs"):
            await find(cwd=unproven)
    # Consent names the project as the user saw it. Another path to the same
    # directory is not what was agreed to.
    chat.authorize_harness_replacement(
        harness="codex",
        revision=chat.resume().revision,
        cwd=str(link),
    )
    assert await find(cwd=link) is None
    with pytest.raises(HarnessResumeError, match="project changed"):
        await find(cwd=project)


async def fork_at(chat, cwd, turn, made):
    """Fork a chat at one of its turns through the host. Only the plugin is
    a stub, which reports the thread it ``made``. Returns the copy's binding
    and what the plugin was asked."""
    runtime = execution(chat, cwd, fork_mode="turn")
    runtime._workspace.config = None
    runtime._workspace.harness_project = AsyncMock(return_value=cwd)
    capabilities = runtime._registry.describe("codex").capabilities
    spec = SimpleNamespace(id="codex", capabilities=capabilities)
    runtime._entry = lambda _: SimpleNamespace(spec=spec)
    backend = SimpleNamespace(fork_session=AsyncMock(return_value=made))

    @asynccontextmanager
    async def invocation(entry, settings, **call):
        yield backend, HarnessCallContext(
            "fork",
            **CHAT,
            cwd=call["cwd"],
            settings=settings,
            runtime_capabilities=None,
            resources=None,
        )

    runtime._invocation = invocation
    at = {"boundary": chat.read_provider_state()["boundaries"][turn]}
    bound = await runtime.call("codex", "fork_session", {}, **CHAT, **at)
    return bound.data, backend.fork_session.await_args


@pytest.mark.parametrize("since", [None, "failed", "replaced"])
async def test_a_fork_is_attested_by_the_account_that_made_it(
    chat,
    tmp_path,
    since,
):
    """Only the copy is confirmed. The turn is forked from the thread that
    was recorded for it, whatever became of the chat's thread since: a later
    turn failed there, or another thread took its place."""
    chat.write("old", "codex", "Q", "A", cwd=tmp_path)
    if since == "failed":
        chat.begin("new", "codex")
        chat.native("new", "codex", "turn_boundary", boundary_id="partial")
        chat.end("new", "failed")
    elif since == "replaced":
        chat.begin("new", "codex", "Q2", "A2")
        chat.bind("new", "codex", "new-done", thread="codex-2")
        chat.end("new", "completed")
    made = HarnessThreadBinding("account", "child", "old-done")
    bound, asked = await fork_at(chat, tmp_path, "old", made)
    assert bound == {
        "external_session_id": "child",
        "namespace": "account",
        "cwd": str(tmp_path),
        "fork_receipt": "old-done",
    }
    source = asked.args[0]
    assert source.managed_session and source.thread_binding is None
    assert asked.kwargs["boundary"]["external_session_id"] == "codex-1"


@pytest.mark.parametrize(
    "made",
    [
        # No account, the thread it was forked from, or another turn.
        HarnessThreadBinding("", "child", "old-done"),
        HarnessThreadBinding("account", "codex-1", "old-done"),
        HarnessThreadBinding("account", "child", "later"),
        # A plugin that confirms nothing names only a thread.
        "child",
    ],
)
async def test_a_fork_that_does_not_confirm_its_thread_is_refused(
    chat,
    tmp_path,
    made,
):
    chat.write("old", "codex", "Q", "A", cwd=tmp_path)
    with pytest.raises(HarnessResumeError, match="independent thread"):
        await fork_at(chat, tmp_path, "old", made)


async def test_a_turn_records_the_account_that_answered_it(chat, tmp_path):
    """Only that account forks the turn. A command that names none is
    recorded with its thread's. A thread from before accounts were recorded
    has none, but a command or a turn that runs on it now names the account
    that ran it."""

    def accounts(who=CHAT):
        boundaries = chat.catalog.read_provider_state(**who)["boundaries"]
        return [made.get("namespace") for made in boundaries.values()]

    def receipt(turn, thread="thread-1", **stamp):
        data = {"external_session_id": thread, "boundary_id": turn, **stamp}
        return HarnessEvent(HarnessEventKind.TURN_BOUNDARY, data=data)

    answered = Backend(reply=[receipt("own"), *says("A")])
    await send(chat, tmp_path, "Q", answered)
    await run_command(chat, tmp_path, "compact", receipt("compacted"))
    assert accounts() == ["account", "account"]
    other = dict(CHAT, session_id="older")
    older(chat, "old", ANSWERED, who=other)
    # Codex names the account on the turn that its command adds.
    compacted = receipt("compacted", "codex-1", namespace="account")
    await run_command(chat, tmp_path, "compact", compacted, who=other)
    assert accounts(other) == [None, "account"]
    reply = [receipt("now", "codex-1"), *says("A")]
    now = Backend(reply=reply, thread="codex-1")
    await send(chat, tmp_path, "Q", now, who=other)
    assert accounts(other) == [None, "account", "account"]
    # The thread itself stays as it was recorded.
    bound = chat.catalog.read_provider_state(**other)["binding"]
    assert not bound.get("namespace")


@pytest.mark.parametrize("told", [None, "accepted", "failed", "boundary"])
async def test_an_older_thread_stays_with_the_account_it_is_known_by(
    chat,
    tmp_path,
    told,
):
    """The thread itself names none. A turn that ran on it since does, also
    one that ended before its boundary was saved. A dispatch does not: that
    turn may have reached nobody."""
    older(chat, "old", ANSWERED)
    on = {"external_session_id": "codex-1", "boundary_id": "now"}
    kind, ends = HarnessEventKind, "failed"
    reply = [HarnessEvent(kind.ERROR, text="lost")]
    if told == "accepted":
        reply = [HarnessEvent(kind.INPUT_ACCEPTED, item_id="now")]
        reply += [HarnessEvent(kind.CANCELLED)]
        ends = "cancelled"
    elif told == "failed":
        reply = [HarnessEvent(kind.ERROR, text="l", data={"receipt": "now"})]
    elif told == "boundary":
        reply = [HarnessEvent(kind.TURN_BOUNDARY, data=on), *says("A2")]
        ends = "completed"
    first = Backend(reply=reply, thread="codex-1")
    await send(chat, tmp_path, "Q2", first, ends=ends)
    state = chat.resume()
    assert state.legacy_codex and not state.binding.get("namespace")
    assert state.account == ("account" if told else None)
    find = partial(execution(chat, tmp_path).resume_binding, "codex", CHAT)
    binding = await find(cwd=tmp_path, allow_legacy=True)
    assert binding.legacy and binding.account == state.account
    # Another account is told nothing, unless nothing is known.
    other = Backend(reply=says("A3"), thread="codex-1", account="other")
    ended = await send(
        chat,
        tmp_path,
        "Q3",
        other,
        ends="failed" if told else "completed",
    )
    assert bool(other.prompts) is not bool(told)
    if told:
        assert "Switch back to the account" in ended.error["message"]
        back = Backend(reply=says("A4"), thread="codex-1")
        await send(chat, tmp_path, "Q4", back)
        assert back.prompts


async def test_another_account_cannot_regenerate_a_known_thread(
    chat,
    tmp_path,
):
    """It opens a new thread, and would be handed what the old one holds."""
    older(chat, "old", ANSWERED)
    known = {"namespace": "account", "boundary_id": "t2-done"}
    chat.begin("t2", "codex", "Q", "A2")
    chat.native("t2", "codex", "turn_boundary", **known)
    chat.end("t2", "completed")
    for account, ends in (("other", "failed"), ("account", "completed")):
        backend = Backend(reply=says("NEW"), account=account)
        again = regeneration(chat, "t2", account)
        await send(chat, tmp_path, "Q", backend, again, ends=ends)
        assert len(backend.prompts) == (ends == "completed")


async def test_a_fork_is_limited_to_the_account_its_thread_is_known_by(
    chat,
    tmp_path,
):
    """A turn that names its account is forked by that one. Another is by
    the last one known for its thread, whatever happened to the chat since."""

    async def asked(turn, made="account"):
        made = HarnessThreadBinding(made, "child", turn + "-done")
        _, call = await fork_at(chat, tmp_path, turn, made)
        return call.kwargs["boundary"].get("namespace")

    for turn in ("t1", "t2"):
        older(chat, turn, ANSWERED)
    assert await asked("t1") is None
    known = {"namespace": "account", "boundary_id": "t3-done"}
    chat.begin("t3", "codex", "Q3", "A3")
    chat.native("t3", "codex", "turn_boundary", **known)
    chat.end("t3", "completed")
    assert await asked("t1") == "account"
    # A later receipt without an account cannot erase the last known one.
    chat.begin("unnamed", "codex", "Q", "A")
    chat.native(
        "unnamed",
        "codex",
        "turn_boundary",
        boundary_id="unnamed-done",
        namespace="",
    )
    chat.end("unnamed", "completed")
    assert chat.resume().account == "account"
    # The chat then lost its context, and went on in a thread of another
    # account. Neither says anything about the older thread.
    chat.write_runtime_state(state={}, reset_context=True)
    moved = {"namespace": "other"}
    chat.begin("t4", "codex", "Q4", "A4")
    chat.bind("t4", "codex", "t4-done", thread="codex-2", **moved)
    chat.end("t4", "completed")
    assert await asked("t2") == "account"
    assert await asked("t4", made="other") == "other"
    with pytest.raises(HarnessResumeError, match="independent thread"):
        await asked("t2", made="other")
    # Nothing was written about who made the older turns.
    boundaries = chat.read_provider_state()["boundaries"]
    assert "namespace" not in boundaries["t1"]


def test_a_copy_knows_the_account_of_the_thread_it_was_forked_from(chat):
    """Its own binding tells, by the receipt of the turn it took over."""
    for turn in ("t1", "t2"):
        older(chat, turn, ANSWERED)
    copy = fork(chat, "t2")
    find = partial(
        chat.catalog.harness_thread_account,
        **copy,
        harness="codex",
    )
    made = {"provider": "codex", "external_session_id": "child"}
    made |= {"namespace": "account", "fork_receipt": "t2-done"}
    assert find(thread_id="codex-1") is None
    chat.catalog.record_provider_fact(**copy, kind="session_bound", data=made)
    assert find(thread_id="codex-1") == "account"
    # The receipt names no other thread, and no turn of the copy's own yet.
    assert find(thread_id="codex-2") is find(thread_id="child") is None


def test_a_copy_keeps_the_account_known_for_each_thread(chat):
    """Here only turns after the one it was forked at told it."""

    def told(turn, thread, account, who=CHAT):
        ran = dict(who, turn_id=turn)
        chat.catalog.start_turn(**ran, harness="codex")
        fact = {"provider": "codex", "external_session_id": thread}
        fact |= {"boundary_id": turn, "namespace": account}
        chat.catalog.record_provider_fact(
            **ran,
            kind="turn_boundary",
            data=fact,
        )
        chat.catalog.finish_turn(**ran, status="completed")

    def known(who, harness="codex"):
        find = chat.catalog.harness_thread_account
        threads = ("codex-1", "codex-2", "codex-3")
        return [find(**who, harness=harness, thread_id=t) for t in threads]

    for number in "123":
        older(chat, "t" + number, ANSWERED, thread="codex-" + number)
    told("later-1", "codex-1", "account")
    told("later-2", "codex-2", "other")
    copy = fork(chat, "t3")
    again = fork(chat, "t3", copy, "again")
    for who in (copy, again):
        assert known(who) == ["account", "other", None]
        assert known(who, "qoder") == [None] * 3
        # That is not who made the turns, which nobody knows.
        made = chat.catalog.read_provider_state(**who)["boundaries"]
        assert list(made) == ["t1", "t2", "t3"]
        assert not any("namespace" in receipt for receipt in made.values())
    told("own", "codex-1", "newest", again)
    assert known(again) == ["newest", "other", None]


def test_a_turn_that_names_nobody_forks_as_the_agent_answered_it(chat):
    """Codex was bound to the chat only later."""
    from qwenpaw.app.chats.api import _turn_harness

    chat.write("old", "qwenpaw", "Q1", "A1", legacy=True)
    chat.write("new", "codex", "Q2", "A2")
    state = chat.read_provider_state()
    agent = SimpleNamespace(config=SimpleNamespace(backend="qwenpaw"))
    own, job = ChatSpec(**CHAT), ChatSpec(**CHAT, source="cron")
    answered = [_turn_harness(agent, own, state, t) for t in ("old", "new")]
    assert answered == ["qwenpaw", "codex"]
    # A scheduled job's chat chooses no Harness: the Agent's answers there.
    assert _turn_harness(agent, job, state, "new") == "qwenpaw"


@pytest.mark.parametrize(
    "other",
    [
        dict(source="cron"),
        dict(source="subagent"),
        dict(meta={"pawapp": {"app_id": "app"}}),
        dict(meta={"started_by_agent": True}),
        # Another agent's chat from before chats were marked.
        dict(session_id="owner:to:writer:1773998835000:abc12345"),
        dict(channel="telegram"),
    ],
)
def test_only_a_chat_a_user_opened_in_the_console_chooses_how_it_runs(other):
    assert own_console_chat(ChatSpec(**CHAT))
    assert not own_console_chat(ChatSpec(**{**CHAT, **other}))
    assert not own_console_chat(None)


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


@pytest.mark.parametrize(
    "answered, trusted",
    [("claude-agent", False), ("qwenpaw", True)],
)
def test_an_older_thread_outlives_turns_of_the_built_in_agent(
    chat,
    answered,
    trusted,
):
    """They have no thread. One of another Harness ends the trust, and a
    later receipt of the Codex thread does not answer for it."""
    chat.write("before", answered, "Q0", "A0", legacy=True)
    older(chat, "old", ANSWERED)
    chat.write("away", answered, "Q2", "A2", legacy=True)
    state = chat.resume()
    assert state.legacy_codex is trusted and state.handoff_after == 2
    older(chat, "back", ANSWERED)
    state = chat.resume()
    assert state.legacy_codex is trusted and state.covered == 4


async def test_an_older_thread_continues_after_turns_on_another_harness(
    chat,
    tmp_path,
):
    """It is handed what it missed, once, and stays as it was recorded."""

    def receipt(turn, **stamp):
        data = {"external_session_id": "codex-1", "boundary_id": turn, **stamp}
        return HarnessEvent(HarnessEventKind.TURN_BOUNDARY, data=data)

    older(chat, "old", ANSWERED)
    chat.write("away", "qwenpaw", "Q-missed", "A-missed", dispatch={})
    # Codex names the account on the turn that its command adds.
    compacted = receipt("compacted", namespace="account")
    await run_command(chat, tmp_path, "compact", compacted)
    # The thread ends with the command now. What it missed still waits.
    state = chat.resume()
    assert (state.receipt, state.handoff_after) == ("compacted", 1)
    assert state.legacy_codex and state.replacement is None
    runtime = execution(chat, tmp_path)
    binding = await runtime.resume_binding("codex", CHAT, allow_legacy=True)
    assert binding.legacy and binding.thread_id == "codex-1"
    reply = [receipt("now"), *says("A-now")]
    backend = Backend(reply=reply, thread="codex-1")
    await send(chat, tmp_path, "Q-now", backend, handoff_transport="native")
    # Nothing that the thread already holds is written to it again.
    [(_, *handed)] = backend.injected
    assert handed == [
        ("user", "— seq=#2.0.0 role=user\nQ-missed"),
        ("assistant", "— seq=#2.1.0 role=assistant\nA-missed"),
        ("user", "— seq=#3.0.0 role=user\n/compact"),
        ("assistant", "— seq=#3.1.0 role=assistant\ndone"),
    ]
    assert backend.prompts == ["Q-now"] and gap(chat) is None
    state = chat.resume()
    assert state.legacy_codex and state.receipt == "now"
    # The turn names the account that ran it. The thread itself does not.
    assert state.binding["external_session_id"] == "codex-1"
    assert not state.binding.get("namespace")
    boundaries = chat.read_provider_state()["boundaries"]
    accounts = [made.get("namespace") for made in boundaries.values()]
    assert accounts == [None, "account", "account"]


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
    consent = changed.value.detail()["replacement"]
    chat.authorize_harness_replacement(
        harness="codex",
        revision=consent["revision"],
        cwd=consent["project"],
    )
    assert chat.resume().thread_origin["previous_thread_id"] == "child"
    handed = await deliver(chat, "continue")
    assert handed.count("NEW") == 1 and "OLD" not in handed


async def test_a_new_thread_that_failed_at_once_is_kept_and_told_everything(
    chat,
    tmp_path,
):
    """The user agreed to leave the old thread once, and is not moved again."""
    chat.write("t1", "codex", "Q1", "A1", cwd=tmp_path)
    chat.authorize_harness_replacement(
        harness="codex",
        revision=chat.resume().revision,
        cwd=str(tmp_path),
    )
    lost = Backend(reply=says("partial", HarnessEventKind.ERROR))
    failed = {"ends": "failed", "commands": (HarnessCommand("status"),)}
    # A command could not tell the new thread what the chat holds.
    refused = await send(chat, tmp_path, "/status", lost, **failed)
    assert "Send a message before" in refused.error["message"]
    # That attempt changed the history that was reviewed.
    chat.authorize_harness_replacement(
        harness="codex",
        revision=chat.resume().revision,
        cwd=str(tmp_path),
    )
    await send(chat, tmp_path, "Q2", lost, **failed)
    assert len(lost.prompts) == 1 and "A1" in lost.prompts[0]
    state = chat.resume()
    assert state.binding["external_session_id"] == "thread-1"
    # It is the same thread, and no other is asked for.
    assert state.replacement is None and state.receipt is None
    assert state.thread_origin["previous_thread_id"] == "codex-1"
    refused = await send(chat, tmp_path, "/status", lost, **failed)
    assert "Send a message before" in refused.error["message"]
    boundary = {"external_session_id": "thread-1", "boundary_id": "done"}
    answered = Backend(
        reply=[
            HarnessEvent(HarnessEventKind.TURN_BOUNDARY, data=boundary),
            *says("A3"),
        ],
    )
    await send(chat, tmp_path, "Q3", answered)
    assert "A1" in answered.prompts[0]
    assert chat.resume().thread_origin is None
    await send(chat, tmp_path, "Q4", again := Backend(reply=says("A4")))
    assert again.prompts == ["Q4"]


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
    # The old thread was started in the agent's own directory. The new one
    # opens in the chat's project, under a known account, once the user
    # agrees to leave the old one.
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
    runtime = execution(chat, workspace)
    find = partial(runtime.resume_binding, "codex", CHAT, cwd=project)
    with pytest.raises(HarnessResumeError) as moved:
        await find(allow_legacy=True)
    asked = moved.value.detail()["replacement"]
    chat.authorize_harness_replacement(
        harness="codex",
        revision=asked["revision"],
        cwd=asked["project"],
    )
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
    binding = await find()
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


async def test_another_channel_sends_what_the_console_regenerates_with(
    chat,
    tmp_path,
):
    """A request from another channel can carry what the Console asks with.
    It is sent to the Harness and saved after the turn that was answered, as
    it always was."""
    session = DatabaseSession(
        catalog=chat.catalog,
        legacy_save_dir=str(tmp_path / "sessions"),
    )
    other = dict(CHAT, channel="dingtalk")
    turn = dict(session=session, who=other, fork_mode="turn")
    await send(chat, tmp_path, "Q", Plain(), **turn)
    asked = chat.catalog.get_page(**other).messages[0]
    again = {REGENERATE_FROM: {"message_id": asked.id}}
    backend = Plain("NEW")
    await send(chat, tmp_path, "Q", backend, again, **turn)
    assert backend.prompts == ["Q"]
    saved = (await session.get_session_state_dict(**other))["agent"]
    assert [m["content"][0]["text"] for m in saved["state"]["context"]] == [
        *("Q", "A"),
        *("Q", "NEW"),
    ]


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


@pytest.mark.parametrize("ends", ["cancelled", "failed", "completed"])
async def test_a_built_in_turn_keeps_what_it_was_handed_only_if_it_completes(
    chat,
    tmp_path,
    ends,
):
    """Its context was ready to save when it ended, with what it was handed."""
    session = DatabaseSession(
        catalog=chat.catalog,
        legacy_save_dir=str(tmp_path / "sessions"),
    )
    texts = ("Q1", "A1", "Q2", "A2", "Q3", "A3", "Q4", "A4")

    async def saved():
        """The texts in the order of the saved context, and its scroll."""
        state = (await session.get_session_state_dict(**CHAT))["agent"]
        context = state["state"]["context"]
        whole = "\n".join(message["content"][0]["text"] for message in context)
        held = [text for text in texts if text in whole]
        assert all(whole.count(text) == 1 for text in held)
        return sorted(held, key=whole.index), state.get("scroll")

    async def codex(text, answer):
        backend = Backend(reply=says(answer))
        await send(chat, tmp_path, text, backend, session=session)

    async def own(question, answer, ends):
        """Answer as the built-in agent does, and end the turn."""
        request = AgentRequest(**CHAT, input=[said(question)])
        recorder = TranscriptRecorder(
            store=chat.catalog,
            request=request,
            harness="qwenpaw",
        )
        await recorder.start()
        agent = await loaded(chat, session)
        # The agent is built with a copy of what the request carries.
        agent._request_context = dict(request.request_context)
        new = [said(question), said(answer, "assistant")]
        asked, reply = _request_input_to_msgs(new)
        await agent._handle_incoming_messages([asked])
        agent.state.context.append(reply)
        proxy = StateProxy()
        # The scroll is built over the context that the turn ends with.
        proxy.data = {
            "state": agent.state.model_dump(mode="json"),
            "scroll": {"through": answer},
        }
        await session.save_turn_session_state(
            **CHAT,
            turn_id=recorder.turn_id,
            agent=proxy,
            pending_commit=request.request_context[TURN_COMMIT_KEY],
        )
        await recorder.finish(ends)

    await codex("Q1", "A1")
    await own("Q2", "A2", ends)
    # A turn that stopped has passed nothing on. It saved its question and
    # what it had answered, without the history it was handed and without
    # the scroll built over that history.
    kept = ends == "completed"
    first = ["Q1", "A1", "Q2", "A2"] if kept else ["Q2", "A2"]
    assert await saved() == (first, {"through": "A2"} if kept else None)
    await codex("Q3", "A3")
    await own("Q4", "A4", "completed")
    # The next turn is handed what no completed turn of the built-in agent
    # kept, after what is saved: each turn is in its context once.
    again = [] if kept else ["Q1", "A1"]
    assert await saved() == (
        [*first, *again, "Q3", "A3", "Q4", "A4"],
        {"through": "A4"},
    )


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
        handed = chat.catalog.public_handoff(
            **who,
            form="inline",
            budget=4096,
        )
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
            form="built_in",
            after_turn=own.handoff_after,
        )
        assert str(handed.messages).count("done") == (
            0 if copy is answered else 1
        )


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


async def test_an_older_command_is_handed_on_by_the_thread_it_was_bound_to(
    chat,
    tmp_path,
    monkeypatch,
):
    """Such a turn names its Harness only there, and has no receipt."""
    from qwenpaw.app.chats.api import _turn_fork_capability

    chat.write("before", "codex", "Q1", "A1", legacy=True)
    chat.begin("asked", None, "/skills", "done")
    chat.native("asked", "codex", "session_bound")
    chat.end("asked", "completed")
    chat.write("after", "codex", "Q2", "A2", legacy=True)
    whole = fork(chat, name="whole")
    upto = fork(chat, "after", name="upto")
    # A copy leaves the thread behind, so it says who answered. A copy of
    # that copy has only what the first one said.
    for copy in (
        CHAT,
        whole,
        fork(chat, source=whole, name="again"),
        upto,
        fork(chat, "after", upto, "upto-again"),
    ):
        state = partial(chat.catalog.harness_resume_state, **copy)
        assert (state(harness="codex").binding is None) is (copy is not CHAT)
        own = state(harness="qwenpaw")
        assert own.has_external_history and own.handoff_after == 0
        handed = build_handoff(
            chat.catalog,
            copy,
            form="built_in",
            after_turn=own.handoff_after,
        ).messages
        handed = "".join(text for _, text in handed)
        assert handed.count("/skills") == handed.count("done") == 1, copy
        found = chat.catalog.read_public_history(
            **copy,
            query="done",
            include_harness=True,
        )["matches"]
        assert [reply.get("harness") for reply in found] == ["codex"], copy

    def starts(copy):
        """The Harness and the origin that each turn of a copy starts with."""
        file = chat.catalog.storage_id_for(**copy) + ".db"
        with sqlite3.connect(tmp_path / "transcripts" / file) as db:
            return db.execute(
                "SELECT turn_id, json_extract(payload_json,'$.harness'), "
                "json_extract(payload_json,'$.origin') FROM event_log "
                "WHERE event_type='turn.started' ORDER BY seq",
            ).fetchall()

    # An older chat is known by its first turn, which names no Harness. A
    # copy up to a turn keeps that, and says apart who answered each turn.
    turns = ("before", "asked", "after")
    assert starts(upto) == [(turn, None, "codex") for turn in turns]
    # The command has no receipt to fork from, in the copy as in the chat.
    # Without its origin the built-in agent would be asked for one.
    plugin = SimpleNamespace(
        status="available",
        capabilities=SimpleNamespace(fork_mode="any"),
    )
    plugins = SimpleNamespace(describe=lambda _: plugin)
    monkeypatch.setattr(
        "qwenpaw.app.chats.api.PluginRegistry",
        lambda: SimpleNamespace(backend_registry=plugins),
    )
    agent = SimpleNamespace(
        transcript_store=chat.catalog,
        config=SimpleNamespace(backend="qwenpaw"),
    )
    for copy in (CHAT, upto):
        facts = chat.catalog.read_provider_state(**copy)
        offer = await _turn_fork_capability(
            agent,
            ChatSpec(**copy),
            "asked",
            facts,
        )
        assert offer == {
            "can_fork": False,
            "reason": "This turn has no completed native fork boundary",
        }, copy
    # A chat that no user opened in the Console says no more in its copy
    # than it did: its turns are known by the receipts they take along, and
    # the command left none.
    other = fork(chat, "after", name="other", own=False)
    assert starts(other) == [(turn, None, None) for turn in turns]
    answered = chat.catalog.read_provider_state(**other)["turn_harnesses"]
    assert answered == {"before": "codex", "after": "codex"}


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
            form="inline",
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


async def test_fresh_session_after_restart_gets_prior_same_harness_turn(
    chat,
    tmp_path,
):
    chat.write("t1", "fresh", "Use release B", "The rollback file is ready")
    chat.catalog.close()
    chat.catalog = TranscriptCatalog(tmp_path)
    assert gap(chat, "fresh") is None
    received = await deliver(
        chat,
        "continue",
        harness="fresh",
        verified_resume=False,
    )
    assert received.count("Use release B") == 1
    assert received.count("The rollback file is ready") == 1
    assert "recall_history" not in received
    assert received.endswith("</system-info>\n\ncontinue")


def test_a_harness_without_an_attachment_channel_is_told_where_files_are(
    tmp_path,
):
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
    # A message that is only files still says something.
    for text, expected in (("看附件", "看附件\n" + notes), ("", notes)):
        named = BackendExecution._name_uploads(HarnessRunRequest(text, files))
        assert named.prompt == expected and named.attachments == ()
    for native, paths in ((True, False), (False, True), (False, False)):
        shown = _console_capabilities(
            managed(attachments=native, attachment_paths=paths),
        )
        assert shown["attachments"] is (native or paths)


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


@pytest.mark.parametrize("by", ["turn", "command", "other channel"])
async def test_a_plugin_never_says_which_turns_its_thread_covers(
    chat,
    tmp_path,
    by,
):
    who = dict(CHAT, channel="telegram") if by == "other channel" else CHAT
    if who is CHAT:
        chat.write("t1", "codex", "Q1", "A1", cwd=tmp_path)
        chat.write("t2", "claude-agent", "Q2", "A2")
    claim = {"external_session_id": "codex-1", "covered_through": 99}
    facts = [
        HarnessEvent(HarnessEventKind.SESSION_BOUND, data=claim),
        HarnessEvent(
            HarnessEventKind.TURN_BOUNDARY,
            data={**claim, "boundary_id": "end"},
        ),
    ]
    if by == "command":
        await run_command(chat, tmp_path, "compact", *facts)
    else:
        backend = Backend(reply=[*facts, *says("A3")], thread="codex-1")
        if who is not CHAT:
            backend = Plain()
            backend.reply = [*facts, *backend.reply]
        await send(chat, tmp_path, "Q3", backend, who=who, fork_mode="turn")
    with sqlite3.connect(next((tmp_path / "transcripts").glob("*.db"))) as db:
        covered = db.execute(
            "SELECT json_extract(payload_json,'$.covered_through') "
            "FROM event_log WHERE event_type LIKE 'provider.%' "
            "AND turn_id=(SELECT turn_id FROM transcript_turns "
            "ORDER BY turn_seq DESC LIMIT 1) ORDER BY seq",
        ).fetchall()
    # A command leaves the turn it was not handed to the next message.
    assert covered[-1] == ((1,) if by == "command" else (None,))
    assert set(covered[:-1]) == {(None,)}
    if who is CHAT:
        assert gap(chat) == (1 if by == "command" else None)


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

    # A first visit, a regeneration and a confirmed replacement thread start
    # from the first visible turn.
    for start in ("first visit", "regeneration", "replacement"):
        if start == "replacement":
            chat.authorize_harness_replacement(
                harness="third-party",
                revision=chat.resume("third-party").revision,
                cwd="/project",
            )
        who = "newcomer" if start == "first visit" else "third-party"
        again = start == "regeneration"
        whole = await send("继续", harness=who, regenerating=again)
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
    assert chat.delivery_status(turn_id="now") == "unknown"
    assert not chat.resume("third-party").injection_unconfirmed

    # An unknown outcome must not send the history twice.
    chat.begin("lost", "third-party", claim_delivery=True)
    uncertain = Backend(accepts=None)
    with pytest.raises(SDKError, match="inject_history"):
        await send(uncertain, turn_id="lost")
    assert len(uncertain.injected) == 1 and not uncertain.prompts
    chat.end("lost", "failed")
    # That injection into this thread never got its confirmation.
    assert chat.resume("third-party").injection_unconfirmed
    skipped = Backend()
    assert await send(skipped) == received
    assert not skipped.injected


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
    # Zero is the smallest handoff, not none.
    [messages] = backend.injected
    assert "已收" in str(messages)
    assert sum(len(text.encode()) for _, text in messages) <= 2048


NATIVE = {"thread_id": "codex-1", "handoff_delivery": "native"}


@pytest.mark.parametrize(
    "early_boundary, ended, status, receipt, confirmed",
    [
        (False, "interrupted", "cancelled", "stop", True),
        (True, "interrupted", "cancelled", "stop", True),
        (True, "interrupted", "failed", "stop", False),
        (True, "interrupted", "cancelled", "wrong", False),
        (True, "interrupted", "cancelled", None, False),
        (True, "failed", "failed", "stop", True),
        (True, "failed", "failed", "wrong", False),
        (True, "failed", "failed", None, False),
    ],
)
async def test_only_a_confirmed_end_covers_the_history_it_was_given(
    chat,
    tmp_path,
    resume,
    early_boundary,
    ended,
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
        chat.record_delivery(turn_id="stopped", phase=ended, data=data)
    chat.end("stopped", status)
    state = chat.resume()
    assert getattr(state, ended) is confirmed
    assert state.diverged is not confirmed
    assert state.covered == (3 if confirmed else 1)
    if confirmed:
        binding = await resume()
        assert getattr(binding, ended) and binding.receipt == "stop"
        assert binding.thread_id == "codex-1" and gap(chat) is None
        chat.write("later", "qwenpaw", "Q3", "A3")
        assert gap(chat) == 3
        chat.write("resumed", "codex", "Q4", "A4", cwd=tmp_path)
        binding = await resume()
        assert not (binding.interrupted or binding.failed)
        assert binding.receipt == "resumed-done"


@pytest.mark.parametrize("reported", [True, False])
async def test_a_failed_turn_leaves_the_thread_usable_once_codex_reports_it(
    chat,
    tmp_path,
    resume,
    reported,
):
    """A process that dies with the turn does not say how it ended."""
    data = {"external_session_id": "codex-1", "boundary_id": "limit"}
    sent = HarnessEvent(HarnessEventKind.TURN_BOUNDARY, data=data)
    end = {"receipt": "limit"} if reported else {}
    failed = HarnessEvent(HarnessEventKind.ERROR, text="limit", data=end)
    backend = Backend(reply=[sent, failed], thread="codex-1")
    await send(chat, tmp_path, "Q", backend, ends="failed")
    if reported:
        binding = await resume()
        assert (binding.thread_id, binding.receipt) == ("codex-1", "limit")
        assert binding.failed and gap(chat) is None
    else:
        with pytest.raises(HarnessResumeError):
            await resume()


@pytest.mark.parametrize(
    "harness, confirmed, notice",
    [
        ("codex", None, "unknown"),
        ("codex", "interrupted", None),
        ("codex", "failed", None),
        ("qwenpaw", None, None),
    ],
)
def test_only_a_stop_that_may_have_gone_on_shows_a_notice(
    chat,
    harness,
    confirmed,
    notice,
):
    sent = {"dispatch": NATIVE, "claim_delivery": True}
    chat.begin("stopped", harness, "Q", **sent)
    if confirmed:
        data = {"harness": harness, "receipt": "stop"}
        chat.record_delivery(turn_id="stopped", phase=confirmed, data=data)
    chat.end("stopped", "cancelled")
    assert chat.catalog.latest_delivery_notice(**CHAT) == notice
    # Sending the same request again is refused in any case.
    status = chat.catalog.delivery_status(**CHAT, turn_id="stopped")
    assert status == "unknown"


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
        ("session_handoff", dict(handoff_transport="native")),
        ("session_handoff", dict(handoff_transport="document")),
    ):
        with pytest.raises(SDKError, match=match):
            HarnessCapabilities(**capabilities)


@pytest.mark.parametrize("transport", ["inline", "native", "document"])
async def test_each_transport_carries_the_gap_in_its_own_channel(
    chat,
    transport,
):
    chat.write("one", "third-party", "seen-question", "seen-answer")
    chat.write("two", "qwenpaw", "missed-question", "missed-answer")
    # A size callback alone does not opt in to another transport.
    backend = Backend(budget=AsyncMock(return_value=65536))
    prompt = await deliver(
        chat,
        "continue",
        backend,
        harness="third-party",
        transport=transport,
    )
    content = {
        "inline": prompt.removesuffix("continue"),
        "native": "".join(text for gap in backend.injected for _, text in gap),
        "document": backend.request.history,
    }
    assert prompt.endswith("continue") and not backend.request.history_path
    assert [name for name, text in content.items() if text] == [transport]
    assert "seen-" not in content[transport]
    assert content[transport].count("missed-question") == 1
    assert content[transport].count("missed-answer") == 1


async def test_document_delivers_the_whole_gap_or_a_private_file(
    chat,
    tmp_path,
):
    async def send(limit, **options):
        backend = Backend(budget=AsyncMock(return_value=limit))
        options = {"harness": "claude-agent", **options}
        prompt = await deliver(
            chat,
            "只改标题",
            backend,
            transport="document",
            **options,
        )
        assert prompt == "只改标题"
        return backend

    chat.write("old", "claude-agent", "seen", "already delivered")
    original = "首行\n" + "纸" * 60000 + "\n最后一行"
    secret = 'Q1 {"access_token":"MUST_NOT_LEAK"}'
    chat.write("a", "codex", secret, original)
    chat.write("b", "qwenpaw", "Q2", "A2")
    start = gap(chat, "claude-agent")
    backend = await send(300000)
    backend.budget.assert_awaited_once_with("只改标题")
    history = backend.request.history
    assert backend.request.history_path is None and "seen" not in history
    assert "MUST_NOT_LEAK" not in history and "[secret redacted]" in history
    assert original in history and history.endswith("第3轮·助手：A2\n")
    assert not list(tmp_path.rglob("*.handoff-*.txt"))

    raw = history.encode()
    request = (await send(len(raw) - 1)).request
    file = request.history_path
    assert file.parent == tmp_path / "transcripts"
    assert file.read_bytes() == raw and not file.stat().st_mode & 0o222
    assert "首行" not in request.history and "2～3" in request.history
    assert str(file) in request.history
    exact = chat.handoff_document(budget=len(raw), after_turn=start)
    assert exact.path is None
    assert exact.sha256 == hashlib.sha256(raw).hexdigest()
    chat.write("caught-up", "claude-agent", "Q3", "A3")
    backend = await send(0)
    backend.budget.assert_not_awaited()
    assert not backend.request.history

    # The snapshot follows its chat through deletion, restore and reset.
    staged = chat.stage_session_deletion()
    assert not file.exists()
    chat.catalog.restore_staged_session_deletion(staged)
    assert file.read_bytes() == raw
    chat.write_runtime_state(state={}, reset_context=True)
    assert not file.exists()
    assert chat.handoff_document(budget=1, after_turn=0) is None
    chat.write("fresh", "codex", "new question", "new answer")
    fresh = chat.handoff_document(budget=1, after_turn=0)
    assert "首行" not in fresh.path.read_text(encoding="utf-8")
    assert chat.delete_session() and not fresh.path.exists()


async def test_snapshot_grants_follow_only_the_verified_thread(chat, tmp_path):
    def grants(harness="claude-agent"):
        return chat.resume(harness).history_files

    def finish(turn, thread, account="account", project="/project"):
        place = {"namespace": account, "cwd": project}
        chat.bind(turn, "claude-agent", turn, thread=thread, **place)
        chat.end(turn, "completed")

    chat.write("a", "codex", "earlier", "answer")
    chat.begin("t", "claude-agent", claim_delivery=True)
    backend = Backend(budget=AsyncMock(return_value=0))
    await deliver(
        chat,
        "continue",
        backend,
        harness="claude-agent",
        transport="document",
        turn_id="t",
    )
    path = backend.request.history_path
    info = path.lstat()
    expected = {str(path): (info.st_dev, info.st_ino, info.st_ctime_ns)}
    finish("t", "thread-1")
    chat.catalog.close()
    chat.catalog = TranscriptCatalog(tmp_path)
    assert grants() == expected and not grants("codex")
    chat.begin("next", "claude-agent")
    finish("next", "thread-1")
    assert grants() == expected
    for turn, *owner in (
        ("moved", "thread-1", "account", "/different"),
        ("logout", "thread-1", "other", "/project"),
        ("new", "thread-2", "account", "/project"),
    ):
        chat.begin(turn, "claude-agent")
        finish(turn, *owner)
        assert not grants()
    chat.write_runtime_state(state={}, reset_context=True)
    assert not grants() and not path.exists()


def test_retry_cleans_only_the_staged_chat_snapshot(chat):
    chat.write("q", "codex", "question", "answer")
    snap = chat.handoff_document(budget=0, after_turn=0)
    storage_id = chat.storage_id_for()
    staged = chat.stage_session_deletion()
    leftover = dict(staged.files)[snap.path]
    assert leftover.exists()
    chat.catalog.restore_staged_session_deletion(staged)
    assert chat.delete_session()
    # A failed unlink left just the archive after removing the staged DB.
    leftover.write_text("leftover", encoding="utf-8")
    other = leftover.with_name(".deleting-other.db.handoff-test.txt")
    other.write_text("other", encoding="utf-8")
    target = {**CHAT, "storage_id": storage_id}
    chat.catalog.cleanup_deletion_target(target)
    assert not leftover.exists() and other.exists()


def test_handoff_document_excludes_replaced_and_refused_turns(chat):
    chat.write("old", "codex", "Q1", "discard this")
    answer = said("kept", "assistant")
    chat.write("new", "codex", answer, replaces_turn_id="old")
    chat.begin("rejected", "codex", "excluded", dispatch={})
    error = {"code": "harness_provider_refusal"}
    chat.end("rejected", "failed", error=error)
    archive = chat.handoff_document(budget=0, after_turn=0)
    text = archive.path.read_text(encoding="utf-8")
    assert text == "第2轮·助手：kept\n"
