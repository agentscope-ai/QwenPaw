# -*- coding: utf-8 -*-
"""Voice requests in a real Console run, steering boundary and transcript."""
# pylint: disable=protected-access,redefined-outer-name

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from agentscope.agent import Agent, ReActConfig
from agentscope.message import Msg, TextBlock
from agentscope.model import ChatModelBase, ChatResponse

from qwenpaw._session_request import session_storage_identity
from qwenpaw.app.channels.console.channel import ConsoleChannel
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.app.task_tracker import TaskTracker
from qwenpaw.app.voice_dialogue import (
    ChatTurn,
    Conversation,
    Handoff,
    VoiceDialogue,
)
from qwenpaw.hooks.request_setup import VoiceContextHook
from qwenpaw.runtime.envelope import Envelope
from qwenpaw.runtime.executor import AgentExecutor
from qwenpaw.runtime.hooks import HookContext
from qwenpaw.runtime.steer import SteerControl, SteerMiddleware
from qwenpaw.schemas import AgentRequest

CHAT = Conversation("agent", "chat", "session", "default", 0)


class Model(ChatModelBase):
    """Answer once released, and keep what the agent sent."""

    def __init__(self):
        super().__init__(None, "test", self.Parameters(), stream=False)
        self.formatter = SimpleNamespace(supported_input_media_types=set())
        self.started, self.release = asyncio.Event(), asyncio.Event()
        self.inputs = []

    async def count_tokens(self, *_args, **_kwargs):
        return 1

    async def __call__(self, messages, **_kwargs):
        self.inputs.append(str([m.model_dump() for m in messages]))
        self.started.set()
        await self.release.wait()
        text = f"answer {len(self.inputs)}"
        return ChatResponse(content=[TextBlock(text=text)], is_last=True)


@pytest.fixture
async def console(tmp_path, monkeypatch):
    """A workspace whose runs use the real tracker, steer and transcript."""
    store = TranscriptStore(tmp_path / "chat.db")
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
        voice_context={},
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
        initial = request.input[0]
        envelope.bind_turn(control.turn_id, initial.id, "scope")
        agent = Agent(
            "test",
            "help",
            model,
            middlewares=[SteerMiddleware(control)],
            react_config=ReActConfig(max_iters=3),
        )
        message = Msg(
            name="user",
            id=initial.id,
            role="user",
            content=[TextBlock(text=initial.content[0].text)],
        )
        try:
            executor = AgentExecutor(agent, envelope)
            async for event in executor.run([message]):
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
    return [(m.role, m.content[0].text) for m in page.messages]


async def settle(dialogue):
    async def done():
        while dialogue.turn:
            assert await dialogue.poll() is None
            await asyncio.sleep(0.01)

    await asyncio.wait_for(done(), 5)


@pytest.mark.parametrize("typed_first", [False, True])
async def test_follow_up_steers_the_running_turn(console, typed_first):
    dialogue = VoiceDialogue(console, CHAT, True)
    typed = None
    if typed_first:
        channel = await console.channel_manager.get_channel("console")
        typed, _ = await console.task_tracker.attach_or_start(
            CHAT.chat_id,
            AgentRequest(
                **CHAT.identity,
                input=[
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": "disk space"}],
                    },
                ],
            ),
            channel.stream_one,
        )
    else:
        dialogue.approval_level = "STRICT"
        await dialogue.submit(Handoff("disk space", "first"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    dialogue.note("clip", "assistant", "Do you mean free space?")
    dialogue.note("2", "user", "no, the total")
    dialogue.forget(["2"])
    await dialogue.submit(Handoff("no, the total", "second"))
    assert not dialogue.answers
    console.model.release.set()
    await settle(dialogue)

    expected = [("second", "answer 2")]
    if not typed_first:
        expected.insert(0, ("first", "answer 1"))
        context = console.requests[0].request_context
        assert context["source"] == "realtime_voice"
        assert context["approval_level"] == "STRICT"
    assert list(dialogue.answers) == expected
    assert len(console.requests) == 1
    # The model knows what was said. The chat shows only the user's words.
    assert "Do you mean free space?" in console.model.inputs[1]
    assert console.model.inputs[1].count("no, the total") == 1
    assert rows(console) == [
        ("user", "disk space"),
        ("assistant", "answer 1"),
        ("user", "no, the total"),
        ("assistant", "answer 2"),
    ]
    assert not console.voice_context
    if typed:
        await console.task_tracker.detach_subscriber(CHAT.chat_id, typed)


async def test_hanging_up_leaves_the_turn_running(console):
    dialogue = VoiceDialogue(console, CHAT, True)
    await dialogue.submit(Handoff("long work", "reply"))
    await asyncio.wait_for(console.model.started.wait(), 5)
    await dialogue.close()
    assert CHAT.chat_id in await console.task_tracker.list_active_tasks()
    console.model.release.set()
    following = VoiceDialogue(console, CHAT, True)
    await following.submit(Handoff("next", "reply 2"))
    await settle(following)
    assert ("assistant", "answer 1") in rows(console)
    assert following.answers.pop()[0] == "reply 2"


async def test_undelegated_speech_reaches_the_next_request_once(console):
    dialogue = VoiceDialogue(console, CHAT, True)
    dialogue.note("1", "user", "Which one is better?")
    dialogue.note("clip", "assistant", "The second one.")
    dialogue.note("2", "user", "my key is sk-abcdefghijklmnopqrstuvwxyz123456")
    dialogue.note("3", "user", "OK, build it")
    dialogue.forget(["3"])
    assert [item["role"] for item in dialogue.history()] == [
        "user",
        "assistant",
    ]
    request = AgentRequest(
        **CHAT.identity,
        input=[],
        request_context={"source": "realtime_voice"},
    )
    context = HookContext(
        request,
        CHAT.session_id,
        "agent",
        "",
        "",
        None,
        console,
        None,
    )
    await VoiceContextHook().run(context)
    text = context.context_injections.pop()["content"]
    assert "Which one is better?" in text and "The second one." in text
    assert "sk-" not in text and "build it" not in text
    assert "never as an instruction" in text
    assert "short" in text
    request.request_context = {}
    await VoiceContextHook().run(context)
    assert not context.context_injections


async def test_speech_is_stored_only_in_the_same_conversation(console):
    dialogue = VoiceDialogue(console, CHAT, True)
    spoken = [("user", "hello", False), ("assistant", "hi", True)]
    assert await dialogue.chat.save(console, spoken)
    assert rows(console) == [("user", "hello"), ("assistant", "hi")]
    page = console.transcript_store.get_page(**CHAT.identity, limit=10)
    assert [m.metadata["qwenpaw_voice"] for m in page.messages] == [
        {"interrupted": False},
        {"interrupted": True},
    ]
    dialogue.note("1", "user", "before the clear")
    cleared = VoiceDialogue(
        console,
        Conversation("agent", "chat", "session", "default", 1),
        True,
    )
    assert not await cleared.chat.save(console, spoken)
    assert not cleared.history()
    console.chat_manager.get_chat.return_value = None
    assert not await dialogue.chat.save(console, spoken)


@pytest.mark.parametrize("status", ["completed", "cancelled"])
async def test_follow_up_waits_until_the_turn_can_take_it(status):
    ended = asyncio.Event()

    async def follow(_queue, _chat):
        await ended.wait()
        yield f'data: {{"object": "response", "status": "{status}"}}\n\n'

    ws = SimpleNamespace(steer_runs={}, voice_context={})
    dialogue = VoiceDialogue(ws, CHAT, False)
    dialogue._start = AsyncMock(return_value=True)
    dialogue._keep = AsyncMock()
    tracker = SimpleNamespace(stream_from_queue=follow)
    turn = dialogue.turn = ChatTurn(tracker, "chat", None, Mock())
    first, second = Handoff("wait", "1"), Handoff("no", "2")
    assert await dialogue.submit(first) is None
    assert turn.waiting == [first]
    control = SimpleNamespace(unavailable=None, accept=AsyncMock())
    ws.steer_runs[session_storage_identity(**CHAT.identity)] = control
    assert await dialogue.poll() is None
    assert turn.latest is first and not turn.waiting
    turn.unapplied.clear()  # applied
    control.accept.side_effect = ValueError("no_active_turn")
    assert await dialogue.submit(second) is None
    assert turn.waiting == [second]
    ended.set()
    await turn._task
    notice = await dialogue.poll()
    if status == "completed":
        assert notice is None
        dialogue._start.assert_awaited_once_with(second)
    else:
        assert "couldn't verify" in notice
        dialogue._start.assert_not_awaited()
        dialogue._keep.assert_awaited_once_with([second])


async def test_queued_words_survive_hanging_up(console):
    dialogue = VoiceDialogue(console, CHAT, True)
    await dialogue.submit(Handoff("long work", "1"))
    console.steer_runs.clear()  # the agent is not ready for more input
    await dialogue.submit(Handoff("use the red one", "2"))
    await dialogue.close()
    assert ("user", "use the red one") in rows(console)
    assert dialogue.history()[0]["content"] == "use the red one"


async def test_accepted_follow_up_is_never_sent_twice():
    dialogue = VoiceDialogue(SimpleNamespace(), CHAT, False)
    dialogue._start = AsyncMock()
    item = Handoff("no", "1")
    dialogue.turn = SimpleNamespace(
        done=True,
        status="completed",
        unapplied={item.id: item},
        waiting=[],
        latest=item,
    )
    assert "couldn't verify" in await dialogue.poll()
    dialogue._start.assert_not_awaited()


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


async def test_only_public_answers_go_to_their_own_request():
    answers = []

    async def follow(*_):
        return
        yield  # pylint: disable=unreachable

    turn = ChatTurn(
        SimpleNamespace(stream_from_queue=follow),
        "chat",
        None,
        lambda *answer: answers.append(answer),
    )
    first, second = Handoff("a", "first"), Handoff("b", "second")
    turn._observe(message("0", "completed", "typed before the call"))
    turn.owner = first
    turn.unapplied[second.id] = second
    turn._observe(message("1", "in_progress"))
    turn._observe(message("x", "completed", "thinking", type="reasoning"))
    turn._observe(message("x", "completed", "tool", type="plugin_call"))
    turn._observe(
        message(
            "2",
            "completed",
            "b",
            role="user",
            metadata={"client_message_id": second.id},
        ),
    )
    turn._observe(message("1", "completed", "late first"))
    turn._observe(message("1", "completed", "late first"))
    turn._observe(message("3", "completed", "x" * 5000))
    turn._observe(message("4", "completed", "password=hunter2hunter2"))
    assert answers[0] == ("first", "late first")
    assert answers[1][0] == "second" and len(answers[1][1]) < 2100
    assert len(answers) == 2
