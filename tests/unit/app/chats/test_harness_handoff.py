# -*- coding: utf-8 -*-
"""The quoted-history handoff between Harnesses and its recall handles."""

from __future__ import annotations

import importlib.util
import re
import sqlite3

import pytest

from qwenpaw.app.chats.harness_history import (
    HANDOFF_HEADER_LIMIT,
    HANDOFF_ITEM_HEAD_LIMIT,
    _reference,
)
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.schemas import (
    DataContent,
    FileContent,
    ImageContent,
    Message,
    TextContent,
)

CHAT = dict(session_id="chat", user_id="owner", channel="console")
HEAD = re.compile(r"— seq=(#\d+\.\d+\.\d+) (role=\w+(?: [a-z]+=[\w.-]+)*)")
SEAM = "═══════════════ END OF ARCHIVED HISTORY ═══════════════"
LIVE = (
    "The CURRENT LIVE TURN is the message that follows this block. "
    "Answer the USER message there."
)
LEFT_OUT = re.compile(r"(\d+) more records? of these turns (?:is|are) not shown below")


def quoted_positions(records):
    """Positions the quoted records cover: an answered call is in its result."""
    return sum(1 + ("[tool_call " in text and "[tool_result " in text) for _, _, text in records)


def said(message_id, text, role="user"):
    return Message(
        id=message_id, role=role, content=[TextContent(text=text)]
    ).completed()


def called(message_id, name, arguments, call_id):
    data = {"name": name, "arguments": arguments, "call_id": call_id}
    return Message(
        id=message_id,
        role="assistant",
        type="plugin_call",
        content=[DataContent(data=data)],
    ).completed()


def returned(message_id, name, output, call_id, **status):
    data = {"name": name, "output": output, "call_id": call_id, **status}
    return Message(
        id=message_id,
        role="tool",
        type="plugin_call_output",
        content=[DataContent(data=data)],
    ).completed()


def write(
    catalog, turn, harness, messages, *, status="completed", chat=CHAT, **start
):
    catalog.start_turn(**chat, turn_id=turn, harness=harness, **start)
    for ordinal, message in enumerate(messages):
        catalog.upsert_message(
            **chat, turn_id=turn, ordinal=ordinal, message=message
        )
    if harness != "qwenpaw":
        thread = {"provider": harness, "external_session_id": harness + "-1"}
        catalog.record_provider_fact(
            **chat, turn_id=turn, kind="session_bound", data=thread
        )
        if status == "completed":
            catalog.record_provider_fact(
                **chat,
                turn_id=turn,
                kind="turn_boundary",
                data={**thread, "boundary_id": turn + "-done"},
            )
    catalog.finish_turn(**chat, turn_id=turn, status=status)


def parse(packet):
    """Split a text handoff into its note, records and closing lines."""
    header, _, rest = packet.partition("\n\n")
    body, marker, footer = rest.rpartition(SEAM)
    assert marker
    records = []
    for line in body.split("\n"):
        head = HEAD.fullmatch(line)
        if head:
            records.append([head[1], head[2].split(" "), []])
        elif records:
            records[-1][2].append(line)
    return (
        header + "\n",
        [(ref, labels, "\n".join(text).strip("\n")) for ref, labels, text in records],
        marker + footer,
    )


def order(ref):
    return tuple(map(int, ref[1:].split(".")))


@pytest.fixture(name="catalog")
def make_catalog(tmp_path):
    catalog = TranscriptCatalog(tmp_path)
    yield catalog
    catalog.close()


def test_handoff_is_plain_text_with_bounded_provenance(catalog):
    tool = (
        "mcp__inventory_server__read_a_rather_long_tool_name_for_the_stock_"
        "records_of_one_regional_warehouse"
    )
    for n in range(1, 46):
        harness = "claude-agent" if n % 2 else "codex"
        write(
            catalog,
            f"t{n}",
            harness,
            [
                said(f"u{n}", f"第 {n} 轮：请核对库存记录并说明差异。"),
                called(f"c{n}", tool, {"path": f"stock/{n}.csv"}, f"call-{n}"),
                returned(f"r{n}", tool, f"记录 {n}：" + "数量一致。" * 60, f"call-{n}"),
                said(f"a{n}", f"第 {n} 轮核对完成，没有发现差异。" * 3, "assistant"),
            ],
        )
    budget = 16 * 1024
    packet = catalog.public_handoff(**CHAT, budget=budget)
    header, records, footer = parse(packet)

    assert len(packet.encode()) <= budget
    assert not any(line.startswith("{") for line in packet.splitlines())
    assert not re.search(r"[0-9a-f]{64}", packet)
    assert len(header.encode()) <= HANDOFF_HEADER_LIMIT
    tags = [
        line for line in packet.splitlines() if line.startswith(("— seq=", "[tool_"))
    ]
    assert tags and all(len(line.encode()) <= HANDOFF_ITEM_HEAD_LIMIT for line in tags)
    # The note, the records and the seam sit in one block. The user's own
    # message follows it without a label.
    assert packet.startswith("<system-info>\n[chat history] ")
    assert footer == f"{SEAM}\n\n{LIVE}\n</system-info>\n\n"
    # The chat is larger than the budget, and most of what is sent is content.
    omitted = int(LEFT_OUT.search(header)[1])
    assert omitted > 0 and quoted_positions(records) + omitted == 45 * 4
    # Totals are not printed: a line of them made one provider refuse turns.
    assert "records included" not in packet and "Turns 1" not in packet
    quoted = sum(len(text.encode()) for _, _, text in records)
    assert quoted / len(packet.encode()) >= 0.70
    # A long tool name is shortened inside its tag line.
    assert any("…" in line for line in tags if line.startswith("[tool_"))


def test_records_are_chosen_in_the_documented_order(catalog):
    write(
        catalog,
        "t1",
        "codex",
        [said("u1", "FIRST-USER 请比较两个方案。"), said("a1", "ANSWER-1", "assistant")],
    )
    for n in range(2, 10):
        write(
            catalog,
            f"t{n}",
            "codex",
            [
                said(f"u{n}", f"USER-{n} 继续核对。"),
                called(f"c{n}", "read", {"n": n}, f"k{n}"),
                returned(f"r{n}", "read", f"OUTPUT-{n} " + "x" * 300, f"k{n}"),
                said(f"a{n}", f"ANSWER-{n} " + "y" * 200, "assistant"),
            ],
        )
    write(
        catalog,
        "t10",
        "codex",
        [said("u10", "LAST-USER 用第二个方案。"), said("a10", "LAST-ANSWER", "assistant")],
    )
    total = 2 + 8 * 4 + 2

    # Room for the three anchors and little else.
    tight = catalog.public_handoff(**CHAT, budget=1792)
    header, records, _ = parse(tight)
    assert len(tight.encode()) <= 1792
    texts = [text for _, _, text in records]
    assert texts[0].startswith("FIRST-USER") and "LAST-USER" in texts[-2]
    assert texts[-1] == "LAST-ANSWER"
    middle = [text[:6] for text in texts[1:-2]]
    assert all(text.startswith("USER-") for text in texts[1:-2])
    assert middle == [f"USER-{n}" for n in range(10 - len(middle), 10)]

    # Room for every user message, not for every tool result and answer.
    wider = catalog.public_handoff(**CHAT, budget=4096)
    header, records, _ = parse(wider)
    assert len(wider.encode()) <= 4096
    for n in range(2, 10):
        assert f"USER-{n} 继续核对。" in wider
    rest = [ref for ref, labels, _ in records if labels[0] == "role=assistant"]
    assert rest and len(rest) < 1 + 8 * 2
    # Records are whole, in time order, and the newest of the rest come first.
    assert [ref for ref, _, _ in records] == sorted(
        (ref for ref, _, _ in records), key=order
    )
    # The tool results are all the same size, so the ones kept are the latest.
    results = [order(ref)[0] for ref, _, text in records if text.startswith("[tool_")]
    assert results and results == list(range(10 - len(results), 10))
    for ref, labels, text in records:
        if labels[0] == "role=user":
            assert catalog.read_public_history(**CHAT, ref=ref)["text"] == text

    omitted = int(LEFT_OUT.search(header)[1])
    assert quoted_positions(records) + omitted == total and omitted > 0
    listed = re.search(r"newest first: ([^);]*)[);]", header)[1].split(", ")
    assert 0 < len(listed) <= 20 and listed == sorted(listed, key=order, reverse=True)
    shown = {ref for ref, _, _ in records}
    for ref in listed:
        assert ref not in shown
        assert catalog.read_public_history(**CHAT, ref=ref)["offset"] == 0


def test_long_chat_keeps_every_question_and_answer_that_fits(catalog):
    expected = []
    for n in range(1, 101):
        question, answer = f"Q-{n}", f"A-{n}"
        write(
            catalog,
            f"t{n}",
            "claude-agent",
            [said(f"u{n}", question), said(f"a{n}", answer, "assistant")],
        )
        expected.extend([question, answer])

    budget = 16 * 1024
    packet = catalog.public_handoff(**CHAT, budget=budget)
    header, records, _ = parse(packet)
    assert len(packet.encode()) <= budget
    assert [text for _, _, text in records] == expected
    assert not LEFT_OUT.search(header)


def test_long_user_message_keeps_both_ends_and_stays_readable(catalog):
    secret = "SENSITIVE" * 90
    start, end = "先检查清单。", "末尾更正以蓝色为准。"
    body = start + '{"access_token":"' + secret + '"}\n' + "公开日志。\n" * 900 + end
    write(catalog, "paste", "codex", [said("raw", body)])
    for budget in (2048, 4096):
        packet = catalog.public_handoff(**CHAT, budget=budget)
        header, [(ref, labels, text)], _ = parse(packet)
        assert len(packet.encode()) <= budget and "SENSITIVE" not in packet
        assert labels == ["role=user", "shortened=true"]
        assert text.startswith(start) and text.endswith(end)
        assert "characters left out" in text
        assert "not shown below" not in header

    def read(**arguments):
        return catalog.read_public_history(**CHAT, ref=ref, **arguments)

    found = read(query=end)
    assert found["excerpt"].endswith(end)
    assert read(offset=found["match_offset"])["text"] == end
    assert read(query="SENSITIVE")["match_offset"] is None
    # A paste above the preview ceiling is left out and listed by handle.
    larger = ("日志记录。" * 100 + "\n") * 800 + end
    assert len(larger.encode()) > 1024 * 1024
    write(catalog, "large", "codex", [said("larger", larger)])
    packet = catalog.public_handoff(**CHAT, budget=2048, after_turn=1)
    header, records, _ = parse(packet)
    assert not records
    assert "1 more record of these turns is not shown below (newest first: #2.0.0)." in header
    assert header.startswith(
        "<system-info>\n[chat history] The turns below happened in this chat since your last turn."
    )
    page = catalog.read_public_history(
        **CHAT, ref="#2.0.0", offset=len(larger) - len(end)
    )
    assert page["text"] == end


def test_tool_result_carries_its_call_and_status(catalog):
    idle = Message(
        id="idle",
        role="assistant",
        type="plugin_call",
        content=[
            DataContent(data={"name": "Other", "arguments": {}, "call_id": str(i)})
            for i in range(135)
        ],
    ).completed()
    write(
        catalog,
        "work",
        "claude-agent",
        [
            called("ask", "Read", {"file_path": "notes"}, "r"),
            idle,
            returned("ok", "Read", "done", "r", is_error=False),
            returned("bad", "Read", "no such file", "e", is_error=True),
            returned("plain", "Read", "same", "p", private_detail="hidden-field"),
        ],
    )
    packet = catalog.public_handoff(**CHAT, budget=16 * 1024)
    _, records, _ = parse(packet)
    by_ref = {ref: (labels, text) for ref, labels, text in records}
    assert by_ref["#1.2.0"] == (
        ["role=assistant"],
        '[tool_call name=Read]\ninput={"file_path":"notes"}\n'
        "[tool_result name=Read state=ok]\ndone",
    )
    assert by_ref["#1.3.0"] == (
        ["role=assistant"],
        "[tool_result name=Read state=error]\nno such file",
    )
    assert by_ref["#1.4.0"][1] == "[tool_result name=Read state=ok]\nsame"
    assert "hidden-field" not in packet
    # The answered call is part of its result. Unanswered calls stand alone.
    assert "#1.0.0" not in by_ref
    assert by_ref["#1.1.134"] == (["role=assistant"], "[tool_call name=Other]\ninput={}")
    # Only assistant replies carry a source. Tool records stay neutral.
    for name in ("claude-agent", "codex", "qwenpaw", "assistants"):
        assert name not in packet.lower()
    page = catalog.read_public_history(**CHAT, ref="#1.3.0")
    assert page["text"] == "no such file" and page["is_error"] is True
    assert "is_error" not in catalog.read_public_history(**CHAT, ref="#1.4.0")


def test_lookups_and_calls_without_a_shown_result_are_not_quoted(catalog):
    write(
        catalog,
        "work",
        "codex",
        [
            said("u", "核对配置。"),
            called("big-call", "read", {"path": "big.log"}, "big"),
            returned("big-result", "read", "LOG " + "z" * 6000, "big"),
            called("look", "qwenpaw_history.recall_history", {"query": "配置"}, "h1"),
            returned("found", "qwenpaw_history.recall_history", "QUOTED-AGAIN", "h1"),
            called("look2", "mcp__qwenpaw_history__recall_history", {}, "h2"),
            returned("found2", "recall_history", "QUOTED-AGAIN", "h3"),
            said("a", "配置正常。", "assistant"),
        ],
    )
    packet = catalog.public_handoff(**CHAT, budget=2048)
    header, records, _ = parse(packet)
    # The oversized result keeps its place as its call and a pointer. Reading
    # history is not counted as history at all.
    assert [ref for ref, _, _ in records] == ["#1.0.0", "#1.2.0", "#1.7.0"]
    assert records[1][2] == (
        '[tool_call name=read]\ninput={"path":"big.log"}\n'
        "[tool_result name=read state=ok]\n"
        '[folded] tool result content not shown (6 KB); recover with recall_history(ref="#1.2.0")'
    )
    assert "not shown below" not in header and "LOG zzz" not in packet
    assert "QUOTED-AGAIN" not in packet and "recall_history(ref" in header
    # Without a recall tool there is nothing to point at, and no room to fold
    # leaves the pair listed by handle as before.
    bare = catalog.public_handoff(**CHAT, budget=2048, recall_tool=None)
    assert "[folded] tool result content not shown (6 KB)\n" in bare
    assert "recover with" not in bare and "read it first" not in bare
    assert "ask the user for that passage" in bare
    tight = catalog.public_handoff(**CHAT, budget=1536)
    assert "[folded]" not in tight
    assert (
        "2 more records of these turns are not shown below (newest first: #1.2.0, #1.1.0)."
        in tight
    )
    assert catalog.read_public_history(**CHAT, ref="#1.2.0")["text"].startswith("LOG ")
    assert catalog.read_public_history(**CHAT, ref="#1.4.0")["text"] == "QUOTED-AGAIN"


def test_tool_results_that_do_not_fit_are_folded_in_place(catalog):
    for n in range(1, 6):
        write(
            catalog,
            f"t{n}",
            "claude-agent",
            [
                said(f"u{n}", f"读一下 records/batch-{n}.log，告诉我校验码。"),
                called(f"c{n}", "Read", {"file_path": f"records/batch-{n}.log"}, f"k{n}"),
                returned(f"r{n}", "Read", f"校验码 C{n}\n" + "entry\n" * 900 + f"操作员 op-{n}", f"k{n}"),
                said(f"a{n}", f"batch-{n} 的校验码是 C{n}。", "assistant"),
            ],
        )
    budget = 16 * 1024
    packet = catalog.public_handoff(**CHAT, budget=budget, recall_tool="recall_history")
    header, records, _ = parse(packet)
    assert len(packet.encode()) <= budget
    by_ref = {ref: text for ref, _, text in records}
    # The newest results that fit are whole. Each older one keeps its call and
    # arguments, and says where the result can be read.
    whole = [ref for ref, text in by_ref.items() if "操作员 op-" in text]
    assert whole == ["#4.2.0", "#5.2.0"]
    for n in (1, 2, 3):
        assert by_ref[f"#{n}.2.0"] == (
            f'[tool_call name=Read]\ninput={{"file_path":"records/batch-{n}.log"}}\n'
            "[tool_result name=Read state=ok]\n"
            "[folded] tool result content not shown (6 KB); "
            f'recover with recall_history(ref="#{n}.2.0")'
        )
        page = catalog.read_public_history(**CHAT, ref=f"#{n}.2.0", query=f"op-{n}")
        assert page["match_offset"] is not None
    # A folded record is in view, so it is not listed as left out. The note
    # says that such records still exist and must be read before answering.
    assert "not shown below" not in header
    assert (
        "A record that is folded or not shown still exists. When an answer "
        "depends on one, read it first; do not answer from a partial view or "
        "say it is absent before reading."
    ) in header
    assert [ref for ref, _, _ in records] == sorted(by_ref, key=order)
    # When everything fits, nothing is folded and the note stays as it was.
    everything = catalog.public_handoff(**CHAT, budget=64 * 1024, recall_tool="recall_history")
    assert "[folded]" not in everything and "read it first" not in everything


def test_built_in_agent_gets_history_under_the_original_roles(catalog, tmp_path):
    upload = tmp_path / "media" / ("0" * 32 + "_spec.txt")
    question = said("question", "检查项目，给出两个方案。")
    question.content.append(FileContent(file_url=str(upload), file_name="spec.txt"))
    write(
        catalog,
        "offer",
        "claude-agent",
        [question, said("options", "方案一运行部署；方案二只核对报告。", "assistant")],
    )
    write(catalog, "choice", "claude-agent", [said("answer", "用第二个方案。")])
    write(catalog, "own", "qwenpaw", [said("local", "本地回合，不属于外部历史。")])

    def handoff(**arguments):
        return catalog.public_handoff(
            **CHAT, budget=2048, foreign_only=True,
            recall_tool="recall_history", **arguments,
        )

    packet = handoff()
    parts = handoff(native_messages=True)
    assert [role for role, _ in parts] == ["user", "assistant", "user"]
    assert "\n\n".join(text for _, text in parts) == packet
    assert "harness=" not in packet and "claude-agent" not in packet
    assert parts[0][1].startswith(
        "<system-info>\n[chat history] The turns below are earlier turns of this chat."
    )
    # Records under their own roles cannot sit in one block: the note closes first.
    assert "</system-info>\n\n— seq=#1.0.0 role=user\n" in parts[0][1]
    assert 'recall_history(ref="#turn.message.block")' in parts[0][1]
    assert "方案一运行部署" in parts[1][1] and "用第二个方案。" in parts[2][1]
    assert parts[-1][1].endswith(SEAM + "\n")
    assert "本地回合" not in packet and "CURRENT LIVE TURN" not in packet
    # The file sent with the question follows it, named with its path.
    _, records, _ = parse(packet)
    assert [(ref, text) for ref, _, text in records[:2]] == [
        ("#1.0.0", "检查项目，给出两个方案。"),
        ("#1.0.1", f'User uploaded a file "spec.txt", downloaded to {upload}'),
    ]


def test_an_uploaded_file_is_named_the_way_the_built_in_agent_is_told(catalog, tmp_path):
    from qwenpaw.agents.utils.message_processing import _format_uploaded_file_hint

    stored = tmp_path / "media" / ("a" * 32 + "_季度 报告.pdf")
    picture = tmp_path / "media" / ("b" * 32 + "_chart.png")
    message = said("u1", "看这几个文件")
    message.content += [
        FileContent(file_url=str(stored), file_name="季度 报告.pdf"),
        ImageContent(image_url=picture.as_uri()),
        ImageContent(image_url="https://example.com/remote.png"),
        FileContent(file_url="data:text/plain;base64,c2VjcmV0", file_name="inline.txt"),
    ]
    write(catalog, "one", "qwenpaw", [message, said("a1", "好的。", "assistant")])

    _, records, _ = parse(catalog.public_handoff(**CHAT, budget=8192))
    assert [(ref, labels) for ref, labels, _ in records] == [
        ("#1.0.0", ["role=user"]),
        ("#1.0.1", ["role=user"]),
        ("#1.0.2", ["role=user"]),
        ("#1.0.3", ["role=user"]),
        ("#1.0.4", ["role=user"]),
        ("#1.1.0", ["role=assistant"]),
    ]
    texts = [text for _, _, text in records]
    # The same line the built-in agent reads in its own message.
    assert texts[1] == _format_uploaded_file_hint(str(stored), "季度 报告.pdf", "en")
    assert texts[1] == f'User uploaded a file "季度 报告.pdf", downloaded to {stored}'
    # Without a display name, the stored name loses its random prefix.
    assert texts[2] == f'User uploaded a file "chart.png", downloaded to {picture}'
    assert texts[3] == "User upload (image) has no local copy."
    assert texts[4] == "User upload (file) has no local copy."
    assert "c2VjcmV0" not in "".join(texts)

    # A file is found by its name and read like any other record.
    [match] = catalog.read_public_history(**CHAT, query="报告.pdf")["matches"]
    assert (match["ref"], match["role"], match["kind"]) == ("#1.0.1", "user", "file")
    assert catalog.read_public_history(**CHAT, ref="#1.0.1")["text"] == texts[1]
    with pytest.raises(TypeError):
        catalog.read_public_history(**CHAT, scope="attachments")
    # When not everything fits, it is kept with the user's messages.
    for n in range(2, 12):
        write(
            catalog,
            f"t{n}",
            "qwenpaw",
            [said(f"u{n}", f"问题{n}"), said(f"a{n}", "答" * 300, "assistant")],
        )
    _, tight, _ = parse(catalog.public_handoff(**CHAT, budget=4096))
    assert "#1.0.1" in [ref for ref, _, _ in tight]
    assert len([1 for _, labels, _ in tight if labels[0] == "role=assistant"]) < 11


def test_reply_source_is_kept_in_console_but_omitted_from_recall(catalog):
    write(
        catalog, "one", "codex",
        [said("u1", "What is the budget?"), said("a1", "300", "assistant")],
    )
    reply = catalog.get_page(**CHAT).messages[-1]
    assert reply.metadata["qwenpaw_transcript_position"]["harness"] == "codex"
    [hit] = catalog.read_public_history(**CHAT, query="300")["matches"]
    assert hit["role"] == "assistant" and "harness" not in hit
    record = catalog.read_public_history(**CHAT, ref=hit["ref"])
    assert record["text"] == "300" and "harness" not in record
    excerpt = catalog.read_public_history(**CHAT, ref=hit["ref"], query="300")
    assert excerpt["excerpt"] == "300" and "harness" not in excerpt
    assert "harness" not in catalog.read_public_history(**CHAT, ref="#1.0.0")


def test_recall_handles_resolve_only_inside_the_visible_chat(catalog, tmp_path):
    long_answer = "".join(f"第{n:04d}行。\n" for n in range(900))
    write(catalog, "one", "codex", [said("u1", "replaced-question")])
    write(
        catalog,
        "two",
        "codex",
        [said("u2", "current-question"), said("a2", long_answer, "assistant")],
        replaces_turn_id="one",
    )
    # Reading in parts returns the stored text unchanged.
    pieces, offset = [], 0
    while offset is not None:
        page = catalog.read_public_history(**CHAT, ref="#2.1.0", offset=offset)
        pieces.append(page["text"])
        offset = page["next_offset"]
    assert "".join(pieces) == long_answer and len(pieces) > 1
    [match] = catalog.read_public_history(**CHAT, query="current-question")["matches"]
    assert match["ref"] == "#2.0.0" and "turn_id" not in match
    assert catalog.read_public_history(**CHAT, ref="2.0.0")["text"] == "current-question"

    # A four-part ref issued before short handles keeps working.
    with sqlite3.connect(next((tmp_path / "transcripts").glob("*.db"))) as db:
        db.row_factory = sqlite3.Row
        storage = db.execute("SELECT storage_id FROM transcript_sessions").fetchone()[0]
        row = db.execute(
            "SELECT m.turn_id,m.message_id,b.block_id,b.content_hash "
            "FROM transcript_messages m JOIN transcript_blocks b USING(session_id,message_id) "
            "WHERE m.message_id='u2'"
        ).fetchone()
    legacy = _reference(0, storage, row)
    assert catalog.read_public_history(**CHAT, ref=legacy)["text"] == "current-question"

    unavailable = []
    for ref in ("#1.0.0", "#7.0.0", [*legacy[:3], "0" * 64]):
        with pytest.raises(ValueError, match="unavailable in this chat") as error:
            catalog.read_public_history(**CHAT, ref=ref)
        unavailable.append(str(error.value))
    with pytest.raises(ValueError, match="unavailable in this chat") as error:
        catalog.read_public_history(**{**CHAT, "user_id": "other"}, ref="#2.0.0")
    assert len({*unavailable, str(error.value)}) == 1
    for malformed in ("12", "#1.2", ["a", "b", "c"], ["a", "b", "c", 4]):
        with pytest.raises(ValueError, match="single history ref"):
            catalog.read_public_history(**CHAT, ref=malformed)
    with pytest.raises(ValueError, match="single history ref"):
        catalog.read_public_history(**CHAT, ref="#2.0.0", cursor="x.1")

    catalog.write_runtime_state(**CHAT, state={}, reset_context=True)
    for ref in ("#2.0.0", legacy):
        with pytest.raises(ValueError, match="unavailable in this chat"):
            catalog.read_public_history(**CHAT, ref=ref)
    assert catalog.public_handoff(**CHAT, budget=2048) == ""


@pytest.mark.parametrize("output", [None, "tool", "partial"])
def test_quota_warning_requires_output_but_keeps_delivery_guard(catalog, output):
    write(
        catalog,
        "ok",
        "qwenpaw",
        [said("u", "Book club"), said("a", "Six people", "assistant")],
    )
    catalog.start_turn(
        **CHAT, turn_id="limited", harness="claude-agent", claim_delivery=True
    )
    catalog.upsert_message(
        **CHAT, turn_id="limited", ordinal=0, message=said("q", "Make a note")
    )
    catalog.record_delivery(
        **CHAT, turn_id="limited", phase="dispatch",
        data={"harness": "claude-agent"},
    )
    if output:
        catalog.upsert_message(
            **CHAT, turn_id="limited", ordinal=1,
            message=(
                called("c", "write", {}, "call")
                if output == "tool"
                else said("partial", "Writing…", "assistant")
            ),
        )
    catalog.finish_turn(
        **CHAT, turn_id="limited", status="failed",
        error={"code": "harness_provider_quota"},
    )
    expected = "unknown" if output else None
    assert catalog.latest_delivery_notice(**CHAT) == expected
    assert catalog.delivery_status(**CHAT, turn_id="limited") == "unknown"
    state = catalog.harness_resume_state(**CHAT, harness="qwenpaw")
    assert state.needs_handoff is bool(output)
    delta = catalog.public_handoff(
        **CHAT,
        budget=4096,
        after_turn=state.covered,
        foreign_only=True,
        native_messages=True,
    )
    assert bool(delta) is bool(output)
    assert catalog.harness_resume_state(**CHAT, harness="codex").needs_handoff
    packet = catalog.public_handoff(**CHAT, budget=4096)
    assert "Six people" in packet
    for history in (str(delta), packet):
        assert ("Not confirmed finished: turn 2." in history) is bool(output)
        assert "Make a note" not in history
    assert catalog.read_public_history(**CHAT, ref="#2.0.0")["text"] == "Make a note"


@pytest.mark.parametrize(
    "code", ["harness_provider_refusal", "harness_provider_quota"]
)
def test_refusal_is_preserved_but_never_forwarded_automatically(catalog, code):
    write(catalog, "ok", "qwenpaw", [
        said("u", "Book club"), said("a", "Six people", "assistant")
    ])
    catalog.start_turn(**CHAT, turn_id="blocked", harness="claude-agent")
    catalog.upsert_message(
        **CHAT, turn_id="blocked", ordinal=0, message=said("u2", "Declined text")
    )
    catalog.record_delivery(
        **CHAT, turn_id="blocked", phase="dispatch", data={"harness": "claude-agent"}
    )
    catalog.finish_turn(
        **CHAT, turn_id="blocked", status="failed",
        error={"code": code, "request_id": "req_Blocked"},
    )

    packet = catalog.public_handoff(**CHAT, budget=4096)
    assert "Six people" in packet and "harness=" not in packet
    for shape in ({}, {"native_messages": True}, {"foreign_only": True}):
        for after in (0, 1):
            history = catalog.public_handoff(
                **CHAT, budget=4096, after_turn=after, **shape
            )
            if code == "harness_provider_refusal":
                assert "Not confirmed finished: turn 2." in str(history)
            elif after == 1:
                assert not history
            assert "Declined text" not in str(history)
            assert "req_Blocked" not in str(history)
    assert catalog.read_public_history(**CHAT, ref="#2.0.0")["text"] == "Declined text"


def test_unconfirmed_turn_is_flagged_and_not_replayed(catalog, tmp_path):
    path = tmp_path / "media" / ("0" * 32 + "_note.txt")
    request = said("request", "Inspect action.log.")
    request.content.append(FileContent(file_url=str(path), filename="note.txt"))
    catalog.start_turn(**CHAT, turn_id="once", harness="codex")
    catalog.upsert_message(**CHAT, turn_id="once", ordinal=0, message=request)
    catalog.upsert_message(
        **CHAT,
        turn_id="once",
        ordinal=1,
        message=said("partial", "unverified assistant claim", "assistant"),
    )
    catalog.record_delivery(
        **CHAT, turn_id="once", phase="dispatch", data={"harness": "codex"}
    )
    catalog.finish_turn(**CHAT, turn_id="once", status="failed")

    packet = catalog.public_handoff(**CHAT, budget=2048)
    header, records, _ = parse(packet)
    assert "Not confirmed finished: turn 1." in header
    assert [(ref, labels) for ref, labels, _ in records] == [
        ("#1.0.0", ["role=user", "status=unconfirmed"]),
        ("#1.0.1", ["role=user", "status=unconfirmed"]),
    ]
    assert "unverified assistant claim" not in packet
    assert catalog.read_public_history(**CHAT, ref="#1.0.1")["text"] == (
        f'User uploaded a file "note.txt", downloaded to {path}'
    )
    assert catalog.read_public_history(**CHAT, ref="#1.0.0")["execution"] == "unconfirmed"
    assert catalog.delivery_status(**CHAT, turn_id="once") == "unknown"
    # A draft that was never dispatched is not history.
    write(catalog, "draft", "codex", [said("unsent", "never sent")], status="failed")
    assert "never sent" not in catalog.public_handoff(**CHAT, budget=2048)


def test_wording_no_longer_records_requirements_or_task_modes(catalog, tmp_path):
    for module in ("qwenpaw.app.chats.continuity", "qwenpaw.agents.continuation_reads"):
        assert importlib.util.find_spec(module) is None
    text = "现在只做只读检查，不要修改任何文件。必须保留回滚脚本。先讨论方案，等我确认。"
    write(catalog, "one", "codex", [said("u1", text), said("a1", "好的。", "assistant")])
    write(catalog, "two", "codex", [said("u2", "继续")])
    state = catalog.harness_resume_state(**CHAT, harness="codex")
    assert not {"task_read_only", "selected_plan_ref", "plan_request_with_upload"} & vars(state).keys()
    assert state.needs_handoff is False
    with sqlite3.connect(next((tmp_path / "transcripts").glob("*.db"))) as db:
        kinds = {row[0] for row in db.execute("SELECT DISTINCT event_type FROM event_log")}
    assert not any(kind.startswith("continuity") for kind in kinds)
    packet = catalog.public_handoff(**CHAT, budget=4096)
    assert "requirements" not in packet and packet.count(text) == 1


def test_requirement_events_from_the_earlier_candidate_are_left_alone(tmp_path):
    catalog = TranscriptCatalog(tmp_path)
    write(catalog, "one", "codex", [said("u1", "必须保留回滚脚本。"), said("a1", "好。", "assistant")])
    catalog.close()
    path = next((tmp_path / "transcripts").glob("*.db"))
    with sqlite3.connect(path) as db:
        columns = [row[1] for row in db.execute("PRAGMA table_info(event_log)") if row[1] != "seq"]
        copied = ",".join(
            {
                "event_type": "'continuity.requirement'",
                "event_id": "'legacy-requirement-event'",
                "idempotency_key": "'requirement:one:u1:legacy'",
                "payload_json": "'{\"topic\":\"rollback\",\"scope\":\"task\",\"action\":\"set\"}'",
            }.get(name, name)
            for name in columns
        )
        db.execute(
            f"INSERT INTO event_log ({','.join(columns)}) SELECT {copied} "
            "FROM event_log WHERE event_type='turn.completed'"
        )
        db.execute(
            "INSERT INTO projection_watermarks VALUES "
            "('continuity.requirements', 1, (SELECT MAX(seq) FROM event_log), '2026-12-07T00:00:00+00:00')"
        )
        before = db.execute(
            "SELECT seq,event_type,payload_json FROM event_log ORDER BY seq"
        ).fetchall()
    catalog = TranscriptCatalog(tmp_path)
    try:
        assert "必须保留回滚脚本。" in catalog.public_handoff(**CHAT, budget=2048)
        write(catalog, "two", "claude-agent", [said("u2", "不要改配置。")])
        assert catalog.read_public_history(**CHAT, ref="#1.0.0")["text"] == "必须保留回滚脚本。"
    finally:
        catalog.close()
    with sqlite3.connect(path) as db:
        after = db.execute(
            "SELECT seq,event_type,payload_json FROM event_log ORDER BY seq"
        ).fetchall()
        mark = db.execute(
            "SELECT COUNT(*) FROM projection_watermarks WHERE projector_name='continuity.requirements'"
        ).fetchone()[0]
    assert after[: len(before)] == before and mark == 1
    assert sum(kind == "continuity.requirement" for _, kind, _ in after) == 1


def test_budget_follows_the_reader_window():
    from qwenpaw.app.chats.harness_history import (
        HANDOFF_BUDGET_BYTES,
        budget_for_window,
    )

    assert HANDOFF_BUDGET_BYTES == 128 * 1024
    # Half the window, one byte per token, between 16 KiB and 128 KiB.
    assert budget_for_window(131072) == 64 * 1024
    assert budget_for_window(1_000_000) == HANDOFF_BUDGET_BYTES
    assert budget_for_window(8192) == 16 * 1024
    assert budget_for_window(None) == budget_for_window(0) == HANDOFF_BUDGET_BYTES


def test_built_in_agent_is_handed_only_the_turns_it_missed(catalog):
    from qwenpaw.runtime.backends.handoff import build_handoff

    def gap():
        resume = catalog.harness_resume_state(**CHAT, harness="qwenpaw")
        handoff = build_handoff(
            catalog, CHAT, after_turn=resume.handoff_after, transport="native",
            budget=16 * 1024, foreign_only=True, recall_tool="recall_history",
        )
        return resume.covered, list(handoff.messages)

    write(catalog, "t1", "qwenpaw", [said("u1", "Q1-own"), said("a1", "A1-own", "assistant")])
    write(catalog, "t2", "claude-agent", [said("u2", "Q2-missed"), said("a2", "A2-missed", "assistant")])
    write(catalog, "t3", "codex", [said("u3", "Q3-missed"), said("a3", "A3-missed", "assistant")])
    covered, parts = gap()
    assert covered == 1
    text = "\n\n".join(t for _, t in parts)
    assert [role for role, _ in parts] == ["user", "assistant", "user", "assistant"]
    assert text.startswith(
        "<system-info>\n[chat history] The turns below happened in this chat since your last turn."
    )
    assert "Q1-own" not in text and all(
        value in text for value in ("Q2-missed", "A2-missed", "Q3-missed", "A3-missed")
    )
    # Once the built-in agent completes a turn, the next one has nothing to add.
    write(catalog, "t4", "qwenpaw", [said("u4", "继续"), said("a4", "A4", "assistant")])
    assert gap() == (4, [])
