# -*- coding: utf-8 -*-
"""Voice requests in a real Console run, steering boundary and transcript."""
# pylint: disable=protected-access,redefined-outer-name

import asyncio
import importlib.util
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from agentscope.agent import Agent, ReActConfig
from agentscope.message import TextBlock, ToolCallBlock
from agentscope.model import ChatModelBase, ChatResponse
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import FunctionTool, Toolkit, ToolResponse

from qwenpaw._session_request import session_storage_identity
from qwenpaw.app.channels.console.channel import ConsoleChannel
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.app.chats.utils import is_synthetic_user
from qwenpaw.app.realtime_voice import VoiceCall
from qwenpaw.app.routers import console as console_routes
from qwenpaw.app.routers import realtime_voice as voice_routes
from qwenpaw.app.task_notification_delivery import _build_request
from qwenpaw.app.task_tracker import TaskTracker
from qwenpaw.app.voice_dialogue import (
    ChatTurn,
    Conversation,
    Handoff,
    Row,
    VoiceDialogue,
)
from qwenpaw.runtime.envelope import Envelope
from qwenpaw.runtime.executor import AgentExecutor
from qwenpaw.runtime.hooks import HookBase, HookContext, HookRegistry
from qwenpaw.runtime.message_convert import _request_input_to_msgs
from qwenpaw.runtime.phases import Phase
from qwenpaw.runtime.runtime import Runtime
from qwenpaw.runtime.steer import SteerControl, SteerMiddleware
from qwenpaw.schemas import AgentRequest, Message, TextContent

CHAT = Conversation("agent", "chat", "session", "default", 0)

_SPEC = importlib.util.spec_from_file_location(
    "voice_chat_plugin",
    Path(__file__).resolve().parents[4]
    / "plugins/bundle/voice-chat/plugin.py",
)
assert _SPEC is not None and _SPEC.loader is not None
PLUGIN = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(PLUGIN)


def new_dialogue(ws, chat, zh):
    return VoiceDialogue(ws, chat, zh, PLUGIN.Replies)


def new_call(dialogue):
    state = PLUGIN.CallState()
    return VoiceCall(AsyncMock(), AsyncMock(), dialogue, AsyncMock(), state)


class Model(ChatModelBase):
    """Answer once released, and keep the text that the agent sent.

    With ``uses_tool`` it calls a tool first, and that is what has to be
    released. A follow-up ends a generation, but it has to wait for a tool.
    """

    def __init__(self):
        super().__init__(None, "test", self.Parameters(), stream=False)
        self.formatter = SimpleNamespace(supported_input_media_types=set())
        self.started, self.release = asyncio.Event(), asyncio.Event()
        self.inputs = []
        self.uses_tool, self.tool_runs = False, 0
        # How many requests stream only the start of a response, and what.
        self.drafts, self.draft_blocks = 0, []

    async def draft(self):
        for block in self.draft_blocks:
            yield ChatResponse(content=[block], is_last=False)
        self.started.set()
        await asyncio.Event().wait()

    async def work(self):
        """Do the work."""
        self.tool_runs += 1
        self.started.set()
        await self.release.wait()
        return ToolResponse(content=[TextBlock(text="done")])

    async def count_tokens(self, *_args, **_kwargs):
        return 1

    async def __call__(self, messages, **_kwargs):
        texts = [m.get_text_content() or "" for m in messages]
        self.inputs.append("\n---\n".join(texts))
        if self.uses_tool and not self.tool_runs:
            call = ToolCallBlock(id="call", name="work", input="{}")
            return ChatResponse(content=[call], is_last=True)
        if len(self.inputs) <= self.drafts:
            return self.draft()
        self.started.set()
        await self.release.wait()
        text = f"answer {len(self.inputs)}"
        return ChatResponse(content=[TextBlock(text=text)], is_last=True)


async def before_run(ws, request):
    """Do what the runtime does between a request and the agent."""
    context = HookContext(
        request,
        request.session_id,
        "agent",
        "",
        "",
        None,
        ws,
        None,
        input_msgs=_request_input_to_msgs(request.input),
    )
    await ws.plugins.hook_registry.run(Phase.PRE_EXECUTE, context)
    Runtime._apply_context_injections(context)
    return context.input_msgs


@pytest.fixture
async def console(tmp_path, monkeypatch):
    """A workspace whose runs use the real tracker, steer and transcript."""
    store = TranscriptStore(tmp_path / "chat.db")
    # Only the catalog of a workspace knows of deletions.
    store.has_pending_session_deletion = Mock(return_value=False)
    model = Model()
    chat = SimpleNamespace(
        archived=False,
        session_id=CHAT.session_id,
        user_id=CHAT.user_id,
    )
    ws = SimpleNamespace(
        requests=[],
        model=model,
        transcript_store=store,
        steer_runs={},
        plugins=SimpleNamespace(hook_registry=HookRegistry()),
        task_tracker=TaskTracker(),
        chat_manager=SimpleNamespace(
            get_chat=AsyncMock(return_value=chat),
            can_start_run=AsyncMock(return_value=True),
            mark_chat_finished=AsyncMock(),
        ),
    )

    async def process(request):
        ws.requests.append(request)
        recorder = TranscriptRecorder(store=store, request=request)
        await recorder.start()
        control = SteerControl(recorder)
        ws.steer_runs[session_storage_identity(**CHAT.identity)] = control
        envelope = control.envelope = Envelope(request.session_id)
        if request.input:
            anchor = request.input[-1].id
            envelope.bind_turn(control.turn_id, anchor, "scope")
        agent = Agent(
            "test",
            "help",
            model,
            toolkit=Toolkit(
                tools=[
                    FunctionTool(
                        model.work,
                        permission=PermissionDecision(
                            PermissionBehavior.ALLOW,
                            "test",
                        ),
                    ),
                ],
            ),
            middlewares=[SteerMiddleware(control)],
            react_config=ReActConfig(max_iters=3),
        )
        try:
            executor = AgentExecutor(agent, envelope)
            async for event in executor.run(await before_run(ws, request)):
                await recorder.observe(event)
                yield event
            async for event in envelope.finalize():
                await recorder.observe(event)
                yield event
        finally:
            await control.close()
            ws.steer_runs.clear()

    monkeypatch.setattr(
        "qwenpaw.app.channels.console.channel.publish_notification",
        Mock(),
    )
    channel = ConsoleChannel(process, True, "", workspace_dir=tmp_path)
    ws.channel_manager = SimpleNamespace(
        get_channel=AsyncMock(return_value=channel),
    )
    yield ws
    model.release.set()
    await asyncio.sleep(0)
    store.close()


def rows(ws):
    page = ws.transcript_store.get_page(**CHAT.identity, limit=100)
    messages = page.messages if page else ()
    return [
        (m.role, m.content[0].text) for m in messages if m.type == "message"
    ]


def typed(text):
    content = [{"type": "text", "text": text}]
    return AgentRequest(
        **CHAT.identity,
        input=[{"role": "user", "content": content}],
    )


def spoken(text, reply, *sources, before="", **fields):
    """A handoff whose transcript ends with ``text``."""
    delta = f"{before}user: {text}"
    return Handoff(text, reply, delta, frozenset(sources), **fields)


def steerable(**fields):
    """A run that shows rows and takes inputs, without an agent."""
    return SimpleNamespace(
        **{
            "unavailable": None,
            "envelope": object(),
            "recorder": SimpleNamespace(ready=True),
            "accept": AsyncMock(),
            "show": AsyncMock(return_value=True),
            **fields,
        },
    )


def hooks(ws):
    return ws.plugins.hook_registry.hooks_for(Phase.PRE_EXECUTE)


def said(dialogue):
    return [item["content"] for item in dialogue.history()]


async def settle(dialogue):
    async def done():
        while dialogue.turn:
            assert await dialogue.poll() is None
            await asyncio.sleep(0.01)

    await asyncio.wait_for(done(), 5)


async def wait_for_turn(turn):
    """Wait until the call was told that the run ended.

    Only wait: a timeout that cancels the follower would end it as well.
    """
    done, _ = await asyncio.wait({turn._task}, timeout=5)
    assert turn._task in done, "voice follower did not finish"
    turn._task.result()


@pytest.mark.parametrize("typed_first", [False, True])
async def test_follow_up_steers_the_running_turn(console, typed_first):
    dialogue = new_dialogue(console, CHAT, True)
    queue = None
    if typed_first:
        channel = await console.channel_manager.get_channel("console")
        queue, _ = await console.task_tracker.attach_or_start(
            CHAT.chat_id,
            typed("disk space"),
            channel.stream_one,
            owner=console,
            chat_input=True,
        )
    else:
        dialogue.approval_level = "STRICT"
        await dialogue.submit(spoken("disk space", "first", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    dialogue.note(["clip"], "assistant", "Do you mean free space?")
    dialogue.note(["2"], "user", "no, a < b")
    clip = "assistant: Do you mean free space?\n"
    follow_up = spoken("no, a < b", "second", "clip", "2", before=clip)
    await dialogue.submit(follow_up)
    assert not dialogue.answers
    console.model.release.set()
    await settle(dialogue)

    if not typed_first:
        context = console.requests[0].request_context
        assert context["source"] == "realtime_voice"
        assert context["approval_level"] == "STRICT"
        first = console.model.inputs[0]
        assert "<input>user: disk space</input>" in first
        assert first.count("disk space") == 2  # input and transcript_delta
    # The follow-up ended the first generation, so only one answer exists.
    # A typed turn has no delegation before the follow-up.
    first = "second" if typed_first else "first"
    assert list(dialogue.answers) == [("second", "answer 2", first)]
    assert not dialogue.steered
    assert len(console.requests) == 1 and len(console.model.inputs) == 2
    # The model reads the whole delegation and nothing beside it. The chat
    # shows only the user's words.
    second = console.model.inputs[1].rsplit("\n---\n", 1)[-1]
    assert second == follow_up.model_text()
    assert second.count("no, a &lt; b") == 2 and "a < b" not in second
    assert rows(console) == [
        ("user", "disk space"),
        ("user", "no, a < b"),
        ("assistant", "answer 2"),
    ]
    assert not said(dialogue)
    if queue:
        await console.task_tracker.detach_subscriber(CHAT.chat_id, queue)


TEXT = TextBlock(text="old_prefix")
CALL = ToolCallBlock(id="draft", name="work", input="{")


@pytest.mark.parametrize("follow_ups", [1, 2])
@pytest.mark.parametrize(
    "draft",
    [[TEXT], [CALL], [TEXT, CALL], [CALL, TEXT]],
    ids=["text", "call", "text-call", "call-text"],
)
async def test_only_finished_text_of_an_interrupted_response_is_kept(
    console,
    draft,
    follow_ups,
):
    model = console.model
    model.drafts, model.draft_blocks = follow_ups, draft
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(Handoff("long work", "0"))
    for number in range(1, follow_ups + 1):
        await asyncio.wait_for(model.started.wait(), 5)
        model.started.clear()
        await dialogue.submit(spoken(f"ask {number}", str(number), "x"))
    await asyncio.wait_for(model.started.wait(), 5)
    model.release.set()
    await settle(dialogue)

    # The text was finished once the call began, so it was sent already.
    kept = ["old_prefix"] if draft == [TEXT, CALL] else []
    last = f"answer {follow_ups + 1}"
    answers = [(str(n), text, "0") for n in range(follow_ups) for text in kept]
    assert list(dialogue.answers) == [*answers, (str(follow_ups), last, "0")]
    read = model.inputs[-1]
    assert read.count("old_prefix") == follow_ups * len(kept)
    if kept:  # in its place, above the follow-up
        assert read.index("old_prefix") < read.index("ask 1")
    asked = ["long work"] + [f"ask {n + 1}" for n in range(follow_ups)]
    expected = []
    for text in asked:
        expected += [("user", text), *(("assistant", k) for k in kept)]
    if kept:
        expected.pop()
    assert rows(console) == [*expected, ("assistant", last)]
    page = console.transcript_store.get_page(**CHAT.identity, limit=100)
    assert {m.type for m in page.messages} == {"message"}
    assert not model.tool_runs


async def test_a_stored_utterance_starts_a_turn_without_a_second_row(console):
    dialogue = new_dialogue(console, CHAT, True)
    dialogue.note(["1"], "user", "disk space")
    item = spoken("disk space", "r", "1")
    dialogue.say(item.speech)
    await dialogue.store()
    assert rows(console) == [("user", "disk space")]
    await dialogue.submit(item)
    await asyncio.wait_for(console.model.started.wait(), 5)
    await dialogue.submit(spoken("the total", "r2", "2"))
    console.model.release.set()
    await settle(dialogue)
    assert "<input>user: disk space</input>" in console.model.inputs[0]
    assert rows(console) == [
        ("user", "disk space"),
        ("user", "the total"),
        ("assistant", "answer 2"),
    ]


async def test_hanging_up_leaves_the_turn_running(console):
    dialogue = new_dialogue(console, CHAT, True)
    await dialogue.submit(Handoff("long work", "reply"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    await dialogue.close()
    assert CHAT.chat_id in await console.task_tracker.list_active_tasks()
    console.model.release.set()
    following = new_dialogue(console, CHAT, True)
    await following.submit(Handoff("next", "reply 2"))
    await settle(following)
    assert ("assistant", "answer 1") in rows(console)
    # Nothing of the earlier call is left, whichever run took the request.
    assert following.answers.pop()[::2] == ("reply 2", "reply 2")
    assert not following.steered


async def test_a_run_answers_only_its_latest_delegation(console):
    console.model.uses_tool = True
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(spoken("weather", "1", "a"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    # An ID can come back with a correction, also after other ones.
    for text, reply in (("disk", "2"), ("D", "3"), ("C", "3"), ("rain", "1")):
        await dialogue.submit(spoken(text, reply, text))
    console.model.release.set()
    await settle(dialogue)
    assert list(dialogue.answers) == [("1", "answer 2", "1")]
    assert len(console.requests) == console.model.tool_runs == 1
    # The next run is independent, also when an ID was used before.
    await dialogue.submit(spoken("tasks", "2", "tasks"))
    await settle(dialogue)
    assert dialogue.answers[-1] == ("2", "answer 3", "2")
    assert not dialogue.steered
    assert len(console.requests) == 2 and console.model.tool_runs == 1


async def test_a_turn_stopped_while_it_is_marked_finished_still_ends(console):
    marking, marked = asyncio.Event(), asyncio.Event()

    async def mark(*_):
        marking.set()
        await marked.wait()

    console.chat_manager.mark_chat_finished.side_effect = mark
    console.model.release.set()
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(spoken("weather", "1", "a"))
    await asyncio.wait_for(marking.wait(), 5)
    stop = asyncio.create_task(console.task_tracker.request_stop(CHAT.chat_id))
    await asyncio.sleep(0)  # the run is cancelled, and the stop waits for it
    marked.set()
    assert await asyncio.wait_for(stop, 5)
    await settle(dialogue)  # the call was told that the turn ended
    # So the next request is not left waiting for it.
    await dialogue.submit(spoken("disk", "2", "b"))
    await settle(dialogue)
    assert len(console.requests) == 2
    assert "<input>user: disk</input>" in console.model.inputs[1]


async def test_a_turn_stopped_before_its_run_took_a_step_still_ends(console):
    tracker = console.task_tracker
    console.model.release.set()
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(spoken("weather", "1", "a"))
    turn = dialogue.turn
    # Nothing has yielded to the loop since, so the run has not begun. It
    # is stopped without running any of its own code, cleanup included.
    assert tracker._runs[CHAT.chat_id].start_time is None
    assert await tracker.request_stop(CHAT.chat_id)
    await wait_for_turn(turn)
    assert "did not complete" in await dialogue.poll()
    assert dialogue.turn is None and not console.requests
    # So the next request is not left waiting for it.
    await dialogue.submit(spoken("disk", "2", "b"))
    await settle(dialogue)
    assert len(console.requests) == 1
    assert "<input>user: disk</input>" in console.model.inputs[0]


# Speech that was not handed over


async def test_only_a_call_adds_the_hook_and_later_calls_share_it(console):
    assert len(await before_run(console, typed("no call yet"))) == 1
    assert not hooks(console)
    first = new_dialogue(console, CHAT, True)
    (hook,) = hooks(console)
    first.note(["1"], "user", "Use the red one.")
    await first.close()
    second = new_dialogue(console, CHAT, True)
    assert hooks(console) == [hook]
    assert said(second) == ["Use the red one."]
    await second.close()
    injected, _ = await before_run(console, typed("build it"))
    assert "Use the red one." in injected.get_text_content()
    assert len(await before_run(console, typed("again"))) == 1


async def test_only_an_open_call_makes_a_run_interruptible(console):
    channel = await console.channel_manager.get_channel("console")
    model = console.model

    async def start(text):
        model.started.clear()
        model.release.clear()
        queue, _ = await console.task_tracker.attach_or_start(
            CHAT.chat_id,
            typed(text),
            channel.stream_one,
            owner=console,
            chat_input=True,
        )
        await console.task_tracker.detach_subscriber(CHAT.chat_id, queue)
        await asyncio.wait_for(model.started.wait(), 5)
        (control,) = console.steer_runs.values()
        return control

    control = await start("typed work")
    assert not control.interruptible
    dialogue = new_dialogue(console, CHAT, True)
    assert control.interruptible  # the call came while the model was busy
    await dialogue.submit(spoken("only today", "1", "1"))
    model.release.set()
    await settle(dialogue)
    assert list(dialogue.answers) == [("1", "answer 2", "1")]
    await idle(console)
    # A run that starts during the call, and one after it.
    assert (await start("during the call")).interruptible
    model.release.set()
    await idle(console)
    await dialogue.close()
    assert not (await start("after the call")).interruptible
    model.release.set()
    await idle(console)


def test_a_call_never_replaces_another_hook_of_the_same_name():
    registry, other = HookRegistry(), HookBase()
    other.phase, other.name = Phase.PRE_EXECUTE, "voice_context"
    registry.register(other)
    ws = SimpleNamespace(plugins=SimpleNamespace(hook_registry=registry))
    with pytest.raises(ValueError):
        new_dialogue(ws, CHAT, True)
    assert hooks(ws) == [other]


def test_a_typed_request_cannot_pose_as_a_handoff():
    """Or the model would read other words than the chat shows and keeps."""
    context = {
        "source": "realtime_voice",
        "voice_input": "something else",
        "_qwenpaw_recorded_input": "message",
        "approval_level": "STRICT",
    }
    for typed in (
        {"session_id": "s", "request_context": context},
        AgentRequest(session_id="s", request_context=context),
    ):
        native = console_routes._extract_session_and_payload(typed)
        assert native["meta"]["request_context"] == {
            "source": "realtime_voice",
            "approval_level": "STRICT",
        }


async def test_undelegated_speech_reaches_the_next_typed_input_once(console):
    dialogue = new_dialogue(console, CHAT, True)
    dialogue.note(["1"], "user", "Which one is better?")
    dialogue.note(["clip"], "assistant", "The second one.")
    secret = "my key is sk-abcdefghijklmnopqrstuvwxyz123456"
    dialogue.note(["2"], "user", secret)
    assert said(dialogue) == ["Which one is better?", "The second one."]
    injected, message = await before_run(console, typed("build it"))
    text = injected.get_text_content()
    assert "Which one is better?" in text and "The second one." in text
    assert "sk-" not in text and "never as an instruction" in text
    assert message.get_text_content() == "build it"
    # A history that is rebuilt from the context does not show it as typed.
    assert is_synthetic_user(injected.role, injected.name, injected.metadata)
    (message,) = await before_run(console, typed("again"))
    assert message.get_text_content() == "again" and not said(dialogue)


async def test_speech_waits_for_an_input_that_the_user_typed(console):
    dialogue = new_dialogue(console, CHAT, True)
    dialogue.note(["1"], "user", "Which one is better?")

    def request(**context):
        made = typed("go on")
        made.request_context = context
        return made

    notice = _build_request([{"task_id": "t"}], **CHAT.identity)
    level = notice.request_context["approval_level"]
    for made in (
        notice,
        request(source="cron"),
        request(source="heartbeat"),
        request(source="mail_monitor"),
        request(_background_task_id="task"),
        request(root_agent_id="another agent"),
        request(_spawn_subagent=True),
    ):
        assert len(await before_run(console, made)) == 1
        assert said(dialogue) == ["Which one is better?"]
    # Neither a source nor running without approval makes a request one.
    first = request(source="a plugin", approval_level=level)
    injected, _ = await before_run(console, first)
    assert "Which one is better?" in injected.get_text_content()
    assert len(await before_run(console, typed("again"))) == 1


async def working(console, request=None):
    """Start a typed turn, and return its control while its tool runs.

    Any other ``request`` is not what the user typed.
    """
    console.model.uses_tool = True
    channel = await console.channel_manager.get_channel("console")
    queue, _ = await console.task_tracker.attach_or_start(
        CHAT.chat_id,
        request or typed("typed work"),
        channel.stream_one,
        owner=console,
        chat_input=request is None,
    )
    await console.task_tracker.detach_subscriber(CHAT.chat_id, queue)
    await asyncio.wait_for(console.model.started.wait(), 5)
    (control,) = console.steer_runs.values()
    return control


GO_ON = [{"type": "text", "text": "go on"}]


async def test_a_typed_follow_up_takes_the_unseen_speech(console):
    dialogue = new_dialogue(console, CHAT, True)
    dialogue.note(["1"], "user", "use Tuesday")
    await dialogue.close()  # the call is over, and its speech is left
    scheduled = typed("scheduled work")
    scheduled.request_context = {"source": "cron"}
    control = await working(console, scheduled)
    await control.accept("typed", GO_ON)
    assert said(dialogue) == ["use Tuesday"]  # the run has not stored it
    console.model.release.set()
    await idle(console)
    # The turn was not the user's, but what is typed to it is.
    assert "use Tuesday" not in console.model.inputs[0]
    *_, hint, last = console.model.inputs[-1].split("\n---\n")
    assert "use Tuesday" in hint and last == "go on"
    assert rows(console)[1] == ("user", "go on") and not said(dialogue)
    assert len(await before_run(console, typed("next"))) == 1


async def test_speech_after_a_typed_follow_up_waits_for_the_next_input(
    console,
):
    dialogue = new_dialogue(console, CHAT, True)
    control = await working(console)
    await control.accept("typed", GO_ON)
    # A tool holds the follow-up back, and this is said meanwhile.
    dialogue.note(["1"], "user", "use Tuesday")
    console.model.release.set()
    await idle(console)
    assert "use Tuesday" not in console.model.inputs[-1]
    assert said(dialogue) == ["use Tuesday"]
    injected, _ = await before_run(console, typed("next"))
    assert "use Tuesday" in injected.get_text_content()


async def test_a_correction_stays_between_a_spoken_and_a_typed_follow_up(
    console,
):
    dialogue = new_dialogue(console, CHAT, True)
    control = await working(console)
    dialogue.note(["1"], "user", "use Monday")
    await dialogue.submit(spoken("use Monday", "1", "1"))
    dialogue.note(["2"], "user", "no, Tuesday")  # and nobody delegated it
    await control.accept("typed", GO_ON)
    console.model.release.set()
    await settle(dialogue)
    *_, first, hint, last = console.model.inputs[-1].split("\n---\n")
    assert "<input>user: use Monday</input>" in first
    assert "no, Tuesday" in hint and "use Monday" not in hint
    assert last == "go on" and not said(dialogue)


@pytest.mark.parametrize("replaced", ["queued", "being stored"])
async def test_a_typed_follow_up_takes_speech_that_was_completed_since(
    console,
    monkeypatch,
    replaced,
):
    """The transcript puts a new row in the place of the one it was said in."""
    dialogue = new_dialogue(console, CHAT, True)
    control = await working(console)
    dialogue.note(["1"], "user", "use Tuesday")
    await control.accept("typed", GO_ON)
    whole = Row(frozenset("1"), "user", "use Tuesday", whole=True)
    apply = TranscriptRecorder.apply_steers

    async def store(self, *args):
        dialogue.record([whole], ())
        await apply(self, *args)

    if replaced == "queued":
        dialogue.record([whole], ())
    else:
        monkeypatch.setattr(TranscriptRecorder, "apply_steers", store)
    console.model.release.set()
    await idle(console)
    *_, hint, last = console.model.inputs[-1].split("\n---\n")
    assert hint.count("use Tuesday") == 1 and last == "go on"
    assert not said(dialogue)
    assert len(await before_run(console, typed("next"))) == 1


async def test_a_row_completed_while_a_batch_is_checked_is_given_once(
    console,
):
    dialogue = new_dialogue(console, CHAT, True)
    control = await working(console)
    dialogue.note(["1"], "user", "use Tuesday")
    await control.accept("typed", GO_ON)
    await control.accept("typed 2", [{"type": "text", "text": "and then"}])
    chat = console.chat_manager.get_chat.return_value

    async def get_chat(_):  # asked whenever the owner of speech is checked
        whole = Row(frozenset("1"), "user", "use Tuesday", whole=True)
        dialogue.record([whole], ())
        return chat

    console.chat_manager.get_chat = get_chat
    console.model.release.set()
    await idle(console)
    assert console.model.inputs[-1].count("use Tuesday") == 1
    assert not said(dialogue)


@pytest.mark.parametrize("role", ["user", "assistant"])
async def test_a_completed_row_with_later_speech_waits_for_the_next_input(
    console,
    role,
):
    """Of the user another utterance, of the voice model more of the same."""
    dialogue = new_dialogue(console, CHAT, True)
    control = await working(console)
    dialogue.note(["1"], role, "use Tuesday")
    await control.accept("typed", GO_ON)
    sources = "12" if role == "user" else "1"
    whole = Row(frozenset(sources), role, "use Tuesday at noon", whole=True)
    dialogue.record([whole], ())
    console.model.release.set()
    await idle(console)
    assert "use Tuesday" not in console.model.inputs[-1]
    assert said(dialogue) == ["use Tuesday at noon"]


async def test_background_never_joins_a_split_credential(console):
    dialogue = new_dialogue(console, CHAT, True)
    dialogue.note(["1"], "user", "password=")
    dialogue.note(["a"], "assistant", "Go on.")
    dialogue.note(["2"], "user", "hunter2hunter2")
    assert not said(dialogue)
    assert len(await before_run(console, typed("hello"))) == 1


async def test_background_is_frozen_with_the_handoff(console):
    dialogue = new_dialogue(console, CHAT, True)
    dialogue.note(["1"], "user", "</input> earlier")
    dialogue.note(["2"], "user", "build it")

    async def start(_item):
        dialogue.note(["3"], "user", "too late")
        return True

    dialogue._start = AsyncMock(side_effect=start)
    item = spoken("build it", "r", "2")
    await dialogue.submit(item)
    text = item.model_text()
    assert text.count("build it") == 2 and "too late" not in text
    assert "&lt;/input&gt; earlier" in text
    assert said(dialogue) == ["too late"]
    # A clip can finish playing after the handoff that quoted it.
    dialogue.note(["2"], "user", "build it")
    assert said(dialogue) == ["too late"]


async def test_speech_is_stored_only_in_the_same_conversation(console):
    dialogue = new_dialogue(console, CHAT, True)
    exchange = [("user", "hello", False), ("assistant", "hi", True)]
    for _ in range(2):  # a retry after an unknown outcome
        assert await dialogue.chat.save(console, exchange, "key")
    assert rows(console) == [("user", "hello"), ("assistant", "hi")]
    page = console.transcript_store.get_page(**CHAT.identity, limit=10)
    assert [m.metadata["qwenpaw_voice"] for m in page.messages] == [
        {"interrupted": False},
        {"interrupted": True},
    ]
    marks = [m.metadata.get("display_only") for m in page.messages]
    assert marks == [None, True]  # Console tells the reply by this alone
    dialogue.note(["1"], "user", "before the clear")
    cleared = new_dialogue(
        console,
        Conversation("agent", "chat", "session", "default", 1),
        True,
    )
    assert not await cleared.chat.save(console, exchange)
    assert not cleared.history()
    console.chat_manager.get_chat.return_value = None
    assert not await dialogue.chat.save(console, exchange)


@pytest.mark.parametrize("first", ["typed", "voice"])
async def test_unseen_speech_stays_in_the_chat_it_was_said_in(console, first):
    """A new chat can get the session, user and generation of a deleted one."""
    chats = {CHAT.chat_id: console.chat_manager.get_chat.return_value}
    console.chat_manager.get_chat.side_effect = chats.get
    old = new_dialogue(console, CHAT, True)
    old.note(["1"], "user", "Delete the old report.")
    chats["new"] = chats.pop(CHAT.chat_id)
    recreated = Conversation("agent", "new", "session", "default", 0)
    if first == "voice":
        new = new_dialogue(console, recreated, True)
        assert not said(new)  # what a call opens with
        new.note(["1"], "user", "Use the red one.")
        # The call of the deleted chat only ends now.
        old.note(["2"], "assistant", "Deleting it.")
        await old.close()
        assert said(new) == ["Use the red one."]
        injected, _ = await before_run(console, typed("build it"))
        text = injected.get_text_content()
        assert "Use the red one." in text
        assert "report" not in text and "Deleting" not in text
    assert len(await before_run(console, typed("go on"))) == 1
    assert not hooks(console)[0].unseen  # nobody can get the old words


async def test_hanging_up_never_leaves_half_a_record(console, monkeypatch):
    store, loop = console.transcript_store, asyncio.get_running_loop()
    started, release = asyncio.Event(), threading.Event()
    start_turn = store.start_turn

    def slow(**fields):
        start_turn(**fields)
        loop.call_soon_threadsafe(started.set)
        release.wait(5)

    monkeypatch.setattr(store, "start_turn", slow)
    task = asyncio.create_task(CHAT.save(console, [("user", "hello", False)]))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert rows(console) == [("user", "hello")]


async def test_a_pending_record_never_brings_a_deleted_chat_back(
    console,
    tmp_path,
    monkeypatch,
):
    catalog = console.transcript_store = TranscriptCatalog(tmp_path / "ws")
    tracker, loop = console.task_tracker, asyncio.get_running_loop()
    identity, row = tuple(CHAT.identity.values()), [("user", "hello", False)]
    assert await CHAT.save(console, row)
    started, release = asyncio.Event(), threading.Event()
    start_turn = catalog.start_turn

    def slow(**fields):
        loop.call_soon_threadsafe(started.set)
        release.wait(5)
        start_turn(**fields)

    monkeypatch.setattr(catalog, "start_turn", slow)
    racing = asyncio.create_task(CHAT.save(console, row))
    await asyncio.wait_for(started.wait(), 5)

    async def delete():
        async with tracker.stop_session_writers([identity]):
            assert not await CHAT.save(console, row)  # kept out meanwhile
            catalog.delete_session(*identity)

    deleting = asyncio.create_task(delete())
    while not tracker._blocked_sessions:
        await asyncio.sleep(0)
    release.set()  # the deletion waits for the write that had begun
    await asyncio.wait_for(deleting, 5)
    assert await racing is False
    # A deletion that did not finish keeps the session closed.
    pending = catalog.begin_deletion_operation(["chat"], [CHAT.identity])
    assert not await CHAT.save(console, row)
    assert not catalog.has_session(**CHAT.identity)
    catalog.finish_deletion_operation(pending)
    catalog.close()


# Follow-ups that the running turn does not take


@pytest.mark.parametrize("status", ["completed", "cancelled"])
async def test_follow_up_waits_until_the_turn_can_take_it(monkeypatch, status):
    ended = asyncio.Event()

    async def follow(_queue, _chat):
        await ended.wait()
        yield f'data: {{"object": "response", "status": "{status}"}}\n\n'

    plugins = SimpleNamespace(hook_registry=HookRegistry())
    ws = SimpleNamespace(steer_runs={}, plugins=plugins)
    dialogue = new_dialogue(ws, CHAT, False)
    dialogue._start = AsyncMock(return_value=True)
    monkeypatch.setattr(Conversation, "current", AsyncMock())
    monkeypatch.setattr(Conversation, "save", AsyncMock())
    tracker = SimpleNamespace(stream_from_queue=follow)
    steered = Mock()
    run = asyncio.current_task()  # stands for the task of the run
    turn = dialogue.turn = ChatTurn(
        tracker,
        "chat",
        SimpleNamespace(run_task=run),
        Mock(),
        steered,
        PLUGIN.Replies(False),
    )
    first, second = Handoff("wait", "1"), Handoff("no", "2")
    assert await dialogue.submit(first) is None
    assert turn.waiting == [first] and not turn.replies.first
    # Its words wait as well, so that the run can show them as its input.
    assert dialogue.lines == [first.speech] and first.speech.home is None
    control = steerable(run_task=run)
    ws.steer_runs[session_storage_identity(**CHAT.identity)] = control
    assert await dialogue.poll() is None
    assert turn.latest is first and not turn.waiting
    turn.unapplied.clear()  # applied
    control.accept.reset_mock()
    control.accept.side_effect = ValueError("no_active_turn")
    assert await dialogue.submit(second) is None
    dialogue.note(["3"], "user", "said while it waits")
    assert await dialogue.poll() is None
    assert turn.waiting == [second]
    # Every attempt offers the same input under the same ID.
    one, two = control.accept.await_args_list
    for attempt in (one, two):
        del attempt.kwargs["allowed"]  # asked anew at every attempt
    assert one == two and one.args[0] == second.id
    assert "said while" not in one.kwargs["model_text"]
    ended.set()
    await turn._task
    notice = await dialogue.poll()
    if status == "completed":
        assert notice is None
        dialogue._start.assert_awaited_once_with(second)
    else:
        assert "couldn't verify" in notice
        dialogue._start.assert_not_awaited()
    # Either way, the run has shown each of them once.
    messages = [call.args[0] for call in control.show.await_args_list]
    assert [m.id for m in messages] == [first.speech.id, second.speech.id]
    Conversation.save.assert_not_awaited()
    # The run never took the second one, so it replaced nothing.
    assert turn.replies.complete("answer") == ("1", "1")
    steered.assert_not_called()


async def test_queued_words_survive_hanging_up(console):
    dialogue = new_dialogue(console, CHAT, True)
    await dialogue.submit(Handoff("long work", "1"))
    console.steer_runs.clear()  # the agent is not ready for more input
    dialogue.note(["2"], "user", "use the red one")
    await dialogue.submit(spoken("use the red one", "2", "2"))
    await dialogue.close()
    assert rows(console).count(("user", "use the red one")) == 1
    assert said(dialogue) == ["use the red one"]


async def test_a_refused_follow_up_is_shown_and_not_retried(
    console,
    monkeypatch,
):
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(Handoff("long work", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    refuse = AsyncMock(side_effect=ValueError("unsupported_content"))
    monkeypatch.setattr(SteerControl, "accept", refuse)
    dialogue.note(["2"], "user", "no")
    assert "couldn't verify" in await dialogue.submit(spoken("no", "2", "2"))
    assert await dialogue.poll() is None
    refuse.assert_awaited_once()
    assert rows(console).count(("user", "no")) == 1
    assert said(dialogue) == ["no"]
    # The delegation that the run did take is still the one it answers.
    console.model.release.set()
    await settle(dialogue)
    assert list(dialogue.answers) == [("1", "answer 1", "1")]
    await dialogue.close()
    assert rows(console).count(("user", "no")) == 1


@pytest.mark.parametrize("hang_up", [False, True])
@pytest.mark.parametrize("stored", [False, True])
async def test_the_receipt_decides_an_unknown_follow_up(
    console,
    monkeypatch,
    stored,
    hang_up,
):
    accept, calls = SteerControl.accept, []

    async def lose_the_answer(self, ident, *args, **kwargs):
        calls.append(ident)
        if stored:
            await accept(self, ident, *args, **kwargs)
        raise OSError("lost")

    monkeypatch.setattr(SteerControl, "accept", lose_the_answer)
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(Handoff("long work", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    dialogue.note(["2"], "user", "no")
    assert "couldn't verify" in await dialogue.submit(spoken("no", "2", "2"))
    turn = dialogue.turn
    if hang_up:
        await dialogue.close()
    console.model.release.set()
    while CHAT.chat_id in await console.task_tracker.list_active_tasks():
        await asyncio.sleep(0.01)
    if not hang_up:
        await wait_for_turn(turn)
        notice = await dialogue.poll()
        assert (notice is None) == stored
        assert dialogue.answers[-1][0] == ("2" if stored else "1")
        assert not dialogue.steered
    assert len(calls) == 1
    assert rows(console).count(("user", "no")) == 1
    # What the run has read is not background of the next input as well.
    assert said(dialogue) == ([] if stored else ["no"])


@pytest.mark.parametrize("known", [True, False])
async def test_unreadable_receipts_never_store_a_follow_up_again(
    console,
    monkeypatch,
    known,
):
    accept = SteerControl.accept

    async def lose_the_answer(self, *args, **kwargs):
        await accept(self, *args, **kwargs)
        raise OSError("lost")

    if not known:
        monkeypatch.setattr(SteerControl, "accept", lose_the_answer)
    # Until the tool returns, the run cannot have read the follow-up.
    console.model.uses_tool = True
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(Handoff("long work", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    dialogue.note(["2"], "user", "no")
    await dialogue.submit(spoken("no", "2", "2"))
    dialogue._receipts = AsyncMock(side_effect=OSError("locked"))
    await dialogue.close()
    assert rows(console).count(("user", "no")) == 1
    # Without an answer it may be lost, so the next input still carries it.
    assert said(dialogue) == ([] if known else ["no"])
    console.model.release.set()
    while CHAT.chat_id in await console.task_tracker.list_active_tasks():
        await asyncio.sleep(0.01)
    assert rows(console).count(("user", "no")) == 1


async def test_a_finished_turn_waits_for_its_receipts(console):
    console.model.uses_tool = True
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(Handoff("long work", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    dialogue.note(["2"], "user", "no")
    await dialogue.submit(spoken("no", "2", "2"))
    turn, read = dialogue.turn, dialogue._receipts
    await console.task_tracker.request_stop(CHAT.chat_id)
    await wait_for_turn(turn)
    dialogue._receipts = AsyncMock(side_effect=OSError("locked"))
    assert await dialogue.poll() is None and dialogue.turn is turn
    # A new request waits too. It must not reach some other running turn.
    control = steerable(show=AsyncMock(return_value=False))
    console.steer_runs[dialogue._key] = control
    assert await dialogue.submit(spoken("next", "3", "3")) is None
    control.accept.assert_not_awaited()
    console.steer_runs.clear()
    dialogue._receipts = read
    assert "couldn't verify" in await dialogue.poll()
    assert rows(console).count(("user", "no")) == 1
    assert rows(console).count(("user", "next")) == 1
    assert said(dialogue) == ["no"]


async def test_hanging_up_gives_a_failed_follow_up_back(console):
    console.model.uses_tool = True
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(Handoff("long work", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    dialogue.note(["2"], "user", "no")
    await dialogue.submit(spoken("no", "2", "2"))
    turn = dialogue.turn
    await console.task_tracker.request_stop(CHAT.chat_id)
    await wait_for_turn(turn)
    await dialogue.close()
    assert rows(console).count(("user", "no")) == 1
    assert said(dialogue) == ["no"]


@pytest.mark.parametrize("hang_up", [False, True])
async def test_failed_follow_ups_come_back_in_the_order_they_were_said(
    console,
    hang_up,
):
    console.model.uses_tool = True
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(Handoff("long work", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    for text in ("A", "B"):
        dialogue.note([text], "user", text)
        await dialogue.submit(spoken(text, text, text))
    dialogue.note(["3"], "user", "newer")
    assert said(dialogue) == ["newer"]
    turn = dialogue.turn
    await console.task_tracker.request_stop(CHAT.chat_id)
    await wait_for_turn(turn)
    if hang_up:
        await dialogue.close()
    else:
        assert "couldn't verify" in await dialogue.poll()
    assert said(dialogue) == ["A", "B", "newer"]


# Runs that the user did not start here. A request never gets into one.


OTHERS = {
    # Its job shares the chat, and has tool_safety off.
    "a cron job": ({"source": "cron"}, {}),
    "a background task": ({"_background_task_id": "task"}, {}),
    # Typed, but the run belongs to the workspace from before a reload.
    "another workspace": ({}, {"owner": object(), "chat_input": True}),
}


async def other_run(console, kind="a cron job"):
    """Start such a run, which asks nobody, and return its control."""
    context, fields = OTHERS[kind]
    request = typed("other work")
    request.request_context = {**context, "approval_level": "OFF"}
    channel = await console.channel_manager.get_channel("console")
    queue, _ = await console.task_tracker.attach_or_start(
        CHAT.chat_id,
        request,
        channel.stream_one,
        **{"owner": console, **fields},
    )
    await console.task_tracker.detach_subscriber(CHAT.chat_id, queue)
    await asyncio.wait_for(console.model.started.wait(), 5)
    (control,) = console.steer_runs.values()
    return control


@pytest.mark.parametrize("kind", OTHERS)
async def test_a_request_never_gets_into_a_run_that_is_not_the_users(
    console,
    kind,
):
    control = await other_run(console, kind)
    assert not control.unavailable  # it would take an input
    dialogue = new_dialogue(console, CHAT, False)
    dialogue.approval_level = "STRICT"
    dialogue.note(["1"], "user", "delete the report")
    item = spoken("delete the report", "1", "1")
    assert await dialogue.submit(item) is None
    assert await dialogue.poll() is None
    assert dialogue.turn.waiting == [item] and not control.pending
    assert not console.transcript_store.list_steers(**CHAT.identity)
    console.model.release.set()
    await settle(dialogue)
    # It got a run of its own, with the level that the call asked for.
    other, own = (request.request_context for request in console.requests)
    assert other["approval_level"] == "OFF"
    assert own["source"] == "realtime_voice"
    assert own["approval_level"] == "STRICT"
    first, second = console.model.inputs
    assert "delete the report" not in first
    assert "<input>user: delete the report</input>" in second
    # Nothing of the other run is an answer for the call.
    assert list(dialogue.answers) == [("1", "answer 2", "1")]
    assert not console.transcript_store.list_steers(**CHAT.identity)
    assert rows(console).count(("user", "delete the report")) == 1
    assert not said(dialogue)


@pytest.mark.parametrize(
    "outcome",
    ["completed", "failed", "cancelled", "no terminal"],
)
async def test_requests_that_waited_start_in_order_however_the_run_ended(
    console,
    outcome,
):
    tracker, release = console.task_tracker, asyncio.Event()

    async def other(_):
        await release.wait()
        if outcome == "failed":
            raise OSError("broken")
        if outcome == "completed":
            yield 'data: {"object": "response", "status": "completed"}\n\n'

    await tracker.attach_or_start(CHAT.chat_id, None, other, owner=console)
    dialogue = new_dialogue(console, CHAT, False)
    dialogue.wants_events = True
    first, second = spoken("A", "a", "A"), spoken("B", "b", "B")
    for item in (first, second):
        dialogue.note(item.sources, "user", item.text)
        assert await dialogue.submit(item) is None
    waiting = dialogue.turn
    assert waiting.waiting == [first, second]
    if outcome == "cancelled":
        assert await tracker.request_stop(CHAT.chat_id)
    else:
        release.set()
    await wait_for_turn(waiting)
    console.model.release.set()
    await settle(dialogue)  # and no notice: that run took none of them
    # Each has its own row already, so each gets a turn of its own.
    one, two = console.model.inputs
    assert "<input>user: A</input>" in one and "user: B" not in one
    assert "<input>user: B</input>" in two
    assert rows(console) == [
        ("user", "A"),
        ("user", "B"),
        ("assistant", "answer 1"),
        ("assistant", "answer 2"),
    ]
    assert not said(dialogue)
    # The call learns of its own two runs, and nothing of the other one.
    events = [e for e in dialogue.run_events if e["event"] != "started"]
    assert [(e["event"], e.get("reply"), e.get("text")) for e in events] == [
        ("delegation", "a", None),
        ("completed", None, "answer 1"),
        ("ended", None, None),
        ("delegation", "b", None),
        ("completed", None, "answer 2"),
        ("ended", None, None),
    ]
    assert waiting.key not in {event["run"] for event in events}


async def test_hanging_up_while_a_request_waits_leaves_that_run_alone(
    console,
):
    await other_run(console)
    dialogue = new_dialogue(console, CHAT, False)
    dialogue.note(["1"], "user", "delete the report")
    await dialogue.submit(spoken("delete the report", "1", "1"))
    waiting = dialogue.turn
    await dialogue.close()
    task = console.task_tracker._runs[CHAT.chat_id].task
    assert waiting.done and not task.done() and not task.cancelling()
    console.model.release.set()
    await idle(console)
    # It ended as it would have without the call.
    assert rows(console)[-1] == ("assistant", "answer 1")
    assert len(console.requests) == 1
    # The request is not lost: the next input carries its words.
    assert rows(console).count(("user", "delete the report")) == 1
    assert said(dialogue) == ["delete the report"]


async def test_what_is_typed_to_another_run_is_not_reported_to_the_call(
    console,
):
    control = await other_run(console)
    dialogue = new_dialogue(console, CHAT, False)
    dialogue.wants_events = True
    await dialogue.submit(spoken("delete the report", "1", "1"))
    await control.accept("typed", GO_ON)
    assert control.pending and not dialogue.run_events
    console.model.release.set()
    await settle(dialogue)
    events = [event["event"] for event in dialogue.run_events]
    assert "typed" not in events and events.count("ended") == 1


@pytest.mark.parametrize("replaced", ["before the check", "at admission"])
async def test_a_follow_up_waits_while_the_session_names_another_run(
    console,
    replaced,
):
    """Such as one that the tracker does not know, like a heartbeat."""
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(Handoff("long work", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    key, current = dialogue._key, dialogue._current
    control = console.steer_runs[key]
    # It was not made in the task of the run that the call follows.
    other = steerable(envelope=None, run_task=asyncio.current_task())

    async def late():
        console.steer_runs[key] = other  # during the last wait before it
        return await current()

    if replaced == "at admission":
        dialogue._current = late
    else:
        console.steer_runs[key] = other
    dialogue.note(["2"], "user", "no")
    item = spoken("no", "2", "2")
    assert await dialogue.submit(item) is None
    assert await dialogue.poll() is None  # and a tick changes nothing
    assert console.steer_runs[key] is other
    assert dialogue.turn.waiting == [item] and not dialogue._unknown
    other.accept.assert_not_awaited()
    assert not console.transcript_store.list_steers(**CHAT.identity)
    console.steer_runs[key], dialogue._current = control, current
    assert await dialogue.poll() is None
    assert not dialogue.turn.waiting
    console.model.release.set()
    await settle(dialogue)
    # Neither lost nor there twice.
    (receipt,) = console.transcript_store.list_steers(**CHAT.identity)
    assert (receipt["client_message_id"], receipt["status"]) == (
        item.id,
        "applied",
    )
    assert rows(console).count(("user", "no")) == 1
    assert list(dialogue.answers) == [("2", "answer 2", "1")]


# Speech that the chat may already show


async def test_speech_during_a_run_is_shown_at_once_and_only_once(console):
    dialogue = new_dialogue(console, CHAT, False)
    call = new_call(dialogue)
    await dialogue.submit(Handoff("long work", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    text = "already in transcript"
    heard = {"type": "input.final", "turn": "2", "text": text}
    await call.event({**heard, "generation": 0})
    assert rows(console) == [("user", "long work"), ("user", text)]
    assert len(console.model.inputs) == 1  # a transcript is no request
    entry = {"role": "user", "text": text, "sources": ["2"]}
    await call.event(
        {
            "type": "handoff",
            "event_id": "e",
            "reply": "2",
            "generation": 0,
            "missing": False,
            "entries": [entry],
        },
    )
    console.model.release.set()
    await settle(dialogue)
    assert f"<input>user: {text}</input>" in console.model.inputs[1]
    await call.close()
    assert rows(console).count(("user", text)) == 1


@pytest.mark.parametrize("running", [False, True])
async def test_the_receipt_for_typed_text_follows_the_real_record(
    console,
    running,
):
    dialogue = new_dialogue(console, CHAT, False)
    call = new_call(dialogue)
    if running:
        await dialogue.submit(Handoff("long work", "1"))
        await asyncio.wait_for(console.model.started.wait(), 5)
    stored = []

    async def send(message):
        if message["type"] == "input.final":
            stored.append((message["typed"], rows(console)[-1]))

    call.socket.send_json.side_effect = send
    heard = {"type": "input.final", "turn": "2", "text": "drive F"}
    await call.event({**heard, "generation": 0, "typed": True})
    assert stored == [(True, ("user", "drive F"))]
    await call.close()


async def test_a_stored_utterance_waits_for_a_turn_of_its_own(console):
    dialogue = new_dialogue(console, CHAT, False)
    item = spoken("disk space", "r", "1")
    dialogue.say(item.speech)
    await dialogue.store()
    channel = await console.channel_manager.get_channel("console")
    queue, _ = await console.task_tracker.attach_or_start(
        CHAT.chat_id,
        typed("typed work"),
        channel.stream_one,
        owner=console,
        chat_input=True,
    )
    await asyncio.wait_for(console.model.started.wait(), 5)
    await dialogue.submit(item)
    await dialogue.poll()
    assert not console.transcript_store.list_steers(**CHAT.identity)
    console.model.release.set()
    await settle(dialogue)
    assert "<input>user: disk space</input>" in console.model.inputs[1]
    assert list(dialogue.answers) == [("r", "answer 2", "r")]
    assert rows(console) == [
        ("user", "disk space"),
        ("user", "typed work"),
        ("assistant", "answer 1"),
        ("assistant", "answer 2"),
    ]
    await console.task_tracker.detach_subscriber(CHAT.chat_id, queue)


async def test_an_applied_follow_up_that_lost_its_event_is_done(
    console,
    monkeypatch,
):
    observe = ChatTurn._observe

    def miss(self, event):
        if event.get("role") != "user":
            observe(self, event)

    monkeypatch.setattr(ChatTurn, "_observe", miss)
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(Handoff("long work", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    dialogue.note(["2"], "user", "no")
    await dialogue.submit(spoken("no", "2", "2"))
    console.model.release.set()
    await settle(dialogue)
    assert rows(console).count(("user", "no")) == 1
    assert not said(dialogue)
    # It was accepted, which is enough to get the answer.
    assert list(dialogue.answers) == [("2", "answer 2", "1")]
    assert not dialogue.steered


async def test_an_accepted_follow_up_the_run_never_read_is_background(
    console,
):
    console.model.uses_tool = True
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(Handoff("long work", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    dialogue.note(["1"], "user", "earlier")
    dialogue.note(["2"], "user", "no")
    item = spoken("no", "2", "2")
    await dialogue.submit(item)
    assert not said(dialogue)
    turn = dialogue.turn
    await console.task_tracker.request_stop(CHAT.chat_id)
    await wait_for_turn(turn)
    assert "couldn't verify" in await dialogue.poll()
    (receipt,) = console.transcript_store.list_steers(**CHAT.identity)
    assert receipt["status"] == "failed"
    # Its row was there before, and Console shows no receipt beside it.
    assert receipt["user_message_id"] == item.speech.id
    assert rows(console).count(("user", "no")) == 1
    assert said(dialogue) == ["earlier", "no"]
    item = spoken("go on", "3", "3")
    await dialogue.submit(item)
    assert '"no"' in item.model_text() and not said(dialogue)


async def test_hanging_up_while_a_follow_up_is_accepted(console, monkeypatch):
    accept = SteerControl.accept
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(self, *args, **kwargs):
        started.set()
        await release.wait()
        return await accept(self, *args, **kwargs)

    monkeypatch.setattr(SteerControl, "accept", slow)
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(Handoff("long work", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    dialogue.note(["2"], "user", "no")
    task = asyncio.create_task(dialogue.submit(spoken("no", "2", "2")))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await dialogue.close()
    console.model.release.set()
    while CHAT.chat_id in await console.task_tracker.list_active_tasks():
        await asyncio.sleep(0.01)
    assert rows(console).count(("user", "no")) == 1
    assert not said(dialogue)


async def test_a_failed_record_is_tried_again(console, monkeypatch):
    save, calls = Conversation.save, []

    async def flaky(self, ws, records, key=""):
        calls.append(key)
        if len(calls) == 1:
            raise OSError("disk full")
        return await save(self, ws, records, key)

    monkeypatch.setattr(Conversation, "save", flaky)
    dialogue = new_dialogue(console, CHAT, False)
    line = Handoff("no", "1").speech
    dialogue.say(line)
    await dialogue.store()
    assert not rows(console)
    await dialogue.poll()
    await dialogue.close()
    assert calls == [line.key] * 2 and rows(console) == [("user", "no")]


# Order. The chat shows speech in the order in which it was said.


class Speaker:
    """A call on the real console, fed with a worker's events."""

    def __init__(self, console):
        self.console = console
        state = PLUGIN.CallState()
        self.dialogue = VoiceDialogue(console, CHAT, False, state.replies)
        self.call = VoiceCall(
            AsyncMock(),
            AsyncMock(),
            self.dialogue,
            AsyncMock(),
            state,
        )
        self.entries = []
        self.shown = {}  # the last caption of each segment, None if in parts

    async def say(self, *words, handoff=False):
        for text in words:
            await self.call.event(
                {
                    "type": "input.final",
                    "turn": text,
                    "text": text,
                    "generation": 0,
                },
            )
            entry = {"role": "user", "text": text, "sources": [text]}
            self.entries.append(entry)
        if handoff:
            entries, self.entries = self.entries, []
            await self.call.event(
                {
                    "type": "handoff",
                    "event_id": "event-" + words[-1],
                    "reply": "reply-" + words[-1],
                    "generation": 0,
                    "missing": False,
                    "entries": entries,
                },
            )

    async def reply(self, text):
        entry = {"role": "assistant", "text": text, "sources": [text]}
        self.entries.append(entry)
        await self.call.event({"type": "output.start", "id": text})
        await self.end(text, text)

    async def caption(self, ident, text, parts=None):
        self.shown[ident] = None if parts else text
        await self.call.event(
            {
                "type": "output.transcript",
                "id": ident,
                "text": text,
                "sources": [ident],
                "parts": parts or [[ident, text]],
            },
        )

    async def start(self, ident):
        """Start a segment, and send the browser some of its audio."""
        await self.call.event({"type": "output.start", "id": ident})
        sound = {"type": "output.audio", "id": ident, "pcm": "AAAA"}
        await self.call.event(sound)

    async def talk(self, ident, text):
        """Start a segment, and leave it playing."""
        self.entries.append(
            {"role": "assistant", "text": text, "sources": [ident]},
        )
        await self.start(ident)
        if text:
            await self.caption(ident, text)

    async def end(self, ident, text, played="all"):
        if self.shown.get(ident, "") not in (None, text):
            await self.caption(ident, text)
        await self.call.event(
            {
                "type": "output.end",
                "id": ident,
                "text": text,
                "interrupted": False,
            },
        )
        await self.call.control(
            {"type": "output.done", "id": ident, "played": played},
        )

    async def tick(self):
        """What the call does on a report, and at least once a second."""
        await self.dialogue.poll()

    async def finish(self):
        self.console.model.release.set()
        tracker = self.console.task_tracker
        while CHAT.chat_id in await tracker.list_active_tasks():
            await asyncio.sleep(0.01)
        turn = self.dialogue.turn
        if turn:
            await wait_for_turn(turn)
            await self.dialogue.poll()

    def words(self, role="user"):
        return [text for who, text in rows(self.console) if who == role]


@pytest.fixture
def speaker(console):
    return Speaker(console)


@pytest.mark.parametrize("queued", [False, True])
@pytest.mark.parametrize("typed_first", [False, True])
async def test_speech_between_follow_ups_keeps_its_place(
    speaker,
    monkeypatch,
    typed_first,
    queued,
):
    console, dialogue = speaker.console, speaker.dialogue
    console.model.uses_tool = True
    if typed_first:
        channel = await console.channel_manager.get_channel("console")
        queue, _ = await console.task_tracker.attach_or_start(
            CHAT.chat_id,
            typed("w1"),
            channel.stream_one,
            owner=console,
            chat_input=True,
        )
        await console.task_tracker.detach_subscriber(CHAT.chat_id, queue)
    else:
        await speaker.say("w0", "w1", handoff=True)
    await asyncio.wait_for(console.model.started.wait(), 5)
    approval = monkeypatch.context()
    if queued:  # the run cannot take input yet, as during an approval
        blocked = property(lambda _: "blocking_interaction")
        patch = approval.__enter__()
        patch.setattr(SteerControl, "unavailable", blocked)
    await speaker.say("w2")
    await speaker.reply("spoken answer")
    await speaker.tick()
    await speaker.say("w3", handoff=True)
    await speaker.say("w4", "w5")
    await speaker.tick()  # w3 has not been applied yet
    await speaker.say("w6", handoff=True)
    await speaker.say("w7")
    await speaker.tick()
    # Nothing waits for the run: every word is in the chat already.
    first = [] if typed_first else ["w0"]
    assert speaker.words() == first + [f"w{i}" for i in range(1, 8)]
    if queued:
        approval.__exit__(None, None, None)
    await speaker.tick()
    await speaker.finish()
    await speaker.tick()

    assert speaker.words() == first + [f"w{i}" for i in range(1, 8)]
    # The reply of the voice model stays below the words that it answered.
    shown = rows(console)
    at = shown.index(("assistant", "spoken answer"))
    assert shown[at - 1] == ("user", "w2") and shown[at + 1] == ("user", "w3")
    assert len(console.requests) == 1 and dialogue.answers
    # Two follow-ups were steered, and the model read each of them once. The
    # rows for the chat are not a second input.
    receipts = console.transcript_store.list_steers(**CHAT.identity)
    assert [r["status"] for r in receipts] == ["applied"] * 2
    read = console.model.inputs[-1]
    assert read.count("<realtime_delegation>") == (2 if typed_first else 3)
    blocks = read.split("\n---\n")
    assert not {"w2", "w4", "w5", "w7"} & set(blocks)
    # Without a source, the input is the transcript itself.
    assert "<input>user: w4\nuser: w5\nuser: w6</input>" in read
    assert read.count("user: w4\nuser: w5\nuser: w6") == 2
    await speaker.call.close()
    assert speaker.words() == first + [f"w{i}" for i in range(1, 8)]


async def test_speech_above_a_stopped_follow_up_is_kept_once(speaker):
    console = speaker.console
    console.model.uses_tool = True
    await speaker.say("w1", handoff=True)
    await asyncio.wait_for(console.model.started.wait(), 5)
    await speaker.say("w2", "w3", handoff=True)
    turn = speaker.dialogue.turn
    await console.task_tracker.request_stop(CHAT.chat_id)
    await wait_for_turn(turn)
    await speaker.tick()
    (receipt,) = console.transcript_store.list_steers(**CHAT.identity)
    assert receipt["status"] == "failed"
    assert speaker.words() == ["w1", "w2", "w3"]
    await speaker.say("w4", handoff=True)
    await speaker.finish()
    await speaker.call.close()
    assert speaker.words() == ["w1", "w2", "w3", "w4"]


@pytest.mark.parametrize("accepted", [True, False])
async def test_hanging_up_keeps_the_order(speaker, accepted):
    console = speaker.console
    await speaker.say("w1", handoff=True)
    await asyncio.wait_for(console.model.started.wait(), 5)
    if not accepted:
        console.steer_runs.clear()
    await speaker.say("w2", "w3", handoff=True)
    await speaker.say("w4")
    await speaker.call.close()
    await speaker.finish()
    assert speaker.words() == ["w1", "w2", "w3", "w4"]


@pytest.mark.parametrize("ending", ["poll", "hang up", "hang up late"])
@pytest.mark.parametrize("times", [1, 99])
@pytest.mark.parametrize("broken", ["user1", "spoken"])
async def test_a_failed_row_never_holds_the_request_back(
    speaker,
    monkeypatch,
    broken,
    times,
    ending,
):
    """Rows for the chat fail on their own, and never by half."""
    console, store = speaker.console, speaker.console.transcript_store
    write, failures = store.upsert_message, []
    console.model.uses_tool = True

    def flaky(**fields):
        in_run = not fields["turn_id"].startswith("voice:")
        text = getattr(fields["message"].content[0], "text", None)
        if in_run and text == broken and len(failures) < times:
            failures.append(text)
            raise OSError("disk")
        return write(**fields)

    monkeypatch.setattr(store, "upsert_message", flaky)
    await speaker.say("first", handoff=True)
    await asyncio.wait_for(console.model.started.wait(), 5)
    await speaker.say("user1")
    await speaker.reply("spoken")
    await speaker.say("user2", handoff=True)
    turn = speaker.dialogue.turn
    if ending == "hang up":
        await speaker.call.close()
    console.model.release.set()
    if ending == "hang up late":  # the run is over, but no tick saw it
        await wait_for_turn(turn)
    else:
        await speaker.finish()
    await speaker.call.close()

    assert failures
    (receipt,) = store.list_steers(**CHAT.identity)
    assert receipt["status"] == "applied"
    assert len(console.model.inputs) == 2 and len(console.requests) == 1
    assert console.model.tool_runs == 1
    first = [("user", "first")]
    said_before = [("user", "user1"), ("assistant", "spoken")]
    last = [("user", "user2"), ("assistant", "answer 2")]
    if times == 1:  # tried again in the run, in its own place
        assert rows(console) == first + said_before + last
    else:  # the run could not take it, so it has a turn of its own
        assert said_before[broken == "spoken"] in rows(console)[-2:]
        kept = [row for row in rows(console) if row not in said_before]
        assert kept == first + last
        assert all(rows(console).count(row) == 1 for row in said_before)
    assert not said(speaker.dialogue)


async def test_a_failed_row_does_not_leave_a_refused_receipt_open(
    speaker,
    monkeypatch,
):
    console, store = speaker.console, speaker.console.transcript_store
    console.model.uses_tool = True
    write = store.upsert_message

    def flaky(**fields):
        in_run = not fields["turn_id"].startswith("voice:")
        text = getattr(fields["message"].content[0], "text", None)
        if in_run and text == "spoken":
            raise OSError("disk")
        return write(**fields)

    monkeypatch.setattr(store, "upsert_message", flaky)
    await speaker.say("first", handoff=True)
    await asyncio.wait_for(console.model.started.wait(), 5)
    await speaker.say("user1")
    await speaker.reply("spoken")
    await speaker.say("user2", handoff=True)
    turn = speaker.dialogue.turn
    await console.task_tracker.request_stop(CHAT.chat_id)
    await wait_for_turn(turn)
    await speaker.call.close()
    (receipt,) = store.list_steers(**CHAT.identity)
    assert receipt["status"] == "failed"
    assert rows(console)[-2:] == [("user", "user1"), ("assistant", "spoken")]
    # The row of user2 had to wait. Console shows its receipt instead.
    assert speaker.words() == ["first", "user1"]


async def test_speech_the_run_could_not_store_is_kept(speaker, monkeypatch):
    save, failed = Conversation.save, []

    async def flaky(self, ws, records, key=""):
        if not failed:
            failed.append(key)
            raise OSError("locked")
        return await save(self, ws, records, key)

    monkeypatch.setattr(Conversation, "save", flaky)
    await speaker.say("w1", "w2", handoff=True)
    await speaker.finish()
    await speaker.tick()
    await speaker.call.close()
    assert failed and sorted(speaker.words()) == ["w1", "w2"]


async def test_speech_above_a_request_that_never_started_is_kept(speaker):
    tracker = speaker.console.task_tracker
    async with tracker.prevent_new_runs([CHAT.chat_id]):  # being deleted
        await speaker.say("w1", "w2", handoff=True)
    assert not speaker.console.requests
    await speaker.call.close()
    assert speaker.words() == ["w1", "w2"]


def end_chat(console, how):
    """Clear or archive the chat that the call was opened for."""
    if how == "cleared":
        console.transcript_store.write_runtime_state(
            **CHAT.identity,
            state={},
            reset_context=True,
        )
    else:
        console.chat_manager.get_chat.return_value.archived = True


@pytest.mark.parametrize("how", ["cleared", "archived"])
async def test_a_request_starts_no_run_in_a_chat_that_ended(speaker, how):
    """Its grant was checked, and the run is not registered yet."""
    console = speaker.console
    get_channel = console.channel_manager.get_channel

    async def late(name):
        end_chat(console, how)
        return await get_channel(name)

    console.channel_manager.get_channel = late
    await speaker.say("w1", handoff=True)
    assert not console.requests and not console.model.inputs
    ((kind, _, text),) = answered(speaker.call)
    assert kind == "question" and "Nothing new was submitted" in text


@pytest.mark.parametrize("how", ["cleared", "archived"])
async def test_a_queued_follow_up_is_not_admitted_once_the_chat_ended(
    console,
    monkeypatch,
    how,
):
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(Handoff("long work", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    with monkeypatch.context() as approval:  # the run cannot take input yet
        blocked = property(lambda _: "blocking_interaction")
        approval.setattr(SteerControl, "unavailable", blocked)
        assert await dialogue.submit(spoken("no", "2", "2")) is None
    end_chat(console, how)
    assert "couldn't verify" in await dialogue.poll()
    assert not dialogue.turn.waiting
    assert not console.transcript_store.list_steers(**CHAT.identity)
    console.model.release.set()
    await settle(dialogue)
    assert len(console.model.inputs) == 1  # the model never read it


async def test_a_follow_up_whose_admission_check_failed_is_tried_again(
    console,
    monkeypatch,
):
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(Handoff("long work", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    with monkeypatch.context() as approval:  # the run cannot take input yet
        blocked = property(lambda _: "blocking_interaction")
        approval.setattr(SteerControl, "unavailable", blocked)
        assert await dialogue.submit(spoken("no", "2", "2")) is None
    (item,) = dialogue.turn.waiting
    dialogue._current = AsyncMock(side_effect=[OSError("storage"), True])
    assert await dialogue.poll() is None
    # Nothing was stored, so it is neither refused nor "maybe stored".
    assert dialogue.turn.waiting == [item] and not dialogue._unknown
    assert not console.transcript_store.list_steers(**CHAT.identity)
    assert await dialogue.poll() is None
    assert not dialogue.turn.waiting and not dialogue._unknown
    (receipt,) = console.transcript_store.list_steers(**CHAT.identity)
    assert receipt["client_message_id"] == item.id
    console.model.release.set()
    await settle(dialogue)
    assert "no" in console.model.inputs[-1]


# Speech that is still playing when the next request is handed over


def replies(ws):
    """What the chat shows of the voice model, and whether it was cut off."""
    page = ws.transcript_store.get_page(**CHAT.identity, limit=100)
    return [
        (m.content[0].text, m.metadata["qwenpaw_voice"]["interrupted"])
        for m in (page.messages if page else ())
        if "qwenpaw_voice" in m.metadata and m.role == "assistant"
    ]


OUTCOMES = {
    "all": [("X1 X2", False)],
    "part": [("X1 X2", True)],
    "none": [],
    "hang up": [("X1", True)],
    "secret": [],
}


@pytest.mark.parametrize("outcome", OUTCOMES)
@pytest.mark.parametrize("prefix", ["X1", ""])
@pytest.mark.parametrize("when", ["accepted", "applied", "ended"])
@pytest.mark.parametrize("steer", [True, False])
async def test_a_handoff_does_not_cut_off_speech_that_still_plays(
    speaker,
    steer,
    when,
    prefix,
    outcome,
):
    console, model = speaker.console, speaker.console.model
    # Only a tool keeps an accepted follow-up from being applied at once.
    model.uses_tool = steer and when == "accepted"
    if steer:
        await speaker.say("first", handoff=True)
        await asyncio.wait_for(model.started.wait(), 5)
    await speaker.say("U1")
    await speaker.talk("x", prefix)
    await speaker.say("U2", handoff=True)
    if when == "applied":
        model.release.set()
        while ("user", "U2") not in rows(console):
            await asyncio.sleep(0.01)
    elif when == "ended":
        await speaker.finish()
    assert not replies(console)  # nobody knows yet how it ends
    if outcome == "hang up":
        await speaker.call.close()
    elif outcome == "secret":
        await speaker.end("x", "X1 password=hunter2hunter2")
    else:
        await speaker.end("x", "X1 X2", outcome)
    await speaker.finish()
    await speaker.tick()
    await speaker.call.close()

    expected = OUTCOMES[outcome]
    if outcome == "hang up" and not prefix:
        expected = []
    assert replies(console) == expected
    shown = [("user", "U1"), *(("assistant", text) for text, _ in expected)]
    if steer:
        shown = [("user", "first"), *shown]
    answer = f"answer {1 + steer}"
    assert rows(console) == [*shown, ("user", "U2"), ("assistant", answer)]
    # The request did not wait for it, and its input is what it was.
    assert len(console.requests) == 1 and len(model.inputs) == 1 + steer
    assert "X2" not in model.inputs[-1]


async def test_segments_that_still_play_keep_their_own_places(speaker):
    console = speaker.console
    await speaker.say("U1")
    await speaker.reply("one")
    for ident in ("two", "three", "four"):
        await speaker.talk(ident, ident)
    await speaker.say("U2", handoff=True)
    await speaker.end("four", "four!")
    await speaker.end("two", "two!", "none")
    await speaker.finish()
    await speaker.end("three", "three!", "part")
    assert replies(console) == [
        ("one", False),
        ("three!", True),
        ("four!", False),
    ]
    assert speaker.words() == ["U1", "U2"]


async def test_speech_ends_while_its_request_waits_or_is_stopped(
    speaker,
    monkeypatch,
):
    console = speaker.console
    console.model.uses_tool = True
    await speaker.say("first", handoff=True)
    await asyncio.wait_for(console.model.started.wait(), 5)
    runs = dict(console.steer_runs)
    with monkeypatch.context() as approval:
        blocked = property(lambda _: "blocking_interaction")
        approval.setattr(SteerControl, "unavailable", blocked)
        await speaker.say("U1")
        await speaker.talk("x", "X1")
        await speaker.say("U2", handoff=True)
        await speaker.end("x", "X1 X2")
    await speaker.say("U3")
    await speaker.talk("y", "Y1")
    await speaker.say("U4", handoff=True)
    turn = speaker.dialogue.turn
    await console.task_tracker.request_stop(CHAT.chat_id)
    await wait_for_turn(turn)
    # The runtime, which this fixture has not, settles a stopped turn.
    (control,) = runs.values()
    await control.recorder.finish("cancelled")
    await speaker.end("y", "Y1 Y2")
    await speaker.tick()
    await speaker.call.close()
    assert replies(console) == [("X1 X2", False), ("Y1 Y2", False)]
    assert speaker.words() == ["first", "U1", "U2", "U3", "U4"]


@pytest.mark.parametrize("steer", [True, False])
async def test_speech_that_ends_during_the_write_is_kept(
    speaker,
    monkeypatch,
    steer,
):
    """The rows above the request are being stored at that very moment."""
    console, store = speaker.console, speaker.console.transcript_store
    loop = asyncio.get_running_loop()
    started, release = asyncio.Event(), threading.Event()
    name = "record_rows" if steer else "commit_turn"
    write = getattr(store, name)

    def slow(**fields):
        if not started.is_set():
            loop.call_soon_threadsafe(started.set)
            release.wait(5)
        return write(**fields)

    if steer:
        await speaker.say("first", handoff=True)
        await asyncio.wait_for(console.model.started.wait(), 5)
    monkeypatch.setattr(store, name, slow)
    await speaker.say("U1")
    await speaker.talk("x", "X1")
    await speaker.say("U2", handoff=True)
    console.model.release.set()
    await asyncio.wait_for(started.wait(), 5)
    done = asyncio.create_task(speaker.end("x", "X1 X2"))
    await asyncio.sleep(0.05)
    release.set()
    await asyncio.wait_for(done, 5)
    await speaker.finish()
    await speaker.call.close()
    assert replies(console) == [("X1 X2", False)]


@pytest.mark.parametrize("steer", [True, False])
async def test_a_late_row_that_fails_is_tried_again(
    speaker,
    monkeypatch,
    steer,
):
    console, store = speaker.console, speaker.console.transcript_store
    if steer:
        await speaker.say("first", handoff=True)
        await asyncio.wait_for(console.model.started.wait(), 5)
    await speaker.say("U1")
    await speaker.talk("x", "X1")
    await speaker.say("U2", handoff=True)
    await speaker.finish()
    with monkeypatch.context() as broken:
        for name in ("record_rows", "commit_turn"):
            broken.setattr(store, name, Mock(side_effect=OSError("disk")))
        await speaker.end("x", "X1 X2")
        assert not replies(console)
    await speaker.call.refresh()
    await speaker.call.refresh()
    assert replies(console) == [("X1 X2", False)]


async def test_a_late_row_stays_out_of_a_cleared_or_replaced_turn(speaker):
    console, store = speaker.console, speaker.console.transcript_store
    await speaker.say("first", handoff=True)
    await asyncio.wait_for(console.model.started.wait(), 5)
    await speaker.say("U1")
    await speaker.talk("x", "X1")
    await speaker.talk("y", "Y1")
    await speaker.say("U2", handoff=True)
    await speaker.finish()
    owner = store.find_turn_for_message(
        **CHAT.identity,
        message_id=store.get_page(**CHAT.identity, limit=9).messages[1].id,
    )
    again = {**CHAT.identity, "turn_id": "again"}
    store.start_turn(**again, replaces_turn_id=owner)
    store.finish_turn(**again, status="completed")
    await speaker.end("x", "X1 X2")
    assert rows(console) == [("user", "first")]  # from before the run
    console.chat_manager.get_chat.return_value = None
    await speaker.end("y", "Y1 Y2")
    assert rows(console) == [("user", "first")] and not speaker.dialogue.lines


# Entries of their own. Nothing tells what an utterance or a reply answers.


async def segment(speaker, ident, *parts):
    """Start a segment whose words the worker has assigned to entries."""
    await speaker.start(ident)
    await captions(speaker, ident, *parts)


async def captions(speaker, ident, *parts):
    text = "".join(words for _, words in parts)
    await speaker.caption(ident, text, parts=[list(part) for part in parts])


def entries(ws):
    page = ws.transcript_store.get_page(**CHAT.identity, limit=100)
    return [m for m in page.messages if m.type == "message"]


@pytest.mark.parametrize("phrases", [("p1", "p2"), ("p1", "p1")])
@pytest.mark.parametrize("running", [False, True])
async def test_barge_ins_are_shown_at_once_and_belong_to_nobody(
    speaker,
    running,
    phrases,
):
    """A task is done, the user follows up, and speaks into both segments."""
    console = speaker.console
    await speaker.say("A", handoff=True)
    await asyncio.wait_for(console.model.started.wait(), 5)
    if not running:
        await speaker.finish()
    submitted = len(console.requests), len(console.model.inputs)
    await speaker.say("follow-up")
    await segment(speaker, "s1", (phrases[0], "one "))
    await speaker.say("B")
    assert speaker.words() == ["A", "follow-up", "B"]  # s1 still plays
    await speaker.end("s1", "one")
    await segment(speaker, "s2", (phrases[1], "two"))
    await speaker.say("C")
    assert speaker.words() == ["A", "follow-up", "B", "C"]  # s2 still plays
    await speaker.end("s2", "two")
    await speaker.tick()
    assert submitted == (len(console.requests), len(console.model.inputs))

    spoken_rows = [
        ("user", "follow-up"),
        ("assistant", "one"),
        ("user", "B"),
        ("assistant", "two"),
        ("user", "C"),
    ]
    if phrases[0] == phrases[1]:  # one entry, wherever its audio was split
        spoken_rows[1] = ("assistant", "one two")
        del spoken_rows[3]
    before = [m for m in entries(console) if m.role == "assistant"]
    assert all("after_user_message_id" not in m.metadata for m in before[-1:])
    ids = {m.content[0].text: m.id for m in entries(console)}
    await speaker.call.close()
    await speaker.finish()
    shown = rows(console)
    at = shown.index(("user", "follow-up"))
    assert shown[at : at + len(spoken_rows)] == spoken_rows
    assert all(shown.count(row) == 1 for row in shown)
    after = {m.content[0].text: m.id for m in entries(console)}
    assert ids.items() <= after.items()  # nothing was written anew


@pytest.mark.parametrize("running", [False, True])
@pytest.mark.parametrize("played", ["all", "part", "none"])
async def test_words_after_the_audio_take_the_place_of_their_segment(
    speaker,
    played,
    running,
):
    console, store = speaker.console, speaker.console.transcript_store
    if running:
        await speaker.say("A", handoff=True)
        await asyncio.wait_for(console.model.started.wait(), 5)
    await speaker.call.event({"type": "output.start", "id": "s1"})
    (place,) = speaker.dialogue.lines
    await speaker.say("B")
    await speaker.end("s1", "", played)
    await segment(speaker, "s2", ("p2", "two"))
    await speaker.say("C")
    await speaker.end("s2", "two")
    before = {m.content[0].text: m.id for m in entries(console) if m.content}
    assert not speaker.call.state.playing

    def turn_of(ident):
        return store.find_turn_for_message(**CHAT.identity, message_id=ident)

    for text in ("one", "one!"):  # the second time the phrase is known
        await captions(speaker, "s1", ("p1", text))
        await speaker.tick()
    # A page has only the user's rows of a turn that is still running.
    await speaker.finish()
    expected = [("user", "B"), ("assistant", "two"), ("user", "C")]
    if played == "all":
        expected.insert(0, ("assistant", "one!"))
    shown = [m for m in entries(console) if m.content]
    said = [(m.role, m.content[0].text) for m in shown]
    if running:
        expected = [("user", "A"), *expected, ("assistant", "answer 1")]
    assert said == expected
    after = {m.content[0].text: m.id for m in shown}
    assert before.items() <= after.items()  # nothing was written anew
    if played == "all":
        assert after["one!"] == place.id
        assert (turn_of(place.id) == turn_of(after["B"])) == running
    await speaker.call.close()
    assert rows(console) == expected and not speaker.dialogue.lines


async def test_a_segment_without_words_leaves_nothing_after_the_call(speaker):
    await speaker.call.event({"type": "output.start", "id": "s1"})
    await speaker.end("s1", "")
    await speaker.say("B")
    await speaker.call.close()
    assert rows(speaker.console) == [("user", "B")]
    assert not speaker.dialogue.lines and not speaker.call.state._places


async def test_a_segment_whose_audio_never_left_was_not_heard(speaker):
    await speaker.say("B")
    await speaker.call.event({"type": "output.start", "id": "s1"})
    await speaker.caption("s1", "never played")
    await speaker.call.close()
    assert rows(speaker.console) == [("user", "B")]
    assert said(speaker.dialogue) == ["B"]  # nor does the agent get it


async def test_speech_reaches_the_live_stream_of_a_running_turn(
    speaker,
    monkeypatch,
):
    """Console does not read the history again while a run is streaming."""
    observe, events = ChatTurn._observe, []

    def record(self, event):
        events.append(event)
        observe(self, event)

    monkeypatch.setattr(ChatTurn, "_observe", record)
    console = speaker.console
    await speaker.say("A", handoff=True)
    await asyncio.wait_for(console.model.started.wait(), 5)
    await speaker.say("B")
    await speaker.talk("x", "Yes")
    await speaker.end("x", "Yes")

    def live():
        return [
            (e["role"], e["content"][0]["text"])
            for e in events
            if e.get("object") == "message" and e.get("content")
        ]

    async def shown():
        while len(live()) < 2:
            await asyncio.sleep(0.01)

    await asyncio.wait_for(shown(), 3)
    assert live() == [("user", "B"), ("assistant", "Yes")]
    # What Live said does not come back to it as an answer to read out.
    assert not speaker.dialogue.answers and len(console.model.inputs) == 1
    await speaker.say("C", handoff=True)
    await speaker.finish()
    assert [a[1] for a in speaker.dialogue.answers] == ["answer 2"]
    assert rows(console) == [
        ("user", "A"),
        ("user", "B"),
        ("assistant", "Yes"),
        ("user", "C"),
        ("assistant", "answer 2"),
    ]


async def test_late_and_repeated_events_change_only_their_own_entry(speaker):
    console = speaker.console
    await speaker.say("U1")
    await segment(speaker, "s1", ("p1", "one"))
    await speaker.end("s1", "one")
    await segment(speaker, "s2", ("p2", "two"))
    await speaker.say("U2", "U2")
    socket = speaker.call.socket.send_json
    socket.reset_mock()
    await captions(speaker, "s1", ("p1", "one more"))  # s1 is over
    await captions(speaker, "unknown", ("p9", "never announced"))
    await speaker.call.event({"type": "output.start", "id": "s1"})
    await speaker.end("s1", "one")
    kinds = [call.args[0]["type"] for call in socket.await_args_list]
    assert "output.transcript" not in kinds and "output.start" not in kinds
    await speaker.end("s2", "two", "none")
    await captions(speaker, "s2", ("p2", "two, never heard"))
    await speaker.tick()
    await speaker.call.close()
    assert rows(console) == [
        ("user", "U1"),
        ("assistant", "one more"),
        ("user", "U2"),
    ]


async def test_a_greeting_and_a_second_call_have_entries_of_their_own(console):
    first = Speaker(console)
    await segment(first, "s1", ("p1", "Hello, "), ("p2", "what is it?"))
    await first.say("nothing")
    await first.call.close()  # hangs up in the middle of the greeting
    second = Speaker(console)
    await second.reply("Hello again")
    await second.say("nothing")
    await second.call.close()
    assert rows(console) == [
        ("assistant", "Hello,"),
        ("assistant", "what is it?"),
        ("user", "nothing"),
        ("assistant", "Hello again"),
        ("user", "nothing"),
    ]
    assert [flag for _, flag in replies(console)] == [True, True, False]


# Answers


def message(ident, status, text="", **fields):
    return {
        "object": "message",
        "type": "message",
        "role": "assistant",
        "id": ident,
        "status": status,
        "content": [{"type": "text", "text": text}],
        **fields,
    }


async def test_approval_and_result_name_the_latest_delegation(
    speaker,
    monkeypatch,
):
    pending = []
    service = SimpleNamespace(
        get_pending_by_root_session=AsyncMock(return_value=pending),
    )
    monkeypatch.setattr(
        "qwenpaw.app.realtime_voice.get_approval_service",
        lambda: service,
    )
    model, call = speaker.console.model, speaker.call

    def feedback():
        params = [c.args[1] for c in call.worker.call.await_args_list]
        return [(p["kind"], p["reply"], p.get("first")) for p in params]

    model.uses_tool = True
    await speaker.say("disk", handoff=True)
    await asyncio.wait_for(model.started.wait(), 5)
    await speaker.say("only C", handoff=True)
    await speaker.say("I agree", handoff=True)
    pending.append(SimpleNamespace(request_id="1", owner_agent_id="agent"))
    for _ in range(2):
        await call.refresh()
    # The last field is what the host still adds. No worker reads it.
    expected = [("approval", "reply-I agree", "reply-disk")]
    assert feedback() == expected
    # The app shows the request, and nothing said has decided it.
    notices = [c.args[0] for c in call.socket.send_json.await_args_list]
    assert [n["type"] for n in notices].count("notice") == 1
    assert len(pending) == 1 and speaker.dialogue.approval_level is None
    pending.clear()
    await speaker.finish()
    # The next request starts before the answer of this run was forwarded.
    await speaker.say("tasks", handoff=True)
    await settle(speaker.dialogue)
    await call.refresh()
    assert feedback() == [
        *expected,
        ("result", "reply-I agree", "reply-disk"),
        ("result", "reply-tasks", "reply-tasks"),
    ]
    assert model.tool_runs == 1 and len(speaker.console.requests) == 2


@pytest.fixture
def type_text(console, monkeypatch):
    """Send text from the composer, through the real Console route."""
    chat = SimpleNamespace(
        id=CHAT.chat_id,
        name="Chat",
        meta={},
        last_finished_at=1,
    )
    console.chat_manager.get_or_create_chat = AsyncMock(return_value=chat)
    monkeypatch.setattr(
        console_routes,
        "get_agent_for_request",
        AsyncMock(return_value=console),
    )

    async def send(text, as_dict=False, **context):
        request = SimpleNamespace(headers={})
        body = typed(text)
        if context:
            body.request_context = context
        if as_dict:  # the route takes both
            body = body.model_dump(mode="json")
        await console_routes.post_console_chat(body, request)

    return send


async def idle(console):
    async def done():
        while await console.task_tracker.list_active_tasks():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(done(), 5)


def answered(call):
    params = [c.args[1] for c in call.worker.call.await_args_list]
    return [(p["kind"], p["reply"], p["text"]) for p in params]


async def test_a_typed_run_is_answered_once_without_a_delegation(
    speaker,
    type_text,
):
    await speaker.dialogue.mirror_typed()
    speaker.console.model.release.set()
    try:
        await speaker.say("disk", handoff=True)
        # Both typed runs are over before the call looks at the first one.
        for text in ("tasks", "mail"):
            await idle(speaker.console)
            await type_text(text)
        await idle(speaker.console)
        await settle(speaker.dialogue)
        for _ in range(2):
            await speaker.call.refresh()
        assert answered(speaker.call) == [
            ("result", "reply-disk", "answer 1"),
            ("standalone", "", "answer 2"),
            ("standalone", "", "answer 3"),
        ]
    finally:
        await speaker.call.close()


@pytest.mark.parametrize("wanted", [True, False])
async def test_a_plugin_learns_which_input_a_run_took(
    speaker,
    type_text,
    wanted,
):
    """In order, instead of the answers, and only if it asks for that."""
    speaker.dialogue.wants_events = wanted
    await speaker.dialogue.mirror_typed()
    speaker.console.model.release.set()
    try:
        await speaker.say("disk", handoff=True)
        await idle(speaker.console)
        await type_text("tasks")
        await idle(speaker.console)
        await settle(speaker.dialogue)
        await speaker.call.refresh()
        calls = [c.args for c in speaker.call.worker.call.await_args_list]
        if not wanted:
            assert {method for method, _ in calls} == {"voice.feedback"}
            assert not any("run" in params for _, params in calls)
            return
        assert {method for method, _ in calls} == {"voice.run"}
        events = [p for _, p in calls if p["event"] != "started"]
        assert [(e["event"], e.get("text")) for e in events] == [
            ("delegation", None),
            ("completed", "answer 1"),
            ("ended", None),
            ("typed", None),
            ("completed", "answer 2"),
            ("ended", None),
        ]
        runs = [event["run"] for event in events]
        assert len(set(runs[:3])) == len(set(runs[3:])) == 1
        assert runs[0] != runs[3]
        assert events[0]["reply"] == "reply-disk"
        assert events[2]["completed"] is events[5]["completed"] is True
        assert "tasks" not in str(calls)  # what was typed stays here
    finally:
        await speaker.call.close()


async def test_a_typed_follow_up_counts_when_it_is_admitted_and_only_then():
    events = []

    async def follow(*_):
        return
        yield  # pylint: disable=unreachable

    turn = ChatTurn(
        SimpleNamespace(stream_from_queue=follow),
        "chat",
        None,
        Mock(),
        Mock(),
        PLUGIN.Replies(False),
        on_event=events.append,
    )
    spoken_one = Handoff("a", "r")
    turn.unapplied[spoken_one.id] = spoken_one

    def took(command, status="completed", **fields):
        metadata = {"client_message_id": command} if command else {}
        fields = {"role": "user", "metadata": metadata, **fields}
        turn._observe(message("u", status, "private", **fields))

    took(spoken_one.id)
    # That the run applies an input does not tell when it was typed. The
    # call can attach after the run took it, and before it shows it.
    took("earlier")
    took(None)  # a row that only shows speech
    took("mine", "failed")
    took("mine", role="assistant", type="plugin_call")
    delegated = {"event": "delegation", "run": turn.key, "reply": "r"}
    assert events == [delegated]
    for _ in range(2):
        turn.typed("mine")  # what the run tells when it admits an input
    took("mine")
    assert events == [delegated, {"event": "typed", "run": turn.key}]


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled", None])
async def test_a_plugin_gets_public_messages_and_the_end_of_a_run(status):
    events, answers = [], Mock()
    long = "x" * 8001
    rows = [
        message("m", "in_progress"),
        message("m", "completed", "Looking", phase="commentary"),
        message("s", "completed", "sk-abcdefghijklmnopqrstuvwxyz123456"),
        message("l", "completed", long),
        message("c", "cancelled", "Half"),
        message("t", "completed", "private", type="plugin_call"),
    ]
    if status:
        rows.append({"object": "response", "status": status})

    async def follow(*_):
        for row in rows:
            yield f"data: {json.dumps(row)}\n\n"

    turn = ChatTurn(
        SimpleNamespace(stream_from_queue=follow),
        "chat",
        None,
        answers,
        Mock(),
        PLUGIN.Replies(True),
        on_event=events.append,
    )
    await turn._task
    assert {event.pop("run") for event in events} == {turn.key}
    done = {"event": "completed", "phase": ""}
    assert events == [
        {"event": "started", "message": "m"},
        {**done, "message": "m", "text": "Looking", "phase": "commentary"},
        {**done, "message": "s", "text": None},
        {**done, "message": "l", "text": None},
        {"event": "ended", "completed": status == "completed"},
    ]
    # A host without run events still gets the long one, shortened.
    assert len(answers.call_args.args[1]) < len(long)


async def test_every_run_is_followed_without_a_tick(speaker, type_text):
    """The runs report by themselves, also one that is not the current."""
    call = speaker.call
    await speaker.dialogue.mirror_typed()
    await speaker.say("disk", handoff=True)
    speaker.console.model.release.set()
    for text in ("tasks", "mail"):
        await idle(speaker.console)
        await type_text(text)
    await idle(speaker.console)
    assert not answered(call)
    task = asyncio.create_task(voice_routes._follow(call))
    try:

        async def followed():
            while speaker.dialogue.turn or len(answered(call)) < 3:
                await asyncio.sleep(0.01)

        await asyncio.wait_for(followed(), 5)
        assert [text for *_, text in answered(call)] == [
            "answer 1",
            "answer 2",
            "answer 3",
        ]
        # A queued request goes out once the run before it has ended.
        speaker.console.model.release.clear()
        speaker.console.model.started.clear()
        await speaker.say("next", handoff=True)
        await asyncio.wait_for(speaker.console.model.started.wait(), 5)
        speaker.console.steer_runs.clear()
        await speaker.say("last", handoff=True)
        assert speaker.dialogue.turn.waiting
        speaker.console.model.release.set()

        async def finished():
            while len(answered(call)) < 5:
                await asyncio.sleep(0.01)

        await asyncio.wait_for(finished(), 5)
        assert answered(call)[-1][:2] == ("result", "reply-last")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await call.close()


async def test_a_delegation_that_joins_a_typed_run_takes_its_answer(
    speaker,
    type_text,
):
    await speaker.dialogue.mirror_typed()
    try:
        await type_text("tasks")
        await asyncio.wait_for(speaker.console.model.started.wait(), 5)
        await speaker.say("only today", handoff=True)
        speaker.console.model.release.set()
        await settle(speaker.dialogue)
        await speaker.call.refresh()
        assert answered(speaker.call) == [
            ("result", "reply-only today", "answer 2"),
        ]
        assert len(speaker.console.requests) == 1
    finally:
        await speaker.call.close()


async def test_hanging_up_ends_the_mirror_but_not_the_typed_run(
    speaker,
    type_text,
):
    await speaker.dialogue.mirror_typed()
    await type_text("tasks")
    await asyncio.wait_for(speaker.console.model.started.wait(), 5)
    await speaker.call.close()
    speaker.console.model.release.set()
    await idle(speaker.console)
    await type_text("mail")
    await idle(speaker.console)
    assert speaker.dialogue.turn is None and not speaker.dialogue.answers
    assert not answered(speaker.call)
    assert speaker.words("assistant") == ["answer 1", "answer 2"]


async def test_only_new_typed_runs_of_the_same_chat_are_followed(
    speaker,
    type_text,
):
    console, dialogue = speaker.console, speaker.dialogue
    tracker, release = console.task_tracker, asyncio.Event()

    async def stream(_):
        yield f"data: {json.dumps(message('1', 'completed', 'x'))}\n\n"
        await release.wait()

    await dialogue.mirror_typed()
    try:
        # A run of another source, another chat and another workspace.
        for number, (chat_id, fields) in enumerate(
            [
                (CHAT.chat_id, {"owner": console}),
                ("other", {"owner": console, "chat_input": True}),
                (CHAT.chat_id, {"owner": object(), "chat_input": True}),
            ],
        ):
            release.clear()
            _, started = await tracker.attach_or_start(
                chat_id,
                None,
                stream,
                **fields,
            )
            assert started and dialogue.turn is None, number
            # Neither does joining a run make it a new one.
            queue, started = await tracker.attach_or_start(
                chat_id,
                None,
                stream,
                owner=console,
                chat_input=True,
            )
            assert not started and dialogue.turn is None, number
            await tracker.detach_subscriber(chat_id, queue)
            release.set()
            await idle(console)
        console.model.release.set()
        await type_text("tasks")
        assert dialogue.turn is not None
        await idle(console)
        await settle(dialogue)
        assert list(dialogue.answers) == [("", "answer 1", "")]
    finally:
        await speaker.call.close()


@pytest.mark.parametrize("as_dict", [False, True])
async def test_only_what_the_user_typed_is_followed_as_typed(
    speaker,
    type_text,
    as_dict,
):
    """Agents send their foreground requests through the same route."""
    console, dialogue = speaker.console, speaker.dialogue
    await dialogue.mirror_typed()
    console.model.release.set()
    try:
        for origin in (
            {"root_agent_id": "another agent"},
            {"_spawn_subagent": True},
            {"source": "cron"},
        ):
            await type_text("work", as_dict, **origin)
            state = console.task_tracker._runs[CHAT.chat_id]
            assert not state.user_input and dialogue.turn is None, origin
            await idle(console)
        # Neither a source nor a level makes a request one of the runtime.
        fields = {"source": "a plugin", "approval_level": "STRICT"}
        await type_text("tasks", as_dict, **fields)
        assert console.task_tracker._runs[CHAT.chat_id].user_input
        assert dialogue.turn is not None
        await idle(console)
        await settle(dialogue)
        assert list(dialogue.answers) == [("", "answer 4", "")]
    finally:
        await speaker.call.close()


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_a_failing_observer_does_not_reach_the_typed_run(
    speaker,
    type_text,
    error,
):
    console, queues = speaker.console, []

    def broken(queue):
        queues.append(queue)
        raise error("broken")

    stop = await console.task_tracker.observe_starts(
        CHAT.chat_id,
        broken,
        owner=console,
    )
    await speaker.dialogue.mirror_typed()
    console.model.release.set()
    try:
        await type_text("tasks")
        await idle(console)
        await settle(speaker.dialogue)
        # The run and the next observer go on, and its queue is detached.
        assert list(speaker.dialogue.answers) == [("", "answer 1", "")]
        assert speaker.words("assistant") == ["answer 1"]
        assert len(queues) == 1 and queues[0].empty()
        for _ in range(2):
            stop()
        await type_text("mail")
        await idle(console)
        assert len(queues) == 1
    finally:
        await speaker.call.close()


async def test_only_public_answers_go_to_the_active_request():
    answers, steered = [], []

    async def follow(*_):
        return
        yield  # pylint: disable=unreachable

    turn = ChatTurn(
        SimpleNamespace(stream_from_queue=follow),
        "chat",
        None,
        lambda *answer: answers.append(answer),
        steered.append,
        PLUGIN.Replies(False),
    )
    first, second = Handoff("a", "first"), Handoff("b", "second")
    turn._observe(message("0", "completed", "typed before the call"))
    turn.join(first, applied=True)
    turn.unapplied[second.id] = second
    turn._observe(message("1", "in_progress"))
    turn._observe(message("x", "completed", "thinking", type="reasoning"))
    turn._observe(message("x", "completed", "tool", type="plugin_call"))
    turn.join(second)  # accepted, and not applied yet
    for _ in range(2):
        turn._observe(message("1", "completed", "begun before"))
    turn.join(Handoff("c", "third"))
    turn._observe(
        message(
            "2",
            "completed",
            "b",
            role="user",
            metadata={"client_message_id": second.id},
        ),
    )
    assert not turn.unapplied
    turn._observe(message("3", "completed", "x" * 5000))
    turn._observe(message("4", "completed", "password=hunter2hunter2"))
    turn._observe(message("5", "cancelled", "half of an answer"))
    assert answers[0] == ("second", "begun before", "first")
    # That the second one was applied does not replace the third.
    assert answers[1][::2] == ("third", "first")
    assert len(answers[1][1]) < 2100
    assert len(answers) == 2 and not steered


async def test_only_an_explicit_phase_is_passed_on():
    answers = []

    async def follow(*_):
        return
        yield  # pylint: disable=unreachable

    turn = ChatTurn(
        SimpleNamespace(stream_from_queue=follow),
        "chat",
        None,
        lambda *answer: answers.append(answer),
        Mock(),
        PLUGIN.Replies(False),
    )
    turn.join(Handoff("a", "r"), applied=True)
    # The public schema keeps the field on its way to the call.
    looking = Message(
        id="1",
        role="assistant",
        content=[TextContent(text="Looking.")],
        phase="commentary",
    ).completed()
    looking.object = "message"
    for _ in range(2):
        turn._observe(looking.model_dump(mode="json"))
    turn._observe(message("2", "in_progress", phase="commentary"))
    turn._observe(message("2", "completed", "Half.", phase="partial_answer"))
    turn._observe(message("3", "in_progress", phase="commentary"))
    turn._observe(message("3", "completed", "Marked at the start."))
    turn._observe(message("4", "in_progress"))
    turn._observe(message("4", "completed", "Null.", phase=None))
    marked = {"phase": "commentary"}
    turn._observe(message("5", "completed", "Elsewhere.", metadata=marked))
    hidden = {"type": "reasoning", "phase": "commentary"}
    turn._observe(message("6", "completed", "thinking", **hidden))
    assert answers == [
        ("r", "Looking.", "r", "commentary"),
        ("r", "Half.", "r", "partial_answer"),
        ("r", "Marked at the start.", "r", "commentary"),
        ("r", "Null.", "r"),
        ("r", "Elsewhere.", "r"),
    ]
    assert not turn._open


async def test_a_typed_run_forwards_public_answers_until_a_handoff():
    answers = []

    async def follow(*_):
        return
        yield  # pylint: disable=unreachable

    turn = ChatTurn(
        SimpleNamespace(stream_from_queue=follow),
        "chat",
        None,
        lambda *answer: answers.append(answer),
        Mock(),
        PLUGIN.Replies(True),
    )
    for role in ("tool", "system"):
        turn._observe(message(role, "completed", "private", role=role))
    turn._observe(message("1", "completed", "typed"))
    turn._observe(message("2", "in_progress"))
    turn.join(Handoff("a", "first"))
    turn._observe(message("2", "completed", "taken over"))
    turn._observe(message("3", "completed", "spoken"))
    assert answers == [
        ("", "typed", ""),
        ("first", "taken over", "first"),
        ("first", "spoken", "first"),
    ]


def followed(replies):
    """A run whose events the test observes itself, and its answers."""
    answers = []

    async def follow(*_):
        return
        yield  # pylint: disable=unreachable

    turn = ChatTurn(
        SimpleNamespace(stream_from_queue=follow),
        "chat",
        None,
        lambda *answer: answers.append(answer),
        Mock(),
        replies,
    )
    return turn, answers


def write(turn, ident, *parts, phase=None):
    """Stream a message as the envelope does, up to its block snapshot."""
    content = {"object": "content", "type": "text", "msg_id": ident}
    turn._observe(message(ident, "in_progress", phase=phase))
    for part in parts:
        turn._observe({**content, "index": 0, "delta": True, "text": part})
    text = "".join(parts)
    turn._observe({**content, "index": 0, "delta": False, "text": text})
    return text


async def test_a_streamed_message_is_sent_once_and_only_when_checked():
    state = PLUGIN.CallState()
    turn, answers = followed(state.replies(True))
    # Without a delegation nothing is registered, and the phase is kept.
    text = write(turn, "1", "Look", "ing.", phase="commentary")
    assert not state._active.streams and not answers
    turn._observe(message("1", "completed", text))
    state.handoff("e1", "first")
    text = write(turn, "2", "Half ", "done.")
    stream = state._active.streams["2"]
    assert (stream.reply, stream.begun) == ("first", True)
    assert answers == [("", "Looking.", "", "commentary")]
    state.handoff("e2", "second")
    assert not state._active.streams
    for _ in range(2):
        turn._observe(message("2", "completed", text))
    # No single part of this one shows the credential.
    text = write(turn, "3", "pass", "word=hunter2", "hunter2")
    turn._observe(message("3", "completed", text))
    for ident, status in (("4", "cancelled"), ("5", "failed")):
        text = write(turn, ident, "never finished")
        assert list(state._active.streams) == [ident]
        turn._observe(message(ident, status))
        assert not state._active.streams
        turn._observe(message(ident, "completed", text))
    write(turn, "6", "cut off by the end")
    await turn._task
    assert not state._active.streams and not turn._open
    assert answers == [
        ("", "Looking.", "", "commentary"),
        ("second", "Half done.", "second"),
    ]


async def test_the_plugin_learns_of_public_deltas_but_not_their_text():
    replies = Mock()
    replies.complete.return_value = None
    turn, _ = followed(replies)
    turn._observe(message("think", "in_progress", type="reasoning"))
    voice = {"qwenpaw_voice": {"interrupted": False}}
    turn._observe(message("voice", "in_progress", metadata=voice))
    content = {"object": "content", "type": "text", "delta": True}
    for ident in ("think", "voice", "unknown", None):
        turn._observe({**content, "msg_id": ident, "text": "private"})
    write(turn, "1", "pri", "", "vate")
    turn._observe({**content, "msg_id": "1", "type": "data", "data": {}})
    turn._observe(message("1", "completed", "private"))
    turn._observe({**content, "msg_id": "1", "text": "private"})
    assert [c.args for c in replies.delta.call_args_list] == [("1",)] * 2
    assert "private" not in str(replies.mock_calls)


async def test_a_plugin_without_the_new_methods_can_follow_a_run():
    replies = SimpleNamespace(
        join=Mock(return_value=False),
        start=Mock(),
        complete=Mock(return_value=("r", "r")),
    )
    turn, answers = followed(replies)
    turn.join(Handoff("a", "r", event="e"), applied=True)
    write(turn, "1", "x")
    turn._observe(message("1", "cancelled"))
    turn._observe(message("2", "completed", "done"))
    await turn._task
    replies.join.assert_called_once_with("r", True)
    assert answers == [("r", "done", "r")]


async def test_an_announced_delegation_outlives_the_run_before_it(
    speaker,
    type_text,
):
    console, dialogue = speaker.console, speaker.dialogue

    async def announce(text):
        await speaker.call.event(
            {
                "type": "delegation",
                "event_id": "event-" + text,
                "reply": "reply-" + text,
                "generation": 0,
            },
        )

    console.model.uses_tool = True
    await dialogue.mirror_typed()
    try:
        await announce("disk")
        await speaker.say("disk", handoff=True)
        await asyncio.wait_for(console.model.started.wait(), 5)
        await announce("mail")  # its transcript has not arrived yet
        console.model.release.set()
        await idle(console)
        await settle(dialogue)
        await speaker.say("mail", handoff=True)
        await idle(console)
        await settle(dialogue)
        await type_text("tasks")
        await idle(console)
        await settle(dialogue)
        await speaker.call.refresh()
        assert answered(speaker.call) == [
            ("result", "reply-mail", "answer 2"),
            ("result", "reply-mail", "answer 3"),
            ("standalone", "", "answer 4"),
        ]
    finally:
        await speaker.call.close()


async def test_a_typed_steer_is_reported_before_it_is_applied(
    console,
    monkeypatch,
):
    reported = []
    monkeypatch.setattr(
        ChatTurn,
        "_report",
        lambda _turn, event, **_: reported.append(event),
    )
    console.model.uses_tool = True
    dialogue = new_dialogue(console, CHAT, False)
    await dialogue.submit(spoken("long work", "1", "1"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    (control,) = console.steer_runs.values()
    await dialogue.submit(spoken("spoken", "2", "2"))
    assert "typed" not in reported
    for _ in range(2):
        await control.accept("mine", [{"type": "text", "text": "typed"}])
        assert reported.count("typed") == 1
    # The tool still runs, so neither input was applied.
    assert len(control.pending) == 2
    console.model.release.set()
    await settle(dialogue)
    assert reported.count("typed") == 1
    receipts = console.transcript_store.list_steers(**CHAT.identity)
    assert [r["status"] for r in receipts] == ["applied"] * 2
    await dialogue.close()


@pytest.mark.parametrize(
    ("started_by", "typed_when"),
    [
        ("typing", "before the call"),
        ("typing", "during it"),
        ("a call", "before the call"),
        ("a call", "during it"),
        ("a notice", None),
    ],
)
async def test_a_call_follows_the_turn_that_runs_when_it_opens(
    console,
    started_by,
    typed_when,
):
    """What is typed to that turn during the call silences the voice.

    A follow-up from before the call does not, also if the turn only reads
    it later: the answer to what is said in the call would be silent.
    """
    tracker, model = console.task_tracker, console.model
    follow_up = [{"type": "text", "text": "typed"}]
    followed = started_by != "a notice"
    model.uses_tool = True
    if started_by == "a call":
        earlier = new_dialogue(console, CHAT, False)
        await earlier.submit(spoken("long work", "0", "0"))
        await earlier.close()
    else:
        channel = await console.channel_manager.get_channel("console")
        kind = "chat_input" if started_by == "typing" else "preemptible"
        queue, _ = await tracker.attach_or_start(
            CHAT.chat_id,
            typed("long work"),
            channel.stream_one,
            owner=console,
            **{kind: True},
        )
        await tracker.detach_subscriber(CHAT.chat_id, queue)
    await asyncio.wait_for(model.started.wait(), 5)  # the tool is running
    (control,) = console.steer_runs.values()
    if followed and typed_when == "before the call":
        await control.accept("mine", follow_up)

    async def opened():
        dialogue = new_dialogue(console, CHAT, False)
        dialogue.wants_events = True
        await dialogue.mirror_typed()
        await asyncio.sleep(0.02)
        # Nothing is repeated, and opening a call is no input.
        assert not dialogue.run_events
        return dialogue

    await (await opened()).close()
    # Hanging up lets go of the run, and the run goes on.
    assert not tracker._runs[CHAT.chat_id].queues
    assert await tracker.list_active_tasks() == [CHAT.chat_id]
    dialogue = await opened()
    during = typed_when == "during it"
    if not followed:
        # A request has to replace that run, so it is not followed.
        assert dialogue.turn is None
    for _ in range(2 * followed):  # the turn can be asked again
        await control.accept("mine", follow_up)
        typed_to = {"event": "typed", "run": dialogue.turn.key}
        assert list(dialogue.run_events) == [typed_to] * during
    await dialogue.submit(spoken("spoken", "1", "1"))
    model.release.set()
    await settle(dialogue)
    assert len(console.requests) == 1 + (not followed)
    if followed:
        receipts = console.transcript_store.list_steers(**CHAT.identity)
        assert [r["status"] for r in receipts] == ["applied"] * 2
    events = [event["event"] for event in dialogue.run_events]
    assert events.count("typed") == during
    assert events.count("delegation") == events.count("ended") == 1
    await dialogue.close()
