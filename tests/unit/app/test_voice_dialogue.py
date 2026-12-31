# -*- coding: utf-8 -*-
"""Voice requests in a real Console run, steering boundary and transcript."""
# pylint: disable=protected-access,redefined-outer-name

import asyncio
import json
import re
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from unittest.mock import call as mock_call

import pytest
from agentscope.agent import ReActConfig
from agentscope.formatter import DashScopeChatFormatter
from agentscope.message import Msg, TextBlock, ThinkingBlock, ToolCallBlock
from agentscope.model import ChatModelBase, ChatResponse
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.state import AgentState
from agentscope.tool import FunctionTool, Toolkit, ToolResponse

from qwenpaw._session_signals import TURN_COMMIT_KEY
from qwenpaw.app.channels.console.channel import ConsoleChannel
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.app.chats.utils import agentscope_msg_to_message
from qwenpaw.app.realtime_voice import VoiceCall
from qwenpaw.app.sessions.registry import SessionRegistry
from qwenpaw.app.sessions.runtime import RunRequest
from qwenpaw.app.task_notification_delivery import _build_request
from qwenpaw.app.sessions.events import RunEventStream
from qwenpaw.app.sessions.delivery import receive_channel
from qwenpaw.runtime.session_input import SessionInput
from qwenpaw.agents.react_agent import QwenPawAgent
from qwenpaw.config.config import AgentProfileConfig
from qwenpaw.constant import PARTIAL_TEXT_BLOCK_IDS_KEY, STEERING_HISTORY
from qwenpaw.providers import retry_chat_model
from qwenpaw.providers.fallback_chat_model import FallbackChatModel
from qwenpaw.providers.rate_limiter import _limiters
from qwenpaw.providers.retry_chat_model import RetryChatModel, RetryConfig
from qwenpaw.providers.typesafe_provider import TypeSafeEvaluationError
from qwenpaw.app.voice_dialogue import (
    ChatTurn,
    Conversation,
    Handoff,
    Speech,
    VoiceDialogue,
)
from qwenpaw.app.voice_history import history_text, recent_speech
from qwenpaw.app.workspace.workspace import Workspace
from qwenpaw.runtime.envelope import Envelope
from qwenpaw.runtime.executor import AgentExecutor
from qwenpaw.runtime.hooks import HookContext, HookRegistry
from qwenpaw.runtime.message_convert import ModelInput, _request_input_to_msgs
from qwenpaw.runtime.phases import Phase
from qwenpaw.runtime.runtime import Runtime
from qwenpaw.runtime.steer import RunInbox
from qwenpaw.runtime.steering_history import correction_record
from qwenpaw.schemas import AgentRequest, Message, TextContent

from ..plugins.voice_chat_support import load

CHAT = Conversation("agent", "chat", "session", "default", 0)

PLUGIN = load("plugin")


def new_dialogue(ws, chat, zh):
    return VoiceDialogue(ws, chat, zh, PLUGIN.CallState())


def resumed(call, limit):
    """What the next call in this chat would get of the speech."""
    dialogue = call.dialogue
    store = dialogue.workspace.transcript_store
    return recent_speech(store, dialogue.chat, limit)


def new_call(dialogue):
    return VoiceCall(AsyncMock(), AsyncMock(), dialogue, AsyncMock())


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
        # How long the provider takes to let go of a cancelled draft.
        self.closing = 0

    async def draft(self):
        for block in self.draft_blocks:
            yield ChatResponse(content=[block], is_last=False)
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            if self.closing:
                await asyncio.sleep(self.closing)

    async def work(self):
        """Do the work."""
        self.tool_runs += 1
        self.started.set()
        await self.release.wait()
        return ToolResponse(content=[TextBlock(text="done")])

    async def count_tokens(self, *_args, **_kwargs):
        return 1

    async def __call__(self, messages, **_kwargs):
        formatted = await DashScopeChatFormatter().format(messages)
        texts = [
            part.get("text", "")
            for m in formatted
            for part in m.get("content") or []
            if isinstance(part, dict)
        ]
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


def make_agent(model, work, inbox=None):
    return QwenPawAgent(
        name="test",
        system_prompt="help",
        model=model,
        agent_config=AgentProfileConfig(id="test", name="test"),
        inbox=inbox,
        toolkit=Toolkit(
            tools=[
                FunctionTool(
                    work,
                    permission=PermissionDecision(
                        PermissionBehavior.ALLOW,
                        "test",
                    ),
                ),
            ],
        ),
        middlewares=[],
        react_config=ReActConfig(max_iters=3),
    )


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
        id=CHAT.chat_id,
        channel="console",
        archived=False,
        session_id=CHAT.session_id,
        user_id=CHAT.user_id,
    )
    ws = SimpleNamespace(
        requests=[],
        model=model,
        agent_model=model,  # what the agent calls, with any provider wrapper
        transcript_store=store,
        config=SimpleNamespace(backend="qwenpaw"),
        sessions=SessionRegistry(),
        plugins=SimpleNamespace(hook_registry=HookRegistry()),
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
        control = request._run_inbox or RunInbox()
        control.recorder = recorder
        envelope = control.envelope = Envelope(request.session_id)
        if request.input:
            anchor = request.input[-1].id
            envelope.bind_turn(control.turn_id, anchor)
        agent = make_agent(ws.agent_model, model.work, control)
        control.agent = agent
        snapshot = store.read_runtime_state(**CHAT.identity)
        if snapshot:
            agent.state = AgentState.model_validate(
                snapshot.state["agent"]["state"],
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


async def wait_for_turn(turn):
    """Wait until the call was told that the run ended."""
    await asyncio.wait_for(turn.ended.wait(), 5)


class Speaker:
    """A call on the real console, fed with a worker's events."""

    def __init__(self, console):
        self.console = console
        self.dialogue = new_dialogue(console, CHAT, False)
        self.call = new_call(self.dialogue)
        self.entries = []
        self.shown = {}  # the last caption of each segment, None if in parts

    async def say(self, *words, handoff=False, input_source=""):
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
                    "type": "delegation",
                    "event_id": "event-" + words[-1],
                    "reply": "reply-" + words[-1],
                    "generation": 0,
                },
            )
            await self.call.event(
                {
                    "type": "handoff",
                    "event_id": "event-" + words[-1],
                    "reply": "reply-" + words[-1],
                    "generation": 0,
                    "missing": False,
                    "input_source": input_source,
                    "entries": entries,
                },
            )

    async def reply(self, text):
        entry = {"role": "assistant", "text": text, "sources": [text]}
        self.entries.append(entry)
        await self.call.event({"type": "output.start", "id": text})
        await self.end(text, text)

    async def chunk(self, *, tail=False):
        entries, self.entries = self.entries, []
        await self.call.event(
            {
                "type": "transcript",
                "entries": entries,
                "generation": 0,
                "tail": tail,
            },
        )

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
        while self.console.sessions.active_run(CHAT.chat_id):
            await asyncio.sleep(0.01)
        turn = self.dialogue.turn
        if turn:
            await wait_for_turn(turn)
            await self.dialogue.poll()

    def words(self, role="user"):
        return [text for who, text in rows(self.console) if who == role]


@pytest.fixture
async def speaker(console):
    s = Speaker(console)
    await s.dialogue.mirror_typed()
    return s


def history_messages(console):
    snapshot = console.transcript_store.read_runtime_state(**CHAT.identity)
    if not snapshot:
        return []
    state = AgentState.model_validate(snapshot.state["agent"]["state"])
    return [m.get_text_content() for m in state.context]


@pytest.mark.parametrize("playback_first", [True, False])
@pytest.mark.parametrize("tail", [True, False])
async def test_one_caption_straddling_a_handoff_is_delivered_once(
    speaker,
    playback_first,
    tail,
):
    # The browser plays a single phrase. The agent already got its prefix
    # at the handoff, before the rest of the words arrived.
    await speaker.talk("prefix", "I will check")
    await speaker.say("disk usage", handoff=True)
    await speaker.finish()
    await speaker.call.event(
        {
            "type": "output.transcript",
            "id": "prefix",
            "text": "I will check the disk.",
            "sources": ["prefix", "suffix"],
            "parts": [["prefix", "I will check the disk."]],
        },
    )
    speaker.shown["prefix"] = "I will check the disk."
    speaker.entries.append(
        {"role": "assistant", "text": " the disk.", "sources": ["suffix"]},
    )
    if playback_first:
        await speaker.end("prefix", "I will check the disk.")
    await speaker.say("next")
    await speaker.chunk(tail=tail)
    if not playback_first:
        await speaker.end("prefix", "I will check the disk.")
    await speaker.call.close()
    context = "\n".join(history_messages(speaker.console))
    assert "I will check" in speaker.console.model.inputs[0]
    assert "I will check" not in context
    assert context.count("the disk.") == 1
    assert context.count("user: next") == 1
    assert speaker.words("assistant").count("I will check the disk.") == 1


async def test_reconnect_reads_only_the_selected_speech_window(speaker):
    await speaker.say("Earlier text", "Looking at the token:")
    await speaker.reply("Success")
    await speaker.call.close()
    assert [r["content"] for r in resumed(speaker, 2)] == [
        "Looking at the token:",
        "Success",
    ]
    assert [r["content"] for r in resumed(speaker, 1)] == ["Success"]
    assert not resumed(speaker, 0)


@pytest.mark.parametrize("stopped", [True, False])
async def test_only_a_finished_message_is_resumed_by_a_call(stopped):
    """A stop or an error cuts off the second message of a reply."""
    waiting = asyncio.Event()

    class InterruptedModel(Model):
        async def __call__(self, *args, **kwargs):
            first = not self.tool_runs

            async def stream():
                text = TextBlock(text="Checking." if first else "Half an")
                yield ChatResponse(content=[text], is_last=False)
                if first:
                    call = ToolCallBlock(id="call", name="work", input="{}")
                    yield ChatResponse(content=[text, call], is_last=True)
                    return
                waiting.set()
                if stopped:
                    await asyncio.Event().wait()
                raise ValueError("connection lost")

            return stream()

    model = InterruptedModel()
    model.release.set()
    agent = make_agent(model, model.work)
    envelope = Envelope("s")
    text = [TextBlock(text="Check it.")]
    question = Msg(name="user", role="user", content=text)

    async def run():
        async for _ in AgentExecutor(agent, envelope).run([question]):
            pass

    task = asyncio.create_task(run())
    await asyncio.wait_for(waiting.wait(), 5)
    if stopped:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if stopped else ValueError):
        await task
    Runtime._inject_partial_response(agent, envelope)

    # Only the draft is marked unfinished, and only the finished text
    # reaches the next call through the plugin's startup context.
    state = agent.state_dict()
    saved = state["state"]["context"][-1]
    texts = {
        block["id"]: block["text"]
        for block in saved["content"]
        if block["type"] == "text"
    }
    assert list(texts.values()) == ["Checking.", "Half an"]
    drafts = saved["metadata"][PARTIAL_TEXT_BLOCK_IDS_KEY]
    assert [texts[block] for block in drafts] == ["Half an"]
    rows = history_text({"agent": state}, startup=PLUGIN.StartupContext())
    assert [row["content"] for row in rows if row["role"] != "developer"] == [
        "Check it.",
        "Checking.",
    ]

    # The next model call and the chat still have the draft.
    reply = agent.state.context[-1]
    assert reply.get_text_content().endswith("Half an")
    shown = agentscope_msg_to_message(reply)
    assert shown[-1].content[0].text == "Half an"


def test_reconnect_checks_each_stored_caption_before_clipping():
    store = Mock()
    store.recent_text_by_prefix.return_value = [
        ("a", "user", "x " * 900 + "password=hunter2hunter2"),
        ("b", "assistant", "Success"),
    ]
    rows = recent_speech(store, CHAT, 2)
    assert rows == [{"id": "b", "role": "assistant", "content": "Success"}]
    store.recent_text_by_prefix.assert_called_once_with(
        **CHAT.identity, prefix=CHAT.voice_scope, limit=2
    )


def test_only_the_id_of_an_old_voice_request_keeps_it_private():
    """It was stored without the original words beside the delegation."""
    voice = Speech("user", key="key", scope=CHAT.voice_scope).id
    # Every stored chat has this format.
    assert voice == "msg_voice_078c55717c685e42819e0ee29a376725_key_0"
    hint = {"type": "text", "text": "private delegation"}
    for ident, shown in ((voice, []), ("msg_typed", [hint["text"]])):
        message = {
            "role": "assistant",
            "content": [{"type": "hint", "id": "change", "hint": [hint]}],
            "metadata": {
                STEERING_HISTORY: {"change": {"id": ident, "metadata": {}}},
            },
        }
        snapshot = {"agent": {"state": {"context": [message]}}}
        items = history_text(snapshot, startup=PLUGIN.StartupContext())
        assert [it["content"] for it in items if it["role"] == "user"] == shown


@pytest.mark.parametrize("voice", [False, True])
def test_reconnect_restores_authored_corrections_in_place(voice):
    original = typed("drive B").input[0]
    text = "drive B"
    if voice:
        original.id = "msg_voice_test"
        text = "private delegation"
        original = ModelInput.prepare(original, text, True)
    message = {
        "role": "assistant",
        "content": [
            {"type": "text", "text": "before"},
            {"type": "hint", "id": "internal", "hint": [{"text": "hidden"}]},
            {"type": "hint", "id": "change", "hint": [{"text": text}]},
            {"type": "text", "text": "after"},
        ],
        "metadata": {
            STEERING_HISTORY: {"change": correction_record(original)},
        },
    }
    snapshot = {"agent": {"state": {"context": [message]}}}
    items = history_text(snapshot, startup=PLUGIN.StartupContext())
    assert [
        (row["role"], row["content"])
        for row in items
        if row["role"] != "developer"
    ] == [("assistant", "before"), ("user", "drive B"), ("assistant", "after")]


async def test_reconnect_only_merges_the_same_origin(speaker):
    text = "Check the disk"
    await speaker.say(text, handoff=True)
    await speaker.finish()
    await speaker.call.close()
    request = speaker.console.requests[0]
    (msg,) = _request_input_to_msgs(request.input)
    spoken = resumed(speaker, 10)
    assert len(spoken) == 1 and spoken[0]["id"] == msg.id
    typed_row = {"id": "typed", "role": "user", "content": text}
    context = [typed_row, msg.model_dump(mode="json")]
    snapshot = {"agent": {"state": {"context": context}}}
    startup = PLUGIN.StartupContext()
    items = history_text(snapshot, spoken, startup=startup)
    task, continuity = [r["content"] for r in items if r["role"] == "user"]
    assert task == text
    assert continuity.count("USER: " + text) == 1
    assert all(set(item) == {"role", "content"} for item in items)
    # If the spoken row is outside the window, the task still contains it.
    items = history_text(snapshot, [], startup=startup)
    assert [row["content"] for row in items if row["role"] == "user"] == [
        text,
        text,
    ]


@pytest.mark.parametrize("end", ["delegate", "no-source", "type", "hangup"])
async def test_v3_long_conversation_on_the_same_thread(speaker, end):
    """Desktop V3 writes 15, 14 and 14 entries before the next input."""
    ws = speaker.console
    first, question = "最早提到了蓝色相册", "查询刚提到的相册"
    lines = [f"{n:02}" + "盘" * 98 for n in range(50)]
    await speaker.say(first)
    for i, line in enumerate(lines):
        if i % 2:
            await speaker.say(line)
        else:
            await speaker.reply(line)
        if i in (13, 27, 41):
            await speaker.chunk()
    assert not ws.model.inputs and not ws.requests
    assert len(history_messages(ws)) == 3
    assert len(resumed(speaker, 100)) == 51
    ws.model.release.set()
    delegate = end in ("delegate", "no-source")
    if delegate:
        await speaker.say(
            question,
            handoff=True,
            input_source=question if end == "delegate" else "",
        )
        await speaker.finish()
    else:
        if end == "hangup":
            await speaker.chunk(tail=True)
            await speaker.call.close()
            assert len(history_messages(ws)) == 4
            assert "transcript_tail_flush" in history_messages(ws)[-1]
        channel = await ws.channel_manager.get_channel("console")
        async for _ in channel.stream_one(typed(question)):
            pass
    (prompt,) = ws.model.inputs
    assert prompt.count(first) == 1
    assert question in prompt
    # With no verified request V3 uses the unflushed delta as <input>
    # as well as <transcript_delta>. Earlier chunks still occur once.
    tail_count = {"type": 0, "no-source": 2}.get(end, 1)
    assert [prompt.count(s) for s in lines] == [1] * 42 + [tail_count] * 8
    await speaker.call.close()
    assert len(history_messages(ws)) == (3 if delegate else 4)


@pytest.mark.parametrize("end", ["handoff", "chunk", "close"])
async def test_v3_withholds_a_credential_in_a_transcript_entry(speaker, end):
    await speaker.say("earlier context")
    await speaker.chunk()
    await speaker.say("password=hunter2hunter2", handoff=end == "handoff")
    if end == "chunk":
        await speaker.chunk()
    await speaker.call.close()
    assert not speaker.console.model.inputs
    history = "".join(history_messages(speaker.console))
    assert "earlier context" in history
    assert "hunter2" not in history


async def test_storage_failure_leaves_the_tail_for_close(speaker, monkeypatch):
    await speaker.say("unsaved detail")
    with monkeypatch.context() as patch:
        patch.setattr(
            speaker.console.transcript_store,
            "append_context",
            Mock(side_effect=OSError("write failed")),
        )
        with pytest.raises(OSError, match="write failed"):
            await speaker.chunk()
    assert not history_messages(speaker.console)
    await speaker.call.close()
    (message,) = history_messages(speaker.console)
    assert message.count("unsaved detail") == 1
    assert not speaker.console.model.inputs


async def test_scroll_archives_the_chunk_and_tail_once(speaker, tmp_path):
    from qwenpaw.agents.context.scroll.history import HistoryStore
    from qwenpaw.agents.context.scroll.manager import ScrollContextManager

    await speaker.say("committed chunk")
    await speaker.chunk()
    await speaker.say("unfinished tail")
    await speaker.call.close()
    snapshot = speaker.console.transcript_store.read_runtime_state(
        **CHAT.identity,
    )
    agent = SimpleNamespace(
        state=AgentState.model_validate(snapshot.state["agent"]["state"]),
    )
    history = HistoryStore(tmp_path / "scroll.db")
    manager = ScrollContextManager(
        history=history,
        session_id="session",
        agent_id="agent",
    )
    try:
        manager.on_save(agent, [])
        manager.on_save(agent, [])
        assert history.count("session") == 2
        contents = history.contents_by_seqs({1, 2})
        assert "committed chunk" in contents[1]
        assert "unfinished tail" in contents[2]
    finally:
        manager.close()


async def test_history_during_tool_wait_precedes_the_next_steer(speaker):
    ws = speaker.console
    ws.model.uses_tool = True
    await speaker.say("work", handoff=True)
    await asyncio.wait_for(ws.model.started.wait(), 5)
    await speaker.say("early detail")
    await speaker.chunk()
    assert len(ws.model.inputs) == 1
    assert len(history_messages(ws)) == 1
    await speaker.say("follow up", handoff=True)
    await speaker.say("later detail")
    await speaker.chunk()
    await speaker.finish()
    await speaker.call.close()
    prompt = ws.model.inputs[-1]
    assert prompt.count("early detail") == prompt.count("later detail") == 1
    assert (
        prompt.index("early detail")
        < prompt.index("follow up")
        < prompt.index("later detail")
    )
    assert speaker.words() == [
        "work",
        "early detail",
        "follow up",
        "later detail",
    ]


async def test_turn_commit_keeps_only_history_after_compaction(console):
    request = typed("task")
    store = console.transcript_store
    recorder = TranscriptRecorder(store=store, request=request)
    await recorder.start()
    control = RunInbox(recorder)
    console.sessions.active_run = Mock(
        return_value=SimpleNamespace(
            request=RunRequest(
                request,
                None,
                console,
                "console",
                envelope=SessionInput.from_request(CHAT.chat_id, request),
            ),
            inbox=control,
        ),
    )
    agent = SimpleNamespace(state=AgentState())
    assert await CHAT.append_context(console, "before compaction")
    # The initial snapshot includes the first append. The first reasoning
    # step must not duplicate it, and a later save must respect compaction.
    snapshot = store.read_runtime_state(**CHAT.identity)
    agent.state = AgentState.model_validate(snapshot.state["agent"]["state"])
    control.agent = agent
    control._can_apply_input = lambda: True
    assert not await control.apply_context()
    assert len(agent.state.context) == 1
    agent.state.context.clear()
    agent.state.summary = "compacted"
    request.request_context[TURN_COMMIT_KEY]["runtime"] = {
        "state": {"agent": {"state": agent.state.model_dump(mode="json")}},
    }
    assert await CHAT.append_context(console, "after compaction")
    await control.close()
    await recorder.finish("completed")
    assert history_messages(console) == ["after compaction"]
    saved = store.read_runtime_state(**CHAT.identity).state
    assert saved["agent"]["state"]["summary"] == "compacted"
    assert "_context_appends" not in saved


async def test_context_commit_preserves_concurrent_history_once(tmp_path):
    store = TranscriptCatalog(tmp_path / "catalog")
    try:
        msg = {"id": "chunk", "role": "user", "content": "sample"}
        copy = {"agent": {"state": {"context": []}}}
        store.start_turn(**CHAT.identity, turn_id="run")
        for _ in range(2):
            assert store.append_context(
                **CHAT.identity,
                message=msg,
                generation=0,
            )
        store.commit_turn(
            **CHAT.identity,
            turn_id="run",
            status="completed",
            messages=[],
            runtime={"state": copy},
        )
        state = store.read_runtime_state(**CHAT.identity).state
        assert state["agent"]["state"]["context"] == [msg]
        store.write_runtime_state(
            **CHAT.identity,
            state={},
            reset_context=True,
        )
        assert not store.append_context(
            **CHAT.identity,
            message=msg,
            generation=0,
        )
        assert store.read_runtime_state(**CHAT.identity).state == {}
    finally:
        store.close()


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


# Speech that is still playing when the next request is handed over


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


def answered(call):
    params = [c.args[1] for c in call.worker.call.await_args_list]
    return [(p["kind"], p["reply"], p["text"]) for p in params if "kind" in p]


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
        model.started.clear()
    await speaker.say("U1")
    await speaker.talk("x", prefix)
    await speaker.say("U2", handoff=True)
    if steer and not model.uses_tool:
        # The new generation must start before the first one is released.
        await asyncio.wait_for(model.started.wait(), 5)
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
    shown.append(("user", "U2"))
    assert rows(console) == [*shown, ("assistant", answer)]
    # The request did not wait for it, and its input is what it was.
    assert len(console.requests) == 1 and len(model.inputs) == 1 + steer
    assert "X2" not in model.inputs[-1]


@pytest.mark.parametrize("active", [False, True])
async def test_late_question_precedes_reserved_answer_on_reconnect(
    speaker,
    active,
):
    ws = speaker.console
    if active:
        await speaker.say("start", handoff=True)
        await asyncio.wait_for(ws.model.started.wait(), 5)
    await speaker.talk("reply", "two")
    await speaker.tick()  # the chat has reserved a place for the audio
    await speaker.call.event(
        {
            "type": "input.final",
            "turn": "question",
            "text": "one plus one?",
            "generation": 0,
            "before": ["reply"],
        },
    )
    await speaker.end("reply", "two")
    await speaker.finish()
    await speaker.call.close()
    expected = [("user", "one plus one?"), ("assistant", "two")]
    spoken = resumed(speaker, 2)
    assert [(r["role"], r["content"]) for r in spoken] == expected
    assert [
        row for row in rows(ws) if row[1] in {"one plus one?", "two"}
    ] == expected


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
    name = "upsert_message" if steer else "commit_turn"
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


def fail_row(monkeypatch, store, text, times):
    """Let the next writes of this row fail. Returns how many still will."""
    write, left = store.upsert_message, [times]

    def flaky(**fields):
        content = fields["message"].content
        if left[0] and content and getattr(content[0], "text", "") == text:
            left[0] -= 1
            raise sqlite3.OperationalError("locked")
        return write(**fields)

    monkeypatch.setattr(store, "upsert_message", flaky)
    return left


async def test_hangup_retries_a_late_caption_in_the_original_turn(
    speaker,
    monkeypatch,
):
    ws = speaker.console
    await speaker.say("start", handoff=True)
    await asyncio.wait_for(ws.model.started.wait(), 5)
    await speaker.talk("x", "first")
    await speaker.end("x", "first")
    await speaker.finish()
    assert replies(ws) == [("first", False)]
    ids = [m.id for m in entries(ws)]

    await speaker.caption("x", "first and last")
    left = fail_row(monkeypatch, ws.transcript_store, "first and last", 1)
    await speaker.call.close()
    assert left == [0]
    assert replies(ws) == [("first and last", False)]
    assert [m.id for m in entries(ws)] == ids
    assert not speaker.dialogue.lines


async def hand_over(speaker):
    """Delegate what was said last, which the chat shows already."""
    event = {"event_id": "e", "reply": "r", "generation": 0}
    await speaker.call.event({"type": "delegation", **event})
    entries, speaker.entries = speaker.entries, []
    await speaker.call.event(
        {"type": "handoff", "missing": False, "entries": entries, **event},
    )


@pytest.mark.parametrize(
    "failures,in_place",
    [
        (1, True),  # the next look at the chat stores it
        (3, False),  # it gets a turn of its own before the handoff
        (4, True),  # nothing had stored it, so the run does
    ],
)
async def test_a_row_that_failed_can_still_join_the_run(
    speaker,
    monkeypatch,
    failures,
    in_place,
):
    ws, store = speaker.console, speaker.console.transcript_store
    ws.model.uses_tool = True
    await speaker.say("start", handoff=True)
    await asyncio.wait_for(ws.model.started.wait(), 5)
    turn = ws.sessions.active_run(CHAT.chat_id).inbox.turn_id
    spoken = "use the blue folder"
    left = fail_row(monkeypatch, store, spoken, failures)
    await speaker.say(spoken)
    assert ("user", spoken) not in rows(ws)
    await hand_over(speaker)
    await speaker.finish()
    await speaker.call.close()
    assert left == [0] and spoken in ws.model.inputs[-1]
    shown = [("user", "start"), ("assistant", "answer 2")]
    shown.insert(1 if in_place else 2, ("user", spoken))
    assert rows(ws) == shown
    (status,) = store._conn.execute(
        "SELECT status FROM transcript_turns WHERE turn_id = ?",
        (turn,),
    ).fetchone()
    assert status == "completed"


@pytest.mark.parametrize("failures", [3, 4, 5])
async def test_a_question_with_a_place_but_no_row_is_not_lost(
    speaker,
    monkeypatch,
    failures,
):
    """It took the place of the answer that plays, in a run that ends."""
    ws = speaker.console
    await speaker.say("start", handoff=True)
    await asyncio.wait_for(ws.model.started.wait(), 5)
    await speaker.talk("reply", "two")
    await speaker.tick()
    question = "one plus one?"
    left = fail_row(monkeypatch, ws.transcript_store, question, failures)
    await speaker.call.event(
        {
            "type": "input.final",
            "turn": question,
            "text": question,
            "generation": 0,
            "before": ["reply"],
        },
    )
    speaker.entries = [
        {"role": "user", "text": question, "sources": [question]},
    ]
    await speaker.finish()
    await hand_over(speaker)
    await speaker.finish()
    await speaker.call.close()
    assert left == [0] and len(ws.requests) == 2
    assert speaker.words() == ["start", question]
    assert rows(ws)[-1] == ("assistant", "answer 2")


@pytest.mark.parametrize(
    "how,record,allowed",
    [
        ("shown", "kept", True),
        ("delegated", "kept", True),
        ("delegated", "without a place", True),  # as stored before
        ("delegated", "lost", False),
        ("typed", "lost", False),
    ],
)
async def test_only_an_applied_correction_needs_a_record_to_fork(
    speaker,
    monkeypatch,
    tmp_path,
    how,
    record,
    allowed,
):
    ws, store = speaker.console, speaker.console.transcript_store
    ws.model.uses_tool = True
    await speaker.say("start", handoff=True)
    await asyncio.wait_for(ws.model.started.wait(), 5)
    inbox = ws.sessions.active_run(CHAT.chat_id).inbox
    turn, agent, commit = inbox.turn_id, inbox.agent, store.commit_turn

    def commit_state(**fields):
        """Do what the workspace does when the turn ends."""
        if fields["turn_id"] == turn:
            state = agent.state.model_dump(mode="json")
            for msg in state["context"]:
                records = msg["metadata"].get(STEERING_HISTORY, {})
                if record == "lost":
                    records.clear()
                for item in records.values():
                    if record == "without a place":
                        del item["metadata"]["qwenpaw_transcript_position"]
            fields["runtime"] = {"state": {"agent": {"state": state}}}
        commit(**fields)

    monkeypatch.setattr(store, "commit_turn", commit_state)
    await speaker.say("the weather is nice", "use the blue folder")
    if how == "delegated":
        await hand_over(speaker)
    elif how == "typed":
        # Nor can a client pass its correction off as a row for display.
        await send_in_console(
            ws,
            "and the red one",
            metadata={"display_only": True},
        )
    await speaker.finish()
    expected = [
        ("user", "start"),
        ("user", "the weather is nice"),
        ("user", "use the blue folder"),
        ("assistant", "answer 2"),
    ]
    if how == "typed":
        expected.insert(3, ("user", "and the red one"))
    assert rows(ws) == expected
    assert store.can_fork_turn(**CHAT.identity, turn_id=turn) is allowed
    fork = {
        "source_path": store.path,
        "source_session_id": CHAT.session_id,
        "source_chat_id": CHAT.chat_id,
        "turn_id": turn,
        "target_session_id": "child",
        "target_user_id": CHAT.user_id,
        "target_channel": "console",
    }
    with closing(TranscriptStore(tmp_path / "child.db")) as child:
        if not allowed:
            with pytest.raises(ValueError, match="consistent runtime"):
                child.fork_completed_turn_from(**fork)
            return
        child.fork_completed_turn_from(**fork)
        page = child.get_page(
            **{**CHAT.identity, "session_id": "child"},
            limit=100,
        )
        texts = [
            m.content[0].text for m in page.messages if m.type == "message"
        ]
        assert texts == [text for _, text in expected]


# Entries of their own. Nothing tells what an utterance or a reply answers.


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


# Answers


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled", None])
def test_run_forwards_only_public_answers_and_retains_status(status):
    turn, answers = followed(PLUGIN.CallState().replies(True))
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

    for row in rows:
        turn.run.events.publish(f"data: {json.dumps(row)}\n\n")
    turn.run.events.close()
    assert turn.done
    assert turn.status == status
    # Keep the public answer and phase, withhold the credential.
    first, second = answers
    assert first == ("", "Looking", "commentary")
    assert 0 < len(second[1]) < len(long)


def test_each_completed_answer_is_checked_independently():
    turn, answers = followed(PLUGIN.CallState().replies(True))
    turn._observe(message("1", "completed", "password=hunter2hunter2"))
    turn._observe(message("2", "completed", "Success"))
    turn._observe(message("3", "completed", "Looking at the token:"))
    turn._observe(message("4", "completed", "Verified. All good."))
    assert [text for _, text, _ in answers] == [
        "Success",
        "Looking at the token:",
        "Verified. All good.",
    ]


def followed(replies):
    """A run whose events the test observes itself, and its answers."""
    answers = []

    turn = ChatTurn(
        SimpleNamespace(events=RunEventStream()),
        lambda *answer: answers.append(answer),
        replies,
    )
    return turn, answers


async def test_only_public_answers_go_to_the_active_request():
    state = PLUGIN.CallState()
    turn, answers = followed(state.replies(False))
    first = Handoff(Speech("user", "a"), "first", event="e1")
    second = Handoff(Speech("user", "b"), "second", event="e2")
    turn._observe(message("0", "completed", "typed before the call"))
    state.handoff("e1", "first")
    turn.join(first)
    turn.unapplied[second.id] = second
    turn._observe(message("1", "in_progress"))
    turn._observe(message("x", "completed", "thinking", type="reasoning"))
    turn._observe(message("x", "completed", "tool", type="plugin_call"))
    state.handoff("e2", "second")
    for _ in range(2):
        turn._observe(message("1", "completed", "begun before"))
    state.handoff("e-c", "third")
    turn.join(Handoff(Speech("user", "c"), "third", event="e-c"))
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
    assert answers[0] == ("second", "begun before", "")
    # That the second one was applied does not replace the third.
    assert answers[1][0] == "third"
    assert len(answers[1][1]) < 2100
    assert len(answers) == 2


async def test_only_an_explicit_phase_is_passed_on():
    state = PLUGIN.CallState()
    turn, answers = followed(state.replies(False))
    state.handoff("e-a", "r")
    turn.join(Handoff(Speech("user", "a"), "r", event="e-a"))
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
        ("r", "Looking.", "commentary"),
        ("r", "Half.", "partial_answer"),
        ("r", "Marked at the start.", "commentary"),
        ("r", "Null.", ""),
        ("r", "Elsewhere.", ""),
    ]
    assert not turn._open


async def test_a_typed_run_forwards_public_answers_until_a_handoff():
    state = PLUGIN.CallState()
    turn, answers = followed(state.replies(True))
    for role in ("tool", "system"):
        turn._observe(message(role, "completed", "private", role=role))
    turn._observe(message("1", "completed", "typed"))
    turn._observe(message("2", "in_progress"))
    state.handoff("e-a", "first")
    turn.join(Handoff(Speech("user", "a"), "first", event="e-a"))
    turn._observe(message("2", "completed", "taken over"))
    turn._observe(message("3", "completed", "spoken"))
    assert answers == [
        ("", "typed", ""),
        ("first", "taken over", ""),
        ("first", "spoken", ""),
    ]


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
    # Nothing goes out before the end, which keeps the phase of the start.
    text = write(turn, "1", "Look", "ing.", phase="commentary")
    assert not answers
    turn._observe(message("1", "completed", text))
    state.handoff("e1", "first")
    text = write(turn, "2", "Half ", "done.")
    assert answers == [("", "Looking.", "commentary")]
    state.handoff("e2", "second")  # it also gets what is half written
    for _ in range(2):
        turn._observe(message("2", "completed", text))
    # No single part of this one shows the credential.
    text = write(turn, "3", "pass", "word=hunter2", "hunter2")
    turn._observe(message("3", "completed", text))
    for ident, status in (("4", "cancelled"), ("5", "failed")):
        text = write(turn, ident, "never finished")
        turn._observe(message(ident, status))
        turn._observe(message(ident, "completed", text))
    write(turn, "6", "cut off by the end")
    turn.run.events.close()
    assert turn.done
    assert not turn._open
    assert answers == [
        ("", "Looking.", "commentary"),
        ("second", "Half done.", ""),
    ]


async def test_the_plugin_learns_only_that_a_public_message_ended():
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
    assert replies.mock_calls == [mock_call.complete("1")]


async def send_in_console(ws, text, metadata=None, **context):
    request = typed(text)
    request.input[0].metadata = metadata
    request.request_context = context
    channel = await ws.channel_manager.get_channel("console")
    envelope = SessionInput.from_request(CHAT.chat_id, request)
    receipt, _ = await receive_channel(ws, channel, envelope, request)
    return receipt


def unfinished_call(ident="draft"):
    return ToolCallBlock(id=ident, name="work", input='{"abandoned-draft":')


@pytest.mark.parametrize(
    "draft",
    [
        [],
        [TextBlock(text="abandoned-draft")],
        [ThinkingBlock(thinking="abandoned-draft")],
        [unfinished_call()],
        # The text ends as thinking follows it, but nothing made it public.
        [TextBlock(text="abandoned-draft"), ThinkingBlock(thinking="more")],
        # The arguments of the first call end as the second one begins.
        [ToolCallBlock(id="one", name="work", input="{}"), unfinished_call()],
    ],
    ids=[
        "waiting",
        "text",
        "thinking",
        "tool-arguments",
        "text-then-thinking",
        "two-tools",
    ],
)
async def test_follow_ups_preempt_only_unfinished_generations(speaker, draft):
    ws, model = speaker.console, speaker.console.model
    if draft:
        model.drafts = 2
        model.draft_blocks = draft
    questions = ["drive-query", "weather-query", "date-query"]
    for question in questions:
        model.started.clear()
        await speaker.say(question, handoff=True, input_source=question)
        await asyncio.wait_for(model.started.wait(), 5)
    assert len(ws.requests) == 1
    assert len(model.inputs) == 3
    assert all(q in model.inputs[-1] for q in questions)
    assert "abandoned-draft" not in model.inputs[-1]
    assert not model.tool_runs
    await speaker.finish()
    await speaker.call.refresh()
    await speaker.call.close()
    assert answered(speaker.call) == [
        ("result", "reply-date-query", "answer 3"),
    ]
    assert speaker.words() == questions
    assert speaker.words("assistant") == ["answer 3"]
    # Neither a draft nor a call that never ran is left in the chat.
    page = ws.transcript_store.get_page(**CHAT.identity, limit=100)
    assert {m.type for m in page.messages} == {"message"}


async def test_follow_ups_keep_what_a_generation_said_in_public(speaker):
    ws, model = speaker.console, speaker.console.model
    model.drafts = 2
    questions = ["drive-query", "weather-query", "date-query"]
    for number, question in enumerate(questions):
        # A tool call ends the text before it, so the caller hears that text.
        model.draft_blocks = [
            TextBlock(text=f"public-{number}"),
            unfinished_call(),
        ]
        model.started.clear()
        await speaker.say(question, handoff=True, input_source=question)
        await asyncio.wait_for(model.started.wait(), 5)
    agent = ws.sessions.active_run(CHAT.chat_id).inbox.agent
    await speaker.finish()
    await speaker.call.refresh()
    await speaker.call.close()
    assert answered(speaker.call) == [
        ("result", "reply-drive-query", "public-0"),
        ("result", "reply-weather-query", "public-1"),
        ("result", "reply-date-query", "answer 3"),
    ]
    # The model reads each text once, before the follow-up that replaced
    # the rest of its generation.
    final = model.inputs[-1]
    spoken = [
        "drive-query",
        "public-0",
        "weather-query",
        "public-1",
        "date-query",
    ]
    assert sorted(spoken, key=final.index) == spoken
    assert final.count("public-0") == final.count("public-1") == 1
    assert model.inputs[1].count("public-0") == 1
    assert "abandoned-draft" not in final and not model.tool_runs
    assert [
        block.text
        for message in agent.state.context
        if message.role == "assistant"
        for block in message.content
        if isinstance(block, TextBlock)
    ] == ["public-0", "public-1", "answer 3"]
    assert speaker.words("assistant") == ["public-0", "public-1", "answer 3"]


@pytest.mark.parametrize("fallback", [False, True])
async def test_follow_up_waits_for_a_stream_that_is_slow_to_close(
    speaker,
    monkeypatch,
    fallback,
):
    monkeypatch.setattr(retry_chat_model, "_STREAM_CLEANUP_TIMEOUT", 0.02)
    ws, model = speaker.console, speaker.console.model
    retrying = RetryChatModel(model, retry_config=RetryConfig(enabled=False))
    ws.agent_model = retrying
    if fallback:
        # The active model resets to primary when the stream is interrupted.
        class Unavailable(Model):
            async def __call__(self, *args, **kwargs):
                raise TimeoutError("primary unavailable")

        primary = Unavailable()
        primary.model = "unavailable"
        ws.agent_model = FallbackChatModel([primary, retrying])
    model.drafts, model.draft_blocks = 1, [TextBlock(text="abandoned-draft")]
    model.closing = 0.2
    try:
        await speaker.say("drive-query", handoff=True)
        await asyncio.wait_for(model.started.wait(), 5)
        model.started.clear()
        await speaker.say("weather-query", handoff=True)
        async with asyncio.timeout(5):
            # The read outlives its bound, so the model refuses new calls.
            while not retrying._pending_provider_cleanup_tasks:
                await asyncio.sleep(0.005)
            await model.started.wait()
        await speaker.finish()
    finally:
        _limiters.clear()
    await speaker.call.refresh()
    await speaker.call.close()
    assert len(model.inputs) == 2 and "weather-query" in model.inputs[1]
    assert answered(speaker.call) == [
        ("result", "reply-weather-query", "answer 2"),
    ]


async def test_only_a_usable_follow_up_cuts_a_reply_short(console):
    model = console.model
    await send_in_console(console, "check capacity")
    await asyncio.wait_for(model.started.wait(), 5)
    earlier = await send_in_console(console, "typed before the call")
    speaker = Speaker(console)
    await speaker.dialogue.mirror_typed()
    request = typed("typed during the call")
    request.input[0].content.append(TextContent(text=""))
    channel = await console.channel_manager.get_channel("console")
    envelope = SessionInput.from_request(CHAT.chat_id, request)
    unusable, _ = await receive_channel(console, channel, envelope, request)
    async with asyncio.timeout(5):
        while unusable.status == "pending":
            await asyncio.sleep(0.01)
    assert unusable.reason == "unsupported_content"
    # The earlier input did not ask to interrupt. It keeps its boundary.
    assert earlier.status == "pending"
    await speaker.finish()
    await speaker.call.close()
    assert earlier.status == "applied"
    assert speaker.words("assistant") == ["answer 1", "answer 2"]


async def test_typed_follow_up_during_a_call_preempts_a_draft(speaker):
    ws, model = speaker.console, speaker.console.model
    model.drafts = 1
    model.draft_blocks = [TextBlock(text="abandoned-draft")]
    first = await send_in_console(ws, "check capacity")
    await asyncio.wait_for(model.started.wait(), 5)
    model.started.clear()
    second = await send_in_console(ws, "including free space")
    await asyncio.wait_for(model.started.wait(), 5)
    assert second.run_id == first.run_id and second.status == "applied"
    assert "including free space" in model.inputs[-1]
    await speaker.finish()
    await speaker.call.refresh()
    await speaker.call.close()
    assert answered(speaker.call) == [("standalone", "", "answer 2")]
    assert speaker.words("assistant") == ["answer 2"]


async def test_typed_follow_up_after_hangup_keeps_the_text_boundary(speaker):
    ws = speaker.console
    first = await send_in_console(ws, "check capacity")
    await asyncio.wait_for(ws.model.started.wait(), 5)
    await speaker.call.close()
    second = await send_in_console(ws, "including free space")
    await speaker.finish()
    assert second.run_id == first.run_id and second.status == "applied"
    assert speaker.words("assistant") == ["answer 1", "answer 2"]
    assert not answered(speaker.call)


async def test_typed_start_and_follow_up_use_live_events_only(speaker):
    ws = speaker.console
    ws.model.uses_tool = True
    first = await send_in_console(ws, "check capacity")
    assert first.disposition == "started"
    await asyncio.wait_for(ws.model.started.wait(), 5)
    second = await send_in_console(ws, "including free space")
    assert second.disposition == "steer_accepted"
    assert second.run_id == first.run_id
    await speaker.finish()
    await speaker.call.refresh()
    calls = speaker.call.worker.call.await_args_list
    assert [c.args[0] for c in calls] == ["voice.feedback"]
    assert answered(speaker.call) == [("standalone", "", "answer 2")]
    await speaker.call.close()
    assert not ws.sessions._input_observers
    assert [t for role, t in rows(ws) if role == "user"] == [
        "check capacity",
        "including free space",
    ]


async def test_voice_does_not_join_an_automated_run(speaker):
    ws = speaker.console
    original = await send_in_console(ws, "scheduled", source="cron")
    await asyncio.wait_for(ws.model.started.wait(), 5)
    assert speaker.dialogue.turn is None
    await speaker.say("mine", handoff=True)
    assert len(ws.requests) == 1
    (receipt,) = speaker.dialogue._receipts.values()
    assert receipt.disposition == "followup_queued"
    await speaker.finish()
    assert receipt.run_id != original.run_id
    assert len(ws.requests) == 2 and "mine" not in ws.model.inputs[0]
    await speaker.call.refresh()
    assert answered(speaker.call) == [("result", "reply-mine", "answer 2")]
    await speaker.call.close()


async def qwenpaw_chat_with_external_default(ws):
    ws.config.backend = "codex"
    chat = await ws.chat_manager.get_chat(CHAT.chat_id)
    chat.source = "chat"
    chat.meta = {"runtime_context": {"backend": "qwenpaw"}}
    ws.session = None
    ws.chat_harness = Workspace.chat_harness.__get__(ws)
    ws.backend_runtime = SimpleNamespace(approval_capabilities=lambda _: None)
    return chat


@pytest.mark.parametrize(
    "available, expected",
    [(True, "JEV"), (False, "STRICT")],
)
async def test_voice_checks_inherited_approval_on_the_chat_harness(
    speaker,
    monkeypatch,
    available,
    expected,
):
    ws = speaker.console
    await qwenpaw_chat_with_external_default(ws)
    ws.agent_id = CHAT.agent_id
    ws.config.decision_model = None
    monkeypatch.setattr(
        "qwenpaw.app.voice_dialogue.load_agent_config",
        lambda _: ws.config,
    )
    resolve = Mock(return_value=(Mock(), "reviewer"))
    if not available:
        resolve.side_effect = TypeSafeEvaluationError("No decision model")
    monkeypatch.setattr(
        "qwenpaw.services.session_thinking.resolve_decision_model",
        resolve,
    )
    await speaker.call.control(
        {"type": "session.settings", "approval_level": "JEV"},
    )
    await speaker.say("check the disk", handoff=True)
    await speaker.finish()
    await speaker.call.close()
    (request,) = ws.requests
    assert request.request_context["approval_level"] == expected


@pytest.mark.parametrize("changed", ["harness", "approval", None])
async def test_voice_rechecks_the_chat_at_registration(speaker, changed):
    ws = speaker.console
    chat = await qwenpaw_chat_with_external_default(ws)
    runtime = chat.meta["runtime_context"]
    runtime["harness_settings"] = {"qwenpaw": {"approval_preset": "STRICT"}}
    speaker.dialogue.chat = replace(CHAT, expected_approval="STRICT")
    admit = ws.sessions.admit
    results = []

    async def change_then_admit(work, **kwargs):
        if changed == "harness":
            runtime["backend"] = "codex"
        elif changed == "approval":
            runtime["harness_settings"]["qwenpaw"]["approval_preset"] = "AUTO"
        receipt, queue = await admit(work, **kwargs)
        results.append(receipt)
        return receipt, queue

    ws.sessions.admit = change_then_admit
    await speaker.say("important request", handoff=True)
    (receipt,) = results
    if changed is None:
        assert receipt.disposition == "started"
        await asyncio.wait_for(ws.model.started.wait(), 5)
        await speaker.say("check the disk too", handoff=True)
        await speaker.finish()
        assert results[1].run_id == receipt.run_id
        assert results[1].status == "applied"
        (request,) = ws.requests
        assert request.request_context["expected_session_backend"] == "qwenpaw"
        assert request.request_context["expected_approval"] == "STRICT"
    else:
        assert receipt.reason == "authorization_changed"
        assert not ws.requests
    await speaker.call.close()


async def test_hangup_detaches_from_an_active_console_run(speaker):
    ws = speaker.console
    await speaker.say("continue", handoff=True)
    await asyncio.wait_for(ws.model.started.wait(), 5)
    run = ws.sessions.active_run(CHAT.chat_id)
    await speaker.call.close()
    assert not run.events.queues and not run.events.observers
    assert ws.sessions.active_run(CHAT.chat_id) is run
    await speaker.finish()
    assert rows(ws) == [("user", "continue"), ("assistant", "answer 1")]


def test_authored_input_cannot_set_host_model_text():
    original = typed("question").input[0]
    prepared = ModelInput.prepare(original, "private delegation", True)
    assert "private delegation" not in prepared.model_dump_json()
    assert (
        _request_input_to_msgs([prepared])[0].get_text_content()
        == "private delegation"
    )
    incoming = Message.model_validate(
        {
            **prepared.model_dump(),
            "_model_text": "injected",
            "_recorded": True,
        },
    )
    assert (
        _request_input_to_msgs([incoming])[0].get_text_content() == "question"
    )


async def test_background_between_two_inputs_in_a_tool_wait(speaker):
    ws = speaker.console
    ws.model.uses_tool = True
    await speaker.say("start work", handoff=True)
    await asyncio.wait_for(ws.model.started.wait(), 5)
    await speaker.say("first correction", handoff=True)
    await speaker.say("between requests")
    await speaker.chunk()
    await speaker.say("second correction", handoff=True)
    await speaker.finish()
    prompt = ws.model.inputs[-1]
    assert (
        prompt.index("first correction")
        < prompt.index("between requests")
        < prompt.index("second correction")
    )
    assert prompt.count("between requests") == 1
    await speaker.call.close()


@pytest.mark.parametrize("hangup", [True, False], ids=["tail", "chunk"])
async def test_background_does_not_consume_live_speech(speaker, hangup):
    ws = speaker.console
    ws.model.uses_tool = True
    await send_in_console(ws, "background work", _background_task_id="task1")
    await asyncio.wait_for(ws.model.started.wait(), 5)
    assert speaker.dialogue.turn is None
    await speaker.say("user-only-detail")
    if hangup:
        await speaker.call.close()
    else:
        await speaker.chunk()
    await speaker.finish()
    if not hangup:
        await speaker.call.close()
    assert len(ws.requests) == 1 and len(ws.model.inputs) == 2
    assert "user-only-detail" not in ws.model.inputs[-1]


async def test_notification_commit_preserves_the_tail(console):
    # task_notification_delivery uses a preemptible run without a RunInbox.
    request = _build_request([{"task_id": "t1"}], **CHAT.identity)
    store = console.transcript_store
    started = asyncio.Event()
    release = asyncio.Event()

    async def stream(payload):
        recorder = TranscriptRecorder(store=store, request=payload)
        await recorder.start()
        state = {"agent": {"state": AgentState().model_dump(mode="json")}}
        payload.request_context[TURN_COMMIT_KEY]["runtime"] = {"state": state}
        started.set()
        await release.wait()
        await recorder.finish("completed")
        yield 'data: {"object": "response", "status": "completed"}\n\n'

    work = RunRequest(
        request,
        stream,
        console,
        "console",
        console.chat_manager.mark_chat_finished,
        envelope=SessionInput.from_request(CHAT.chat_id, request),
        preemptible=True,
    )
    receipt, _ = await console.sessions.admit(work, start_only=True)
    assert receipt.disposition == "started"
    run = console.sessions.active_run(CHAT.chat_id)
    try:
        await asyncio.wait_for(started.wait(), 5)
        assert run.inbox is None
        assert await CHAT.append_context(console, "test-tail")
        assert history_messages(console) == ["test-tail"]
    finally:
        release.set()
        await asyncio.wait_for(run.wait(), 5)
    assert history_messages(console) == ["test-tail"]


@pytest.mark.parametrize(
    "attached_late",
    [False, True],
    ids=["before-task", "during-task"],
)
async def test_new_typed_correction_is_forwarded(console, attached_late):
    console.model.uses_tool = True
    s = Speaker(console)
    if not attached_late:
        await s.dialogue.mirror_typed()
    await send_in_console(console, "prior")
    await asyncio.wait_for(console.model.started.wait(), 5)
    if attached_late:
        await s.dialogue.mirror_typed()
    receipt = await send_in_console(console, "a new typed correction")
    assert receipt.disposition == "steer_accepted"
    await s.finish()
    await s.call.refresh()
    await s.call.close()
    assert receipt.status == "applied"
    assert "a new typed correction" in console.model.inputs[-1]
    assert answered(s.call) == [("standalone", "", "answer 2")]


# Requests that wait, and runs that read them


@pytest.fixture
async def outcomes(console):
    """Let the workspace report how each run ended, as it does in the app."""
    channel = await console.channel_manager.get_channel("console")
    console._stream_query = channel._process
    channel._process = partial(Workspace._stream_as_writer, console)


@pytest.mark.usefixtures("outcomes")
async def test_an_utterance_from_before_a_typed_run_can_join_it(speaker):
    """It is an entry of its own already, so the run must not store it."""
    ws = speaker.console
    ws.model.uses_tool = True
    spoken = "use the blue folder"
    await speaker.say(spoken)
    typed_input = await send_in_console(ws, "list the files")
    await asyncio.wait_for(ws.model.started.wait(), 5)
    run, lines = ws.sessions.active_run(CHAT.chat_id), []
    run.events.observe(lines.append)
    event = {"event_id": "e", "reply": "r", "generation": 0}
    await speaker.call.event({"type": "delegation", **event})
    entries = {"missing": False, "entries": speaker.entries}
    await speaker.call.event({"type": "handoff", **entries, **event})
    # Both corrections will be applied in the same batch after the tool.
    correction = "include hidden files"
    await send_in_console(ws, correction)
    await speaker.finish()
    await speaker.call.refresh()
    await speaker.call.close()
    assert spoken in ws.model.inputs[-1]
    assert rows(ws) == [
        ("user", spoken),
        ("user", "list the files"),
        ("user", correction),
        ("assistant", "answer 2"),
    ]
    assert answered(speaker.call) == [("result", "r", "answer 2")]
    assert typed_input.status == "completed"
    events = [json.loads(line[6:]) for line in lines if line]
    assert events[-1]["status"] == "completed"
    # The live view orders the two corrections as the run read them.
    users = [
        e
        for e in events
        if e.get("object") == "message" and e.get("role") == "user"
    ]
    assert [e["content"][0]["text"] for e in users] == [spoken, correction]
    shown, typed = [
        e["metadata"]["qwenpaw_transcript_position"] for e in users
    ]
    (answer,) = [
        o["metadata"]["qwenpaw_transcript_position"]
        for o in events[-1]["output"]
        if o["type"] == "message" and o["role"] == "assistant"
    ]
    assert shown["turn_id"] == typed["turn_id"] == answer["turn_id"]
    assert shown["ordinal"] < typed["ordinal"] < answer["ordinal"]


@pytest.mark.usefixtures("outcomes")
async def test_a_request_the_run_did_not_read_is_answered_by_the_next(speaker):
    ws = speaker.console
    first = await send_in_console(ws, "first")
    await asyncio.wait_for(ws.model.started.wait(), 5)
    run = ws.sessions.active_run(CHAT.chat_id)
    run.inbox.agent.react_config.max_iters = 1  # it has no step left
    await speaker.say("second", handoff=True)
    (receipt,) = speaker.dialogue._receipts.values()
    assert receipt.disposition == "steer_accepted"
    await speaker.finish()
    await speaker.call.refresh()
    assert receipt.run_id != first.run_id and receipt.status == "completed"
    assert "second" in ws.model.inputs[-1]
    assert ("result", "reply-second", "answer 2") in answered(speaker.call)
    # That run was the last one that could answer it.
    await send_in_console(ws, "third")
    await speaker.finish()
    await speaker.call.refresh()
    assert answered(speaker.call)[-1] == ("standalone", "", "answer 3")
    await speaker.call.close()


async def test_a_burst_of_run_events_does_not_lose_the_answer(speaker):
    ws = speaker.console
    await speaker.say("read the file", handoff=True)
    await asyncio.wait_for(ws.model.started.wait(), 5)
    run = ws.sessions.active_run(CHAT.chat_id)
    content = {"object": "content", "msg_id": "m", "type": "text"}
    line = f"data: {json.dumps({**content, 'delta': True, 'text': 'x'})}\n\n"
    for _ in range(run.events.max_events + 1):
        run.events.publish(line)
    await speaker.tick()
    assert not speaker.dialogue.turn.done
    await speaker.finish()
    await speaker.call.refresh()
    await speaker.call.close()
    assert answered(speaker.call) == [
        ("result", "reply-read the file", "answer 1"),
    ]


async def test_run_event_observers_are_told_of_the_end_once():
    events, seen = RunEventStream(), []

    def fail(_):
        raise ValueError

    events.observe(fail)  # which is nothing to the others
    events.observe(seen.append)
    left = []
    events.observe(left.append)()  # stopped at once
    events.publish("a")
    events.close()
    assert seen == ["a", None] and not left and not events.observers
    events.observe(seen.append)
    assert seen == ["a", None, None] and not events.observers


async def test_muted_speech_asks_for_nothing_after_the_hang_up(speaker):
    ws = speaker.console
    await speaker.say("use the blue folder")
    await speaker.call.control({"type": "input.discard"})
    await speaker.call.close()
    assert not ws.requests
    await send_in_console(ws, "What time is it?")
    await speaker.finish()
    (prompt,) = ws.model.inputs
    assert "user: use the blue folder" in prompt
    assert "background only and not a request" in prompt
    assert "unless the transcript" not in prompt


async def waiting_corrections(speaker):
    """Two that the run has accepted, each said after something else."""
    ws = speaker.console
    ws.model.uses_tool = True
    await speaker.say("begin the task", handoff=True)
    await asyncio.wait_for(ws.model.started.wait(), 5)
    await speaker.say("the blue folder is mine")
    await speaker.say("delete the drafts", handoff=True)
    await speaker.say("the red one is shared")
    await speaker.say("empty the bin", handoff=True)
    waiting = ws.sessions.console_queue(
        await ws.chat_manager.get_chat(CHAT.chat_id),
    )
    assert len(waiting) == 2
    return [item.receipt for item in waiting]


async def next_prompt(speaker):
    await speaker.say("what is left?", handoff=True)
    await speaker.finish()
    await speaker.call.close()
    return speaker.console.model.inputs[-1]


async def test_withdrawal_preserves_spoken_order_around_background(speaker):
    ws = speaker.console
    _, second = await waiting_corrections(speaker)
    await speaker.say("the archive is shared")
    await speaker.chunk()
    await speaker.say("keep the archive", handoff=True)
    chat = await ws.chat_manager.get_chat(CHAT.chat_id)
    ws.sessions.withdraw_console_input(chat, second.input_id, discard=True)
    await speaker.finish()
    await speaker.call.close()

    prompt = ws.model.inputs[-1]
    assert "empty the bin" not in prompt
    assert prompt.count("the archive is shared") == 1
    assert (
        prompt.index("delete the drafts")
        < prompt.index("the archive is shared")
        < prompt.index("keep the archive")
    )


@pytest.mark.parametrize("how", ["clear", "delete", "edit", "reversed"])
async def test_a_removed_request_stays_out_and_the_rest_in_order(speaker, how):
    """At once, or one by one with a look at the receipts in between."""
    ws = speaker.console
    receipts = await waiting_corrections(speaker)
    if how == "clear":
        assert len(await ws.sessions.clear_console_queue(CHAT.chat_id)) == 2
        await speaker.call.refresh()
    else:
        chat = await ws.chat_manager.get_chat(CHAT.chat_id)
        for receipt in receipts[:: -1 if how == "reversed" else 1]:
            _, removed = ws.sessions.withdraw_console_input(
                chat,
                receipt.input_id,
                discard=how != "edit",
            )
            assert removed
            await speaker.call.refresh()
    # A confirmed removal is not an uncertain submission.
    assert not any(
        call.args[0]["type"] == "notice"
        for call in speaker.call.socket.send_json.await_args_list
    )
    prompt = await next_prompt(speaker)
    # The queue showed only the requests, so only these were removed.
    assert "delete the drafts" not in prompt
    assert "empty the bin" not in prompt
    kept = (
        "the blue folder is mine",
        "the red one is shared",
        "what is left?",
    )
    assert all(prompt.count(text) == 1 for text in kept[:2])
    places = [prompt.index(text) for text in kept]
    assert places == sorted(places)


async def test_one_removed_request_leaves_the_other(speaker):
    ws = speaker.console
    first, _ = await waiting_corrections(speaker)
    chat = await ws.chat_manager.get_chat(CHAT.chat_id)
    ws.sessions.withdraw_console_input(chat, first.input_id, discard=True)
    prompt = await next_prompt(speaker)
    assert "delete the drafts" not in prompt
    kept = [
        "the red one is shared",
        "empty the bin",
        "the blue folder is mine",  # background of the last request
        "what is left?",
    ]
    places = [prompt.index(text) for text in kept]
    assert places == sorted(places)


@pytest.mark.parametrize("how", ["delete", "edit", "failed"])
async def test_a_request_lost_while_hanging_up_leaves_its_background(
    speaker,
    monkeypatch,
    how,
):
    """No refresh follows, and the last captions are still being written."""
    ws = speaker.console
    first, _ = await waiting_corrections(speaker)
    chat = await ws.chat_manager.get_chat(CHAT.chat_id)
    inbox = ws.sessions.active_run(CHAT.chat_id).inbox
    store = speaker.dialogue.store

    async def slow_store(final=False):
        await store(final)
        if how == "failed":
            inbox._reject_input(first.input_id, "authorization_unavailable")
        else:
            ws.sessions.withdraw_console_input(
                chat,
                first.input_id,
                discard=how == "delete",
            )

    monkeypatch.setattr(speaker.dialogue, "store", slow_store)
    await speaker.call.close()
    await speaker.finish()
    # Without a matched utterance, <input> repeats the whole delta.
    prompt = re.sub(
        r"(?ms)^  <input>.*?</input>",
        "",
        ws.model.inputs[-1],
    )
    # The other request still waits, so only the run delivers its words.
    counts = {
        "the blue folder is mine": 1,
        "delete the drafts": int(how == "failed"),
        "the red one is shared": 1,
        "empty the bin": 1,
    }
    assert {text: prompt.count(text) for text in counts} == counts


@pytest.mark.parametrize("step", [1, -1], ids=["forward", "backward"])
async def test_requests_that_failed_come_back_in_spoken_order(speaker, step):
    """Nobody removed them, so the next request still gets their words."""
    ws = speaker.console
    receipts = await waiting_corrections(speaker)
    inbox = ws.sessions.active_run(CHAT.chat_id).inbox
    for receipt in receipts[::step]:
        inbox._reject_input(receipt.input_id, "authorization_unavailable")
        await speaker.call.refresh()
    prompt = await next_prompt(speaker)
    said = [
        "the blue folder is mine",
        "delete the drafts",
        "the red one is shared",
        "empty the bin",
        "what is left?",
    ]
    places = [prompt.index(text) for text in said]
    assert places == sorted(places)
