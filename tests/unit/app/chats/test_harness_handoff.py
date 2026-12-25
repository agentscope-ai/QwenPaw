# -*- coding: utf-8 -*-
"""The quoted-history handoff between Harnesses and its recall handles."""

import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentscope.message import Msg

from qwenpaw.agents.utils.message_processing import _format_uploaded_file_hint
from qwenpaw.app.chats.harness_history import (
    HANDOFF_BUDGET_BYTES,
    HANDOFF_HEADER_LIMIT,
    HANDOFF_ITEM_HEAD_LIMIT,
    budget_for_window,
)
from qwenpaw.app.chats.session import DatabaseSession
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.runtime.backends.handoff import build_handoff
from qwenpaw.runtime.hooks import HookAction, HookResult
from qwenpaw.runtime.phases import Phase
from qwenpaw.runtime.runtime import AgentBuilder, Runtime
from qwenpaw.schemas import (
    AgentRequest,
    FileContent,
    ImageContent,
    MessageType,
)
from tests.unit.app.harness_chat import (
    CHAT,
    HarnessChat,
    called,
    fork,
    returned,
    said,
)

HEAD = re.compile(r"— seq=(#\d+\.\d+\.\d+) (role=\w+(?: [a-z]+=[\w.-]+)*)")
SEAM = "═══════════════ END OF ARCHIVED HISTORY ═══════════════"
LIVE = (
    "The CURRENT LIVE TURN is the message that follows this block. "
    "Answer the USER message there."
)
LEFT_OUT = re.compile(
    r"(\d+) more records? of these turns (?:is|are) not shown below",
)


def parse(packet):
    """Split a text handoff into its note, records and closing lines."""
    header, _, rest = packet.partition("\n\n")
    body, marker, footer = rest.rpartition(SEAM)
    assert marker
    records = []
    for line in body.split("\n"):
        head = HEAD.fullmatch(line)
        if head:
            records.append((head[1], head[2].split(" "), []))
        elif records:
            records[-1][2].append(line)
    records = [(*head, "\n".join(text).strip("\n")) for *head, text in records]
    return header + "\n", records, marker + footer


def order(ref):
    return tuple(map(int, ref[1:].split(".")))


@pytest.fixture(name="chat")
def make_chat(tmp_path):
    chat = HarnessChat(tmp_path)
    yield chat
    chat.catalog.close()


def test_records_are_chosen_in_the_documented_order(chat):
    tool = "mcp__inventory__" + "read_warehouse_records_" * 5
    chat.write("t1", "codex", "FIRST-USER 请比较两个方案。", "ANSWER-1")
    for n in range(2, 10):
        chat.write(
            f"t{n}",
            "codex",
            f"USER-{n} 继续核对。",
            called(tool, {"n": n}, f"k{n}"),
            returned(tool, f"OUTPUT-{n} " + "x" * 300, f"k{n}"),
            f"ANSWER-{n} " + "y" * 200,
        )
    chat.write("t10", "codex", "LAST-USER 用第二个方案。", "LAST-ANSWER")

    # Room for the three anchors and little else: the newest questions.
    tight = chat.public_handoff(budget=1792)
    texts = [text for _, _, text in parse(tight)[1]]
    assert texts[0].startswith("FIRST-USER") and "LAST-USER" in texts[-2]
    assert texts[-1] == "LAST-ANSWER"
    middle = [text[:6] for text in texts[1:-2]]
    assert middle == [f"USER-{n}" for n in range(10 - len(middle), 10)]

    # Room for every user message, not for every tool result and answer.
    wider = chat.public_handoff(budget=5120)
    header, records, footer = parse(wider)
    assert len(tight.encode()) <= 1792 and len(wider.encode()) <= 5120
    # The note, the records and the seam sit in one block. The user's own
    # message follows it without a label.
    assert wider.startswith("<system-info>\n[chat history] ")
    assert footer == f"{SEAM}\n\n{LIVE}\n</system-info>\n\n"
    assert len(header.encode()) <= HANDOFF_HEADER_LIMIT
    # Totals are not printed: a line of them made one provider refuse turns.
    assert "records included" not in wider and "Turns 1" not in wider
    # A long tool name is shortened inside its tag line.
    tags = re.findall(r"^(?:— seq=|\[tool_).*", wider, re.MULTILINE)
    assert max(len(tag.encode()) for tag in tags) <= HANDOFF_ITEM_HEAD_LIMIT
    assert any("…" in tag for tag in tags)

    assert all(f"USER-{n} 继续核对。" in wider for n in range(2, 10))
    rest = [ref for ref, labels, _ in records if labels == ["role=assistant"]]
    assert 0 < len(rest) < 1 + 8 * 2
    # Records are whole and in time order. The tool results are all the same
    # size, so the ones kept are the latest.
    shown = [ref for ref, _, _ in records]
    assert shown == sorted(shown, key=order)
    results = [
        order(ref)[0] for ref, _, text in records if text.startswith("[tool_")
    ]
    assert results and results == list(range(10 - len(results), 10))
    for ref, labels, text in records:
        if labels == ["role=user"]:
            assert chat.read_public_history(ref=ref)["text"] == text

    # A result includes its call, so it stands for two of the 36 records.
    omitted = int(LEFT_OUT.search(header)[1])
    assert omitted > 0 and len(records) + len(results) + omitted == 36
    listed = re.search(r"newest first: ([^);]*)[);]", header)[1].split(", ")
    assert 0 < len(listed) <= 20 and not set(listed) & set(shown)
    assert listed == sorted(listed, key=order, reverse=True)
    for ref in listed:
        assert chat.read_public_history(ref=ref)["offset"] == 0


def test_long_chat_keeps_every_question_and_answer_that_fits(chat):
    expected = []
    for n in range(1, 101):
        expected += [f"Q-{n}", f"A-{n}"]
        chat.write(f"t{n}", "claude-agent", *expected[-2:])
    packet = chat.public_handoff(budget=16 * 1024)
    header, records, _ = parse(packet)
    assert len(packet.encode()) <= 16 * 1024
    assert [text for _, _, text in records] == expected
    assert not LEFT_OUT.search(header)


def test_long_user_message_keeps_both_ends_and_stays_readable(chat):
    secret = "access_token=" + "SENSITIVE" * 90 + "\n"
    start, end = "先检查清单。", "末尾更正以蓝色为准。"
    chat.write("paste", "codex", start + secret + "公开日志。\n" * 900 + end)
    for budget in (2048, 4096):
        packet = chat.public_handoff(budget=budget)
        header, [(ref, labels, text)], _ = parse(packet)
        assert len(packet.encode()) <= budget and "SENSITIVE" not in packet
        assert labels == ["role=user", "shortened=true"]
        assert text.startswith(start) and text.endswith(end)
        assert "characters left out" in text
        assert "not shown below" not in header

    found = chat.read_public_history(ref=ref, query=end)
    assert found["excerpt"].endswith(end)
    page = chat.read_public_history(ref=ref, offset=found["match_offset"])
    assert page["text"] == end
    secret = chat.read_public_history(ref=ref, query="SENSITIVE")
    assert secret["match_offset"] is None
    # A paste above the preview ceiling is left out and listed by handle.
    larger = ("日志记录。" * 100 + "\n") * 800 + end
    assert len(larger.encode()) > 1024 * 1024
    chat.write("large", "codex", larger)
    header, records, _ = parse(chat.public_handoff(budget=2048, after_turn=1))
    assert not records
    assert (
        "1 more record of these turns is not shown below (newest first: #2.0.0)."
        in header
    )
    assert header.startswith(
        "<system-info>\n[chat history] The turns below happened in this chat since your last turn.",
    )
    offset = len(larger) - len(end)
    page = chat.read_public_history(ref="#2.0.0", offset=offset)
    assert page["text"] == end


def test_tool_result_carries_its_call_and_status(chat):
    idle = called("Other", {}, "0")
    idle.content *= 135
    chat.write(
        "work",
        "claude-agent",
        called("Read", {"file_path": "notes"}, "r"),
        idle,
        returned("Read", "done", "r", is_error=False),
        returned("Read", "no such file", "e", is_error=True),
        returned("Read", "same", "p", private_detail="hidden-field"),
    )
    packet = chat.public_handoff(budget=16 * 1024)
    by_ref = {ref: text for ref, _, text in parse(packet)[1]}
    assert by_ref["#1.2.0"] == (
        '[tool_call name=Read]\ninput={"file_path":"notes"}\n'
        "[tool_result name=Read state=ok]\ndone"
    )
    assert by_ref["#1.3.0"] == (
        "[tool_result name=Read state=error]\nno such file"
    )
    assert by_ref["#1.4.0"] == "[tool_result name=Read state=ok]\nsame"
    assert "hidden-field" not in packet and "role=tool" not in packet
    # The answered call is part of its result. Unanswered calls stand alone.
    assert "#1.0.0" not in by_ref
    assert by_ref["#1.1.134"] == "[tool_call name=Other]\ninput={}"
    # Tool records stay neutral about who ran them.
    for name in ("claude-agent", "codex", "qwenpaw", "assistants"):
        assert name not in packet.lower()
    page = chat.read_public_history(ref="#1.3.0")
    assert page["text"] == "no such file" and page["is_error"] is True
    assert "is_error" not in chat.read_public_history(ref="#1.4.0")


def test_an_uploaded_file_is_named_the_way_the_built_in_agent_is_told(
    chat,
    tmp_path,
):
    stored = tmp_path / "media" / ("a" * 32 + "_季度 报告.pdf")
    picture = tmp_path / "media" / ("b" * 32 + "_chart.png")
    inline = "data:text/plain;base64,c2VjcmV0"
    message = said(
        "看这几个文件",
        "user",
        FileContent(file_url=str(stored), file_name="季度 报告.pdf"),
        ImageContent(image_url=picture.as_uri()),
        ImageContent(image_url="https://example.com/remote.png"),
        FileContent(file_url=inline, file_name="inline.txt"),
    )
    chat.write("one", "qwenpaw", message, "好的。")

    _, records, _ = parse(chat.public_handoff(budget=8192))
    named = _format_uploaded_file_hint(str(stored), "季度 报告.pdf", "en")
    assert named == f'User uploaded a file "季度 报告.pdf", downloaded to {stored}'
    chart = f'User uploaded a file "chart.png", downloaded to {picture}'
    assert [(ref, text) for ref, _, text in records] == [
        ("#1.0.0", "看这几个文件"),
        ("#1.0.1", named),
        # Without a display name, the stored name loses its random prefix.
        ("#1.0.2", chart),
        ("#1.0.3", "User upload (image) has no local copy."),
        ("#1.0.4", "User upload (file) has no local copy."),
        ("#1.1.0", "好的。"),
    ]

    # A file is found by its name and read like any other record.
    [match] = chat.read_public_history(query="报告.pdf")["matches"]
    assert match["ref"] == "#1.0.1" and match["role"] == "user"
    assert match["kind"] == "file"
    assert chat.read_public_history(ref="#1.0.1")["text"] == named
    # When not everything fits, it is kept with the user's messages.
    for n in range(2, 12):
        chat.write(f"t{n}", "qwenpaw", f"问题{n}", "答" * 300)
    _, tight, _ = parse(chat.public_handoff(budget=4096))
    assert "#1.0.1" in [ref for ref, _, _ in tight]
    assert sum(labels == ["role=assistant"] for _, labels, _ in tight) < 11


def test_public_harness_history_excludes_superseded_and_private_content(chat):
    # A structured result. Its two names differ only in what must be hidden.
    mirrors = {
        f"https://reader:hidden-value-{n}@example.com/log": f"mirror-{n}"
        for n in (2, 3)
    }
    for turn, replaces, content in (
        ("one", None, "replaced-value"),
        ("two", "one", "current-value"),
    ):
        thinking = said("private-value", "assistant")
        thinking.type = MessageType.REASONING
        chat.write(
            turn,
            "codex",
            content + "\n⟦ user literal ⟧",
            "visible reply\n⟦ hidden checkpoint ⟧",
            thinking,
            returned(
                "read",
                '{"auth":"Bearer hidden-value-1","value":"public-result"}',
                "result",
            ),
            returned("fetch", mirrors, "mirrors"),
            replaces_turn_id=replaces,
        )

    packet = chat.public_handoff(budget=2048)
    assert len(packet.encode()) <= 2048
    assert "public-result" in packet and "current-value" in packet
    assert "⟦ user literal ⟧" in packet and "codex" not in packet
    assert "current-value" in chat.public_handoff(
        budget=2048,
        foreign_only=True,
    )

    # The Console shows who replied. A reader is told only when it asks.
    answer = chat.get_page().messages[1]
    assert answer.metadata["qwenpaw_transcript_position"]["harness"] == "codex"
    [reply] = chat.read_public_history(query="visible reply")["matches"]
    assert reply["role"] == "assistant" and "harness" not in reply
    record = chat.read_public_history(ref=reply["ref"])
    assert record["text"] == "visible reply" and "harness" not in record
    excerpt = chat.read_public_history(ref=reply["ref"], query="visible reply")
    assert excerpt["excerpt"] == "visible reply" and "harness" not in excerpt
    record = chat.read_public_history(ref=reply["ref"], include_harness=True)
    assert record["harness"] == "codex"
    attributed = chat.read_public_history(include_harness=True)["matches"]
    assert {row["role"]: row.get("harness") for row in attributed} == {
        "assistant": "codex",
        "tool": "codex",
        "user": None,
    }

    [match] = chat.read_public_history(query="public-result")["matches"]
    ref = match["ref"]
    assert match["kind"] == "data" and "attachment" not in match
    assert ref.startswith("#") and f"— seq={ref} " in packet
    # Both results of the structured one are handed on, found and read.
    [found] = chat.read_public_history(query="mirror-2")["matches"]
    fetched = chat.read_public_history(ref=found["ref"])["text"]
    for shown in (packet, found["excerpt"], fetched):
        assert "mirror-2" in shown and "mirror-3" in shown
    everything = (
        f"{packet}{attributed}{chat.read_public_history(ref=ref)}{fetched}"
    )
    for hidden in (
        "hidden-value",
        "replaced-value",
        "private-value",
        "hidden checkpoint",
    ):
        assert hidden not in everything
        assert not chat.read_public_history(query=hidden)["matches"]
    with pytest.raises(ValueError):
        chat.public_handoff(user_id="other", budget=2048)


@pytest.mark.parametrize(
    "answered_by",
    [
        None,
        Phase.PRE_DISPATCH,
        Phase.POST_DISPATCH,
        Phase.PRE_AGENT_BUILD,
        Phase.PRE_EXECUTE,
    ],
)
async def test_a_reply_without_the_agent_leaves_missed_turns_waiting(
    chat,
    answered_by,
    monkeypatch,
):
    """A command, or a hook that answers for the agent, reads no history."""
    chat.write("t1", "qwenpaw", "Q1-own", "A1-own")
    chat.write("t2", "codex", "Q2-missed", "A2-missed")
    text = {"type": "text", "text": "A3-direct"}
    reply = Msg(name="QwenPaw", role="assistant", content=[text])
    answer = HookResult(HookAction.SHORT_CIRCUIT, reply)

    async def hook(phase, _):
        return answer if phase == answered_by else HookResult()

    command = AsyncMock(return_value=None if answered_by else reply)
    plugins = SimpleNamespace(
        hook_registry=SimpleNamespace(run=hook),
        slash_command_registry=SimpleNamespace(dispatch=command),
        modes=(),
    )
    # The last hook runs once the agent is built. No model is needed for it.
    monkeypatch.setattr(AgentBuilder, "build", AsyncMock(return_value=None))
    runtime = Runtime(
        workspace=SimpleNamespace(
            transcript_store=chat.catalog,
            plugins=plugins,
        ),
        app_services=None,
        project_harness_history=True,
    )
    request = AgentRequest(**CHAT, input=[said("/status")])
    recorder = TranscriptRecorder(
        store=chat.catalog,
        request=request,
        harness="qwenpaw",
    )
    await recorder.start()
    # The record closes as soon as it sees the completed reply.
    async for event in runtime.run(request):
        await recorder.observe(event)
    assert recorder.finished
    state = chat.resume("qwenpaw")
    assert state.covered == 1 and state.needs_handoff
    # The Harness that was not asked is handed the question and its reply.
    missed = chat.resume("codex").handoff_after
    assert missed == 2
    handed = chat.public_handoff(budget=4096, after_turn=missed)
    assert "/status" in handed and "A3-direct" in handed
    assert "Q2-missed" not in handed
    # A copy of the chat still has the same turns waiting.
    chat.write("t4", "codex", "Q4-missed", "A4-missed")
    copy = fork(chat, "t4")
    copied = chat.catalog.harness_resume_state(**copy, harness="qwenpaw")
    assert copied.covered == 1 and copied.needs_handoff


@pytest.mark.parametrize("own_turn", [(True, False), (False, True)])
async def test_a_copy_hides_what_each_clear_of_its_source_hides(
    chat,
    tmp_path,
    own_turn,
):
    session = DatabaseSession(
        catalog=chat.catalog,
        legacy_save_dir=str(tmp_path / "sessions"),
    )
    command = said("/clear")
    texts = ("private1", "private2", "public3")

    async def clear(in_a_turn):
        """Clear as the command does: within its own turn, or without one."""
        if not in_a_turn:
            await session.reset_session_state(**CHAT)
            return
        chat.begin("wipe", "qwenpaw", command)
        saved = dict(CHAT, turn_id="wipe", reset_context=True)
        await session.save_turn_session_state(**saved)
        chat.end("wipe", "completed")

    def shown(who):
        """What a Harness is handed, which is also all that a search finds."""
        store = chat.catalog
        handed = store.public_handoff(**who, budget=4096)
        found = [
            text
            for text in texts
            if store.read_public_history(**who, query=text)["matches"]
        ]
        assert found == [text for text in texts if text in handed]
        # Only the last question shown can be asked again.
        again = [
            text
            for turn, text in zip(("t1", "t2", "t3"), texts)
            if store.regeneration_input(**who, turn_id=turn)
        ]
        assert again == found[-1:]
        return found, store.read_runtime_state(**who).context_generation

    chat.write("t1", "qwenpaw", texts[0], "A1")
    await clear(own_turn[0])
    chat.write("t2", "codex", texts[1], "A2")
    await clear(own_turn[1])
    chat.write("t3", "codex", texts[2], "A3")
    assert shown(CHAT) == (["public3"], 2)
    child = fork(chat, "t3", name="child")
    assert shown(child) == (["public3"], 2)
    # The copy keeps the earlier clear too, for a copy made of it. The later
    # one came after the turn that this second copy ends with.
    assert shown(fork(chat, "t2", child, "grandchild")) == (["private2"], 1)
    # A copy that ends with the command has nothing left to ask again.
    ended = fork(chat, "wipe", child, "ended")
    assert not shown(ended)[0]
    target = chat.catalog.find_turn_for_message(**ended, message_id=command.id)
    assert target is None
    # A copy of the whole chat keeps every clear as well: the one made
    # between two turns, and one made after the last turn.
    assert shown(fork(chat, name="whole")) == shown(CHAT)
    await clear(False)
    assert shown(fork(chat, name="emptied")) == shown(CHAT) == ([], 3)


def test_recall_handles_resolve_only_inside_the_visible_chat(chat):
    long_answer = "".join(f"第{n:04d}行。\n" for n in range(900))
    chat.write("one", "codex", "replaced-question")
    chat.write(
        "two",
        "codex",
        "current-question",
        long_answer,
        replaces_turn_id="one",
    )
    # Reading in parts returns the stored text unchanged.
    pieces, offset = [], 0
    while offset is not None:
        page = chat.read_public_history(ref="#2.1.0", offset=offset)
        pieces.append(page["text"])
        offset = page["next_offset"]
    assert "".join(pieces) == long_answer and len(pieces) > 1
    [match] = chat.read_public_history(query="current-question")["matches"]
    assert match["ref"] == "#2.0.0" and "turn_id" not in match
    page = chat.read_public_history(ref="2.0.0")
    assert page["text"] == "current-question"

    for malformed in (
        {"ref": "12"},
        {"ref": "#1.2"},
        {"ref": ["a", "b", "c"]},
        {"ref": ["a", "b", "c", 4]},
        {"ref": "#2.0.0", "cursor": "x.1"},
    ):
        with pytest.raises(ValueError, match="single history ref"):
            chat.read_public_history(**malformed)

    # A replaced, unknown, foreign or cleared record gives the same answer.
    def unavailable(**arguments):
        with pytest.raises(ValueError, match="unavailable in this chat") as e:
            chat.read_public_history(**arguments)
        return str(e.value)

    answers = {
        unavailable(ref="#1.0.0"),
        unavailable(ref="#7.0.0"),
        unavailable(ref="#2.0.0", user_id="other"),
    }
    chat.write_runtime_state(state={}, reset_context=True)
    assert answers == {unavailable(ref="#2.0.0")}
    assert chat.public_handoff(budget=2048) == ""


def test_budget_follows_the_reader_window():
    assert HANDOFF_BUDGET_BYTES == 128 * 1024
    # Half the window, one byte per token, between 16 KiB and 128 KiB.
    for window, budget in (
        (131072, 64 * 1024),
        (1_000_000, HANDOFF_BUDGET_BYTES),
        (8192, 16 * 1024),
        (0, HANDOFF_BUDGET_BYTES),
        (None, HANDOFF_BUDGET_BYTES),
    ):
        assert budget_for_window(window) == budget


def test_tool_results_that_do_not_fit_are_folded_in_place(chat):
    lookup = "qwenpaw_history.recall_history"
    # A tool's name is shown with what looks like a secret left out.
    tool, name = "Read token=SENSITIVE", "Read [secret redacted]"
    # So are the names of its arguments. Two that then read alike both stay.
    mirrors = {f"db://reader:SENSITIVE{n}@host": n for n in (1, 2)}
    for n in range(1, 6):
        path = f"batch-{n}.log"
        chat.write(
            f"t{n}",
            "claude-agent",
            f"读一下 {path}，告诉我校验码。",
            called(tool, {"file_path": path, **mirrors}, f"k{n}"),
            returned(tool, "entry\n" * 1000 + f"操作员 op-{n}", f"k{n}"),
            # Reading history is not counted as history at all.
            called(lookup, {"query": "校验码"}, f"h{n}"),
            returned(lookup, "QUOTED-AGAIN", f"h{n}"),
            called("mcp__qwenpaw_history__recall_history", {}, "native"),
            returned("recall_history", "QUOTED-AGAIN", "built-in"),
            f"batch-{n} 的校验码是 C{n}。",
        )
    packet = chat.public_handoff(budget=16 * 1024)
    header, records, _ = parse(packet)
    assert len(packet.encode()) <= 16 * 1024
    assert "recall_history(ref" in header and "QUOTED-AGAIN" not in packet
    page = chat.read_public_history(ref="#1.4.0")
    assert page["text"] == "QUOTED-AGAIN"
    # The newest results that fit are whole. Each older one keeps its call and
    # arguments, and says where the result can be read.
    texts = {ref: text for ref, _, text in records}
    whole = [ref for ref, text in texts.items() if "操作员 op-" in text]
    assert whole == ["#4.2.0", "#5.2.0"]

    def head(n):
        """A result opens with its call, whether it is whole or folded."""
        return (
            f"[tool_call name={name}]\n"
            'input=[["[secret redacted]host",1],["[secret redacted]host",2],'
            f'["file_path","batch-{n}.log"]]\n'
            f"[tool_result name={name} state=ok]\n"
        )

    for n in (1, 2, 3):
        assert texts[f"#{n}.2.0"] == (
            head(n) + "[folded] tool result content "
            f'not shown (7 KB); recover with recall_history(ref="#{n}.2.0")'
        )
        found = chat.read_public_history(ref=f"#{n}.2.0", query=f"op-{n}")
        assert found["match_offset"] is not None
    # A folded record is in view, so it is not listed as left out. The note
    # says that such records still exist and must be read before answering.
    assert "not shown below" not in header
    assert (
        "A record that is folded or not shown still exists. When an answer "
        "depends on one, read it first; do not answer from a partial view or "
        "say it is absent before reading."
    ) in header
    # When everything fits, nothing is folded and the note stays as it was.
    everything = chat.public_handoff(budget=64 * 1024)
    assert "[folded]" not in everything and "read it first" not in everything
    assert head(3) + "entry\n" in everything
    assert "SENSITIVE" not in packet + everything
    # Without a recall tool there is nothing to point at, and no room to fold
    # leaves the pair listed by handle.
    bare = chat.public_handoff(budget=2048, after_turn=4, recall_tool=None)
    assert "[folded] tool result content not shown (7 KB)\n" in bare
    assert "recover with" not in bare and "read it first" not in bare
    assert "ask the user for that passage" in bare
    small = chat.public_handoff(budget=1536, after_turn=4)
    assert "[folded]" not in small
    assert (
        "2 more records of these turns are not shown below (newest first: #5.2.0, #5.1.0)."
        in small
    )


@pytest.mark.parametrize(
    "code, forwarded",
    [
        ("harness_provider_refusal", False),
        ("harness_provider_quota", False),
        (None, True),
    ],
)
def test_unconfirmed_request_is_flagged_and_a_refusal_is_not_forwarded(
    chat,
    tmp_path,
    code,
    forwarded,
):
    path = tmp_path / "media" / ("0" * 32 + "_note.txt")
    file = FileContent(file_url=str(path), filename="note.txt")
    chat.write("ok", "qwenpaw", "Book club", "Six people")
    request = said("Inspect action.log.", "user", file)
    chat.begin("once", "codex", request, "unverified claim", dispatch={})
    error = {"code": code, "request_id": "req_Blocked"}
    chat.end("once", "failed", error=error)
    # A draft that was never dispatched is not history.
    chat.begin("draft", "codex", "never sent")
    chat.end("draft", "failed")

    unconfirmed = ["role=user", "status=unconfirmed"]
    upload = f'User uploaded a file "note.txt", downloaded to {path}'
    _, records, _ = parse(chat.public_handoff(budget=4096))
    assert [text for _, _, text in records[:2]] == ["Book club", "Six people"]
    assert records[2:] == forwarded * [
        ("#2.0.0", unconfirmed, "Inspect action.log."),
        ("#2.0.1", unconfirmed, upload),
    ]
    for shape in ({}, {"native_messages": True}, {"foreign_only": True}):
        for after in (0, 1):
            history = str(
                chat.public_handoff(budget=4096, after_turn=after, **shape),
            )
            assert "Not confirmed finished: turn 2." in history
            assert ("Inspect action.log." in history) is forwarded
            for hidden in ("req_Blocked", "unverified claim", "never sent"):
                assert hidden not in history
    page = chat.read_public_history(ref="#2.0.0")
    assert page["text"] == "Inspect action.log."
    assert page["execution"] == "unconfirmed"
    assert chat.delivery_status(turn_id="once") == "unknown"


def test_built_in_agent_is_handed_only_the_turns_it_missed(chat, tmp_path):
    def gap():
        resume = chat.resume("qwenpaw")
        handoff = build_handoff(
            chat.catalog,
            CHAT,
            after_turn=resume.handoff_after,
            transport="native",
            budget=16 * 1024,
            foreign_only=True,
            recall_tool="recall_history",
        )
        return resume.covered, list(handoff.messages)

    chat.write("t1", "qwenpaw", "Q1-own", "A1-own")
    assert not chat.resume("qwenpaw").has_external_history
    upload = tmp_path / "media" / ("0" * 32 + "_spec.txt")
    file = FileContent(file_url=str(upload), file_name="spec.txt")
    question = said("Q2-missed", "user", file)
    chat.write("t2", "claude-agent", question, "A2-missed")
    chat.write("t3", "codex", "Q3-missed", "A3-missed")
    state = chat.resume("qwenpaw")
    assert state.has_external_history and state.needs_handoff
    covered, parts = gap()
    assert covered == 1
    assert [role for role, _ in parts] == ["user", "assistant"] * 2
    # Records under their own roles cannot sit in one block: the note closes
    # first. The file sent with the question follows it, named with its path.
    note, _, asked = parts[0][1].partition("</system-info>\n\n")
    assert note.startswith(
        "<system-info>\n[chat history] The turns below happened in this chat since your last turn.",
    )
    assert 'recall_history(ref="#turn.message.block")' in note
    assert asked == (
        "— seq=#2.0.0 role=user\nQ2-missed\n\n— seq=#2.0.1 role=user\n"
        f'User uploaded a file "spec.txt", downloaded to {upload}'
    )
    for (_, text), missed in zip(parts[1:], ("A2", "Q3", "A3")):
        assert missed + "-missed" in text
    packet = "\n\n".join(text for _, text in parts)
    assert packet.endswith(SEAM + "\n") and "CURRENT LIVE TURN" not in packet
    for absent in ("Q1-own", "harness=", "claude-agent", "codex"):
        assert absent not in packet
    # As text, the same records follow the same note.
    text = {"after_turn": 1, "budget": 16 * 1024, "foreign_only": True}
    assert chat.public_handoff(**text) == packet
    # Once the built-in agent completes a turn, the next one has nothing to add.
    chat.write("t4", "qwenpaw", "继续", "A4")
    assert gap() == (4, [])
    state = chat.resume("qwenpaw")
    assert state.has_external_history and not state.needs_handoff
    chat.write_runtime_state(state={}, reset_context=True)
    assert not chat.resume("qwenpaw").has_external_history
