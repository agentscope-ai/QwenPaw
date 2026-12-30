# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""The quoted-history handoff between Harnesses and its recall handles."""

import json
import re
import sqlite3
import time
from contextlib import closing
from functools import partial
from types import SimpleNamespace
from typing import get_args
from unittest.mock import AsyncMock, Mock

import pytest
from agentscope.message import Msg

from qwenpaw.agents.context.scroll.continuation_summary import redact_secrets
from qwenpaw.agents.utils.message_processing import _format_uploaded_file_hint
from qwenpaw.app.chats.harness_history import (
    HANDOFF_BUDGET_BYTES,
    HANDOFF_HEADER_LIMIT,
    HANDOFF_ITEM_HEAD_LIMIT,
    HandoffForm,
    budget_for_window,
    public_handoff,
    read_public_history,
)
from qwenpaw.app.chats.harness_redaction import without_secrets
from qwenpaw.app.chats.harness_session import read_harness_resume_state
from qwenpaw.app.chats.session import DatabaseSession
from qwenpaw.app.chats.transcript_recorder import TranscriptRecorder
from qwenpaw.config.config import AgentProfileConfig, ModelSlotConfig
from qwenpaw.providers.provider_manager import ProviderManager
from qwenpaw.runtime.backends.handoff import IncomingHistory, build_handoff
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
    Chats,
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
        returned(
            "Read",
            "done",
            "r",
            is_error=False,
            status="completed",
            output_evidence="reported",
        ),
        returned("Read", "no such file", "e", is_error=True),
        returned(
            "Read",
            "same",
            "p",
            private_detail="hidden-field",
            status="hidden-field",
            state={"trace": "hidden-field"},
            output_evidence="hidden-field",
        ),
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
    success = chat.read_public_history(ref="#1.2.0")
    assert success["status"] == "completed" and success["is_error"] is False
    assert success["output_evidence"] == "reported"
    page = chat.read_public_history(ref="#1.3.0")
    assert page["text"] == "no such file" and page["is_error"] is True
    other = chat.read_public_history(ref="#1.4.0")
    assert "is_error" not in other and "hidden-field" not in str(other)


def test_reused_call_id_matches_the_last_visible_call(chat):
    chat.write(
        "work",
        "codex",
        called("Read", {"path": "first"}, "r"),
        called("Read", {"path": "last"}, "r"),
        called("recall_history", {"query": "hidden"}, "r"),
        returned("Read", "done", "r"),
    )
    _, records, _ = parse(chat.public_handoff(budget=8192))
    by_ref = {ref: text for ref, _, text in records}
    assert 'input={"path":"last"}' in by_ref["#1.3.0"]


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
    handed = str(chat.public_handoff(budget=2048, form="built_in"))
    assert "current-value" in handed and "codex" not in handed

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


HIDDEN = "[secret redacted]"


@pytest.mark.parametrize(
    "name, hidden",
    [
        *((name, True) for name in ("password", "DB_PASSWORD", "api_key")),
        *((name, True) for name in ("apiKey", "githubToken", "X-Api-Key")),
        *((name, True) for name in ("paSSword", "aPiKeY", "sPlUnK_ToKeN")),
        *((name, True) for name in ("AWS_SECRET_ACCESS_KEY", "token2")),
        *((name, True) for name in ("Authorization", "MYSQL_PWD")),
        # These end like "unk", "stop", "page" and "secretary" only without
        # the ends of their words.
        *((name, True) for name in ("SPLUNK_TOKEN", "splunkToken")),
        *((name, True) for name in ("desktop-token", "homepagetoken")),
        *((name, True) for name in ("SECRET_ARGS", "APIKey", "tokenv2")),
        *((name, False) for name in ("token_count", "maxTokens", "PWD")),
        *((name, False) for name in ("nextPageToken", "eos_token", "key")),
        *((name, False) for name in ("unk_token", "UnkToken2", "NextToken")),
        *((name, False) for name in ("secretary", "public_key", "tokenizer")),
    ],
)
def test_a_value_is_hidden_by_its_name(name, hidden):
    for value in ("p9", 42, ["p9"], {"value": "p9"}):
        record = {name: value, "next": [1]}
        shown = {name: HIDDEN if hidden else value, "next": [1]}
        text = json.dumps(record, indent=2)
        for whole in (record, text):
            assert json.loads(without_secrets(whole)) == shown
        # Cut off, also within the string around it, and with a note behind.
        for part in (text[:-1], json.dumps(text)[:-1], text + "\n[hint]"):
            assert without_secrets(part) == (HIDDEN if hidden else part)
    # That none is set says something, and is no secret.
    for value in (None, "", True, False):
        text = json.dumps({name: value})
        assert without_secrets(text) == text


ENV = "PWD=/KEEP\nDB_PASSWORD=$HEAD\\ a,b(c&d'eTAIL\nHOST=KEEP\n"
QUOTED = json.dumps({"password": 'HEAD"9 TAIL\\', "n": "KEEP"})
ESCAPED = (
    r'{"out":"{\u0022password\u0022:\u0022HEAD\\\u00229 TAIL\u0022,'
    r'\u0022n\u0022:\u0022KEEP\u0022}","n":"KEEP"}'
)
# The summary rule for the login in a URL reads on to the next field here.
CROSSED = '{"url":"https://x.io","password":"HEAD@TAIL","n":1}'
LABEL = "PRIVATE KEY"
BLOCK = f"-----BEGIN {LABEL}-----\npassword=HEAD\nTAIL\n-----END {LABEL}-----"


@pytest.mark.parametrize(
    "text",
    [
        # A name twice, one in escapes.
        '{"password":"HEAD","password":null,"pass\\u0077ord":"TAIL","n":"KEEP"}',
        '{"api\\/key":\n  "HEAD.TAIL",\n  "n": "KEEP"\n}',
        # JSON in JSON in JSON. A quote can be written as an escape.
        json.dumps({"body": json.dumps({"body": QUOTED}), "n": "KEEP"}),
        ESCAPED,
        json.dumps({"log": ESCAPED, "n": "KEEP"}),
        # What is hidden already does not count.
        f'{{"note":"{HIDDEN} {HIDDEN} KEEP","log":{ESCAPED}}}',
        # Hide only the affected string inside a larger document.
        r'{"out":"{\"password\":\"HEAD.TAIL","n":"KEEP"}',
        json.dumps({"log": "got " + CROSSED, "n": "KEEP"}),
        json.dumps([{"type": "text", "text": CROSSED}, "KEEP"]),
        # The summary rules recognize the assignment after decoding.
        r'{"log":"password\u003dHEAD.TAIL","n":"KEEP"}',
        json.dumps({"proof": BLOCK, "n": "KEEP"}),
    ],
)
def test_a_document_keeps_all_but_the_values_named_as_secrets(text):
    shown = without_secrets(text)
    assert "HEAD" not in shown and "TAIL" not in shown and HIDDEN in shown
    assert shown.count("KEEP") == text.count("KEEP")
    # The same data supplied as an object produces equivalent JSON.
    assert json.loads(without_secrets(json.loads(text))) == json.loads(shown)


def test_redaction_preserves_duplicate_keys_and_numeric_literals():
    numbers = "[1e400,1e-400,1.1234567890123456789,1.10,-0]"
    text = (
        '{"token":"p9","token":null,"db://a:b@h":1,'
        f'"db://c:d@h":{numbers}}}'
    )
    expected = (
        f'{{"token":"{HIDDEN}","token":null,'
        f'"{HIDDEN}h":1,"{HIDDEN}h":{numbers}}}'
    )
    assert without_secrets(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        # Cut off within the value, and within the string around it.
        '{"n":"KEEP","password":"HEAD.TAIL',
        '{"n":"KEEP","password":{"a":["HEAD", "TAIL"',
        json.dumps({"body": QUOTED})[:-9] + "\n<<<TRUNCATED>>>",
        ESCAPED[: ESCAPED.index("TAIL") + 4],
        # Cut off at both ends of a string that holds JSON.
        r'\"password\":\"HEAD\\\"9TAIL\\\\\",\"apiKey\":[\"HEAD\"],\"n\":1}","n":"KEEP"',
        # With a note behind it, in a log and in the repr of a dict.
        '{"api\\/key":"HEAD.TAIL","n":"KEEP"}\n[hint] KEEP',
        f'5" of KEEP\n{ESCAPED}\ngot "password": HEAD.TAIL, "n": "KEEP"\n{ENV}',
        repr({"body": QUOTED, "in": json.dumps([QUOTED]), "n": "KEEP"}),
        # The summary rules hide across fields, or a quote with the secret.
        CROSSED,
        json.dumps(BLOCK.split("\n")),
        json.dumps({"cmd": 'echo "token=HEAD.TAIL" x', "n": "KEEP"}),
        # No secret is set here. Such a text is hidden all the same.
        'headers = {"Authorization": HEAD + TAIL}',
        '{"api_key":null,"n":"KEEP"}\n[hint] KEEP',
    ],
)
def test_a_text_is_hidden_whole_where_a_secret_cannot_be_told_apart(text):
    assert without_secrets(text) == HIDDEN


@pytest.mark.parametrize(
    "text",
    [
        "password=HEAD.TAIL KEEP --api-key=HEAD.TAIL KEEP",
        "Authorization: Bearer\n  HEAD.TAIL.HEAD\nHost: KEEP",
        BLOCK,
        # This ends at a space, but no such end is in what was written.
        r'{"msg":"password=before\u0020HEAD"}',
    ],
)
def test_what_the_summary_rules_hide_stays_hidden(text):
    shown = without_secrets(text)
    assert "HEAD" not in shown and shown == redact_secrets(text) != text


@pytest.mark.parametrize(
    "text",
    [
        # Not every secret is hidden. These have no name that JSON would give
        # them, and only the summary rules can find one.
        ENV,
        json.dumps([{"type": "text", "text": ENV}, "KEEP"], indent=1),
        "AWS_SECRET_ACCESS_KEY=HEAD.TAIL",
        "数据库password=HEAD.TAIL KEEP --api-key=HEAD.TAIL KEEP",
        r'{"run":"A_TOKEN=\u0022\u0022 B_TOKEN=\u0022HEAD 9 TAIL\u0022 KEEP"}',
        '{"name":"password", "value":"HEAD.TAIL"}',
        r'{"\u005cu0070assword":"HEAD.TAIL", "host":"KEEP"}',
        repr({"password": "HEAD.TAIL", b"cookie": b"HEAD; TAIL"}),
        json.dumps({"out": repr({"password": "HEAD'9 \" TAIL"})}),
        "db:\n  password: HEAD isn't 9 TAIL\n  host: KEEP\n",
        'Cookie: theme="dark"; sid=HEAD.TAIL\r\nHost: KEEP\r\n',
        "curl -H 'Cookie: a=b; sid=HEAD.TAIL' https://KEEP/x",
    ],
)
def test_other_text_gets_the_summary_rules_alone(text):
    assert without_secrets(text) == redact_secrets(text)


@pytest.mark.parametrize(
    "text",
    [
        '{ "a":1.0,  "a" : 7, "token_count":[ ] }',
        '{ "a": 1e400, "b": [1.10, NaN], "password": null, "token" : "" }',
        r'{"out":"{\u0022n\u0022:\u00221',
        r'[{"text": "{\"n\" : 1e5, \"icon\": \"\\ud83d\"}"}, "\u4e2d\ud83d"]',
        '{"env":["A_TOKEN=","B=1"],"text":"B_TOKEN=\\nA_TOKEN=","n":1}',
        'f(token=None, n=1)\nf(input("Password: "), "token=" + x)',
        # The working directory is none, also where its quotes are escaped.
        r"log {\"PWD\":\"/srv\",\"next_token\":\"p9\"}",
        "",
        None,
        {},
        0,
        True,
    ],
)
def test_what_holds_no_secret_stays_as_it_is(text):
    shown = without_secrets(text)
    assert shown == text and type(shown) is type(text)


def test_half_of_a_surrogate_pair_can_still_be_encoded():
    text = r'{"icon":"\ud83d","log":"{\"icon\":\"\\ud83d\"}","token":"p9"}'
    for value in (text, json.loads(text), json.dumps({"out": text})):
        shown = without_secrets(value)
        assert "p9" not in shown and shown.encode().count(b"ud83d") == 2
    assert json.loads(without_secrets(text)) == {
        **json.loads(text),
        "token": HIDDEN,
    }


def test_only_what_is_nested_too_deep_is_hidden():
    deep = "[" * 100_000 + "]" * 100_000
    assert without_secrets(deep) == HIDDEN
    assert json.loads(without_secrets({"log": deep, "n": "KEEP"})) == {
        "log": HIDDEN,
        "n": "KEEP",
    }


def test_a_long_name_is_read_once():
    """Its digits were read again from each of them on, for minutes here."""
    value = {"1" * 200_000 + "a": "p9"}
    started = time.process_time()
    assert json.loads(without_secrets(value)) == value
    assert without_secrets("1" * 200_000 + "a") == "1" * 200_000 + "a"
    assert time.process_time() - started < 5


def test_no_reader_is_given_a_value_named_as_a_secret(chat):
    secret = {"DB_PASSWORD": "hunter-2", "token_count": 7}
    secret["SPLUNK_TOKEN"] = "hunter-2"
    deep = "hunter-2"
    for _ in range(200):
        deep = [deep]
    # What a plugin reports is its own, and pairs a result with its call.
    odd = "token=hunter-2"
    chat.write(
        "t1",
        "codex",
        "question-shown password=hunter-2",
        called("deploy", {"env": secret, "n": "arg-shown"}, "a"),
        returned("deploy", {"result": secret, "n": "dict-shown"}, "a"),
        called("deploy", json.dumps({"env": secret}), "b"),
        returned("deploy", json.dumps(secret) + "\n" + "x" * 9000, "b"),
        returned("deep", {"password": deep}, "c", state=odd, is_error=True),
        # Long enough to be folded, with the arguments of its call.
        called("fold", {"githubToken": "hunter-2", "n": "call-shown"}, odd),
        returned("fold", "y" * 60000 + "last-shown", odd, status=odd),
        "answer-shown\npassword: hunter-2",
    )
    for form in get_args(HandoffForm):
        handed = str(chat.public_handoff(form=form, budget=32 * 1024))
        assert "hunter-2" not in handed and "[folded]" in handed
        for shown in ("question", "arg", "dict", "call", "answer"):
            assert handed.count(shown + "-shown") == 1
        assert "token_count" in handed and HIDDEN in handed
    assert not chat.read_public_history(query="hunter-2")["matches"]
    found = chat.read_public_history(query="dict-shown")["matches"]
    pages = [chat.read_public_history(ref=f"#1.{n}.0") for n in range(9)]
    assert "hunter-2" not in f"{found}{pages}"
    assert "question-shown" in pages[0]["text"] and "arg-shown" in str(pages)
    assert pages[5]["is_error"] is True and "state" not in pages[5]
    assert "status" not in pages[7]
    # The Console and the record itself keep what was said and returned.
    kept = [str(message.content) for message in chat.get_page().messages]
    assert sum("hunter-2" in text for text in kept) == 9


def test_messages_and_the_names_of_tools_get_the_summary_rules_alone(chat):
    """What JSON names is looked for in what tools were given and returned."""
    text = 'use {"password": "p9"}, not token=hunter-2'
    shown = 'use {"password": "p9"}, not [secret redacted]'
    chat.write(
        "t1",
        "codex",
        said("question " + text, "user", FileContent(file_name=text)),
        called("run " + text, {"token": "p8"}, "a"),
        # A tool may have no name.
        called(None, {"token": "p8", "n": "arg-shown"}, "b"),
        "answer " + text,
    )
    for form in get_args(HandoffForm):
        handed = str(chat.public_handoff(form=form, budget=32 * 1024))
        assert "hunter-2" not in handed and "p8" not in handed
        for source in ("question ", "[tool_call name=run ", "answer "):
            assert source + shown in handed
    [found] = chat.read_public_history(query="answer")["matches"]
    assert found["excerpt"] == "answer " + shown
    # The name of a tool can be searched for and read like the rest.
    [found] = chat.read_public_history(query="run use")["matches"]
    record = chat.read_public_history(ref=found["ref"])["text"]
    assert json.loads(record)["name"] == "run " + shown
    [found] = chat.read_public_history(query="arg-shown")["matches"]
    record = chat.read_public_history(ref=found["ref"])["text"]
    assert json.loads(record)["name"] is None and "p8" not in record


def test_the_built_in_agent_is_handed_only_what_another_harness_ran(chat):
    def incoming():
        history = IncomingHistory.read(chat.catalog, CHAT)
        return history, (history.has_external_history, history.after_turn)

    assert incoming()[1] == (False, None)
    # A gap that nothing ties to a Harness is not handed over.
    chat.begin("t1", None, "Q1-unknown", "A1-unknown")
    chat.end("t1", "completed")
    assert chat.resume("qwenpaw").handoff_after == 0
    history, found = incoming()
    assert found == (False, None) and history.parts == []
    # Zero is a gap from the start, not the lack of one.
    chat.write("t2", "codex", "Q2-missed", "A2-missed")
    history, found = incoming()
    assert found == (True, 0) and history.parts is None
    history.prepare(None)
    assert "Q2-missed" in str(history.parts)
    # With nothing left to hand over, the record can still be looked up.
    chat.write("t3", "qwenpaw", "Q3", "A3")
    history, found = incoming()
    assert found == (True, None) and history.parts == []


@pytest.mark.parametrize(
    "answered_by, quoted",
    [
        (None, True),
        (Phase.PRE_DISPATCH, True),
        (Phase.POST_DISPATCH, True),
        (Phase.PRE_AGENT_BUILD, True),
        (Phase.PRE_EXECUTE, True),
        # A gap may hold nothing that can be quoted.
        (None, False),
        (Phase.PRE_EXECUTE, False),
    ],
)
async def test_a_reply_without_the_agent_leaves_missed_turns_waiting(
    chat,
    answered_by,
    quoted,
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
    async def build(_, ctx):
        ctx.extras["harness_handoff"].prepare(32768)

    monkeypatch.setattr(AgentBuilder, "build", build)
    read = Mock(wraps=chat.catalog.public_handoff)
    if not quoted:
        read = Mock(return_value=[])
    mark = Mock(wraps=chat.catalog.record_delivery)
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
    with monkeypatch.context() as spied:
        spied.setattr(chat.catalog, "public_handoff", read)
        spied.setattr(chat.catalog, "record_delivery", mark)
        async for event in runtime.run(request):
            await recorder.observe(event)
    assert recorder.finished
    # The gap is read once, whether or not the agent was built, and marked
    # once if it holds anything.
    read.assert_called_once()
    marks = [call.kwargs["phase"] for call in mark.call_args_list]
    assert marks.count("unread") == (1 if quoted else 0)
    if not quoted:
        return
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


class ModelResolved(Exception):
    """Stops a build once the model of the turn is known."""


@pytest.mark.parametrize("smaller", [None, "chat", "request", "fallback"])
async def test_missed_turns_are_cut_for_the_model_the_turn_runs_with(
    chat,
    tmp_path,
    monkeypatch,
    smaller,
):
    """The Agent's model is large. The chat may have saved a smaller one, the
    request may name one, or another may be built in place of the Agent's."""
    windows = {"large": 262144, "small": 32768}
    long = "A2 " + "long " * 8000
    chat.write("t1", "qwenpaw", "Q1", "A1")
    chat.write("t2", "codex", "Q2", long)
    small = {"provider_id": "p", "model": "small"}
    config = AgentProfileConfig(
        id="agent",
        name="Agent",
        active_model=ModelSlotConfig(provider_id="p", model="large"),
    )
    provider = SimpleNamespace(enabled=True, get_context_size=windows.get)
    manager = SimpleNamespace(get_provider=lambda _: provider)
    # The factory builds the model it is asked for, or names the one it
    # built in its place.
    replaced = "p:small" if smaller == "fallback" else ""
    built = SimpleNamespace(model_key=replaced), None
    skills = "qwenpaw.agents.skill_system."
    for target, stub in (
        ("qwenpaw.config.config.load_agent_config", lambda _: config),
        (skills + "ensure_skills_initialized", Mock()),
        (skills + "resolve_effective_skills", Mock(return_value=[])),
        (
            "qwenpaw.agents.model_factory.create_model_and_formatter",
            Mock(return_value=built),
        ),
    ):
        monkeypatch.setattr(target, stub)
    monkeypatch.setattr(ProviderManager, "get_instance", lambda: manager)
    for step, stub in (
        ("_init_governor", Mock(return_value=None)),
        (
            "_collect_driver_tools_and_prompts",
            AsyncMock(return_value=([], [])),
        ),
        # Nothing that is built after the model matters here.
        ("_build_offloader", Mock(side_effect=ModelResolved)),
    ):
        monkeypatch.setattr(AgentBuilder, step, stub)
    turns = []

    async def hook(_, ctx):
        turns.append(ctx)
        return HookResult()

    plugins = SimpleNamespace(
        hook_registry=SimpleNamespace(run=hook),
        slash_command_registry=SimpleNamespace(
            dispatch=AsyncMock(return_value=None),
        ),
        modes=(),
        active_mode_names=lambda _: set(),
    )
    saved = {"runtime_context": {"model": small}} if smaller == "chat" else {}
    runtime = Runtime(
        workspace=SimpleNamespace(
            transcript_store=chat.catalog,
            plugins=plugins,
            chat_manager=Chats(meta=saved),
            workspace_dir=tmp_path,
            agent_id="agent",
        ),
        app_services=None,
        project_harness_history=True,
    )
    named = {"model_slot_override": small} if smaller == "request" else {}
    request = AgentRequest(**CHAT, input=[said("Q3")], **named)
    with pytest.raises(ModelResolved):
        async for _ in runtime.run(request):
            pass
    handed = "".join(
        text for _, text in turns[0].extras["harness_handoff"].parts
    )
    budget = budget_for_window(windows["small" if smaller else "large"])
    assert "Q2" in handed and len(handed.encode()) <= budget
    assert handed.count(long) == (1 if len(long) < budget else 0)


@pytest.mark.parametrize(
    "history, handed, reads",
    [
        # Not a chat that a user opened in the Console.
        (None, None, False),
        # Without other Harnesses it still drops the copies of a bridge.
        ((False, None, []), [], False),
        ((True, None, []), [], True),
        ((True, 0, None), [("user", "quoted")], True),
        ((True, 0, []), [], True),
    ],
)
async def test_the_agent_is_built_with_what_it_missed_and_a_way_to_read_it(
    chat,
    tmp_path,
    monkeypatch,
    history,
    handed,
    reads,
):
    config = AgentProfileConfig(
        id="agent",
        name="Agent",
        active_model=ModelSlotConfig(provider_id="p", model="large"),
    )
    skills = "qwenpaw.agents.skill_system."
    built = {}

    def agent(**kwargs):
        built.update(kwargs)
        raise ModelResolved

    toolkit = AsyncMock(return_value=None)
    for target, stub in (
        ("qwenpaw.config.config.load_agent_config", lambda _: config),
        (
            "qwenpaw.config.config.get_model_max_input_length",
            lambda _: 32768,
        ),
        (skills + "ensure_skills_initialized", Mock()),
        (skills + "resolve_effective_skills", Mock(return_value=[])),
        (
            "qwenpaw.agents.model_factory.create_model_and_formatter",
            lambda *_, **__: (SimpleNamespace(model_key=""), None),
        ),
        ("qwenpaw.agents.react_agent.QwenPawAgent", agent),
    ):
        monkeypatch.setattr(target, stub)
    for step, stub in (
        ("_init_governor", Mock(return_value=None)),
        (
            "_collect_driver_tools_and_prompts",
            AsyncMock(return_value=([], [])),
        ),
        ("_collect_context_recall_tools", lambda *_: []),
        ("_build_offloader", Mock()),
        ("_build_scroll_components", AsyncMock(return_value=None)),
        ("build_toolkit", toolkit),
        ("build_prompt", Mock(return_value="")),
        ("_build_middlewares", Mock(return_value=[])),
    ):
        monkeypatch.setattr(AgentBuilder, step, stub)
    read = Mock(return_value=[("user", "quoted")])
    monkeypatch.setattr(chat.catalog, "public_handoff", read)
    workspace = SimpleNamespace(
        transcript_store=chat.catalog,
        chat_manager=Chats(),
        workspace_dir=tmp_path,
        agent_id="agent",
        plugins=SimpleNamespace(modes=(), active_mode_names=lambda _: set()),
    )
    # The turn that the builder is given, as the runtime starts it.
    ctx = Runtime(workspace=workspace, app_services=None)._build_context(
        AgentRequest(**CHAT, input=[said("Q")]),
    )
    if history is not None:
        ctx.extras["harness_handoff"] = IncomingHistory(
            chat.catalog,
            CHAT,
            *history,
        )
    with pytest.raises(ModelResolved):
        await AgentBuilder(app_services=None).build(ctx)
    assert built["harness_handoff"] == handed
    tools = [tool.name for tool in toolkit.call_args.kwargs["extra_tools"]]
    assert ("recall_history" in tools) is reads
    # What was prepared before, or lacks a gap, is not read here.
    waiting = history is not None and history[2] is None
    assert read.call_count == (1 if waiting else 0)
    if waiting:
        assert read.call_args.kwargs["budget"] == budget_for_window(32768)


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
        handed = store.public_handoff(
            **who,
            form="inline",
            budget=4096,
        )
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
    target = chat.catalog.find_message_position(
        **ended,
        message_id=command.id,
        latest_only=True,
    )
    assert target is None
    # A copy of a session that no user opened is its turns alone, as it always
    # was: no clear, and nothing of the built-in agent's runtime.
    plain = fork(chat, "wipe", name="plain", own=False)
    assert chat.catalog.read_runtime_state(**plain) is None
    assert texts[0] in chat.catalog.public_handoff(
        **plain,
        form="inline",
        budget=4096,
    )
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


def _read_steps(tmp_path, read):
    """Count SQLite work in batches of 50 instructions."""
    count = 0

    def tick():
        nonlocal count
        count += 1

    [path] = (tmp_path / "transcripts").glob("*.db")
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.set_progress_handler(tick, 50)
        read(db, session_id="chat")
    return count


def test_the_work_to_read_a_chat_grows_with_its_length(chat, tmp_path):
    """Four times the turns are about four times the steps of SQLite, not
    sixteen: no reader walks the whole chat again for each turn or tool."""

    def write(first, last):
        for n in range(first, last):
            # Every fourth turn is regenerated by the one after it.
            again = {"replaces_turn_id": f"t{n - 1}"} if n % 4 == 0 else {}
            chat.write(
                f"t{n}",
                "codex",
                f"Q{n}",
                called("Read", {"n": n}, f"k{n}"),
                returned("Read", f"OUT-{n}", f"k{n}"),
                f"A{n}",
                cwd="/project",
                **again,
            )

    write(1, 9)
    storage_id = chat.storage_id_for()
    readers = {
        "resume": partial(
            read_harness_resume_state,
            harness="codex",
            storage_id=storage_id,
            store_path=chat.catalog._store_path(storage_id),
        ),
        "search": partial(
            read_public_history,
            storage_id=storage_id,
            query="absent",
            include_harness=True,
        ),
        **{
            form: partial(public_handoff, budget=1 << 20, form=form)
            for form in get_args(HandoffForm)
        },
    }

    def steps():
        return {
            name: _read_steps(tmp_path, read) for name, read in readers.items()
        }

    short = steps()
    write(9, 33)
    for name, count in steps().items():
        assert count < 6 * short[name], name


def test_matching_tool_results_scales_with_calls_in_one_turn(chat, tmp_path):
    def steps(count, after_turn):
        tools = []
        for n in range(count):
            tools.append(called("Read", {"n": n}, f"k{n}"))
            tools.append(returned("Read", f"OUT-{n}", f"k{n}"))
        chat.write(f"t{count}", "codex", "Q", *tools, "A")
        read = partial(
            public_handoff,
            form="inline",
            budget=1 << 20,
            after_turn=after_turn,
        )
        return _read_steps(tmp_path, read)

    short = steps(8, after_turn=0)
    assert steps(32, after_turn=1) < 6 * short


def test_budget_follows_the_reader_window():
    assert HANDOFF_BUDGET_BYTES == 128 * 1024
    # Half the window, one byte per token, and at most 128 KiB.
    for window, budget in (
        (131072, 64 * 1024),
        (1_000_000, HANDOFF_BUDGET_BYTES),
        (8192, 4096),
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
            'input={"[secret redacted]host":1,"[secret redacted]host":2,'
            f'"file_path":"batch-{n}.log"}}\n'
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
    for form in get_args(HandoffForm):
        for after in (0, 1):
            history = str(
                chat.public_handoff(budget=4096, after_turn=after, form=form),
            )
            assert "Not confirmed finished: turn 2." in history
            assert ("Inspect action.log." in history) is forwarded
            for hidden in ("req_Blocked", "unverified claim", "never sent"):
                assert hidden not in history
    page = chat.read_public_history(ref="#2.0.0")
    assert page["text"] == "Inspect action.log."
    assert page["execution"] == "unconfirmed"
    assert chat.delivery_status(turn_id="once") == "unknown"


def test_a_turn_taken_up_from_a_correction_keeps_what_came_before(chat):
    """The built-in agent answers the correction again, not the question."""
    chat.write("t1", "codex", "Q1-codex", "A1-codex")
    correction = said("Q2-corrected")
    correction.metadata = {"input_kind": "steer"}
    chat.write(
        "t2",
        "qwenpaw",
        "Q2-own",
        "A2-draft",
        correction,
        said("A2-replaced", "assistant"),
    )
    again = dict(replaces_turn_id="t2", replaces_from_ordinal=2)
    chat.begin("t3", "qwenpaw", "Q2-corrected", "A3-new", **again)
    # The turn still stands up to the correction, and was handed Codex's
    # turn with its question. Its replacement is not handed that again.
    assert chat.resume("qwenpaw").covered == 2
    handed = chat.public_handoff(budget=4096)
    assert "Q2-own" in handed and "A2-draft" in handed
    assert "A2-replaced" not in handed
    chat.end("t3", "completed")
    handed = chat.public_handoff(budget=4096)
    for kept in ("Q2-own", "A2-draft", "Q2-corrected", "A3-new"):
        assert kept in handed
    assert "A2-replaced" not in handed


@pytest.mark.parametrize("output", [None, "tool", "partial"])
def test_quota_warning_requires_output_but_keeps_delivery_guard(chat, output):
    chat.write("ok", "qwenpaw", "Book club", "Six people")
    replies = {"tool": [called("write", {}, "call")], "partial": ["Writing…"]}
    chat.begin(
        "limited",
        "claude-agent",
        "Make a note",
        *replies.get(output, ()),
        dispatch={},
        claim_delivery=True,
    )
    error = {"code": "harness_provider_quota"}
    chat.end("limited", "failed", error=error)
    assert chat.latest_delivery_notice() == ("unknown" if output else None)
    assert chat.delivery_status(turn_id="limited") == "unknown"
    state = chat.resume("qwenpaw")
    assert state.needs_handoff is bool(output)
    delta = chat.public_handoff(
        budget=4096,
        after_turn=state.covered,
        form="built_in",
    )
    assert bool(delta) is bool(output)
    assert chat.resume().needs_handoff
    packet = chat.public_handoff(budget=4096)
    assert "Six people" in packet
    for history in (str(delta), packet):
        assert ("Not confirmed finished: turn 2." in history) is bool(output)
        assert "Make a note" not in history
    page = chat.read_public_history(ref="#2.0.0")
    assert page["text"] == "Make a note"


def test_built_in_agent_is_handed_only_the_turns_it_missed(chat, tmp_path):
    def gap():
        resume = chat.resume("qwenpaw")
        handoff = build_handoff(
            chat.catalog,
            CHAT,
            form="built_in",
            after_turn=resume.handoff_after,
            budget=16 * 1024,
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
    # An external Harness gets the same records and the same note, without
    # the line on attribution, whether as text or as items of its thread.
    note += "</system-info>"
    again = {"after_turn": 1, "budget": 16 * 1024}
    inline = chat.public_handoff(**again)
    assert parse(inline)[1] == parse(packet)[1]
    (role, item), *items = chat.public_handoff(form="items", **again)
    assert role == "user" and items == [
        ("user", asked),
        *parts[1:-1],
        ("assistant", parts[-1][1].removesuffix("\n\n" + SEAM + "\n")),
    ]
    told = [line for line in note.split("\n") if "who acted" not in line]
    assert item.split("\n") == told and len(told) < len(note.split("\n"))
    assert parse(inline)[0].strip("\n").split("\n") == told[:-1]
    # Once the built-in agent completes a turn, the next one has nothing to add.
    chat.write("t4", "qwenpaw", "继续", "A4")
    assert gap() == (4, [])
    state = chat.resume("qwenpaw")
    assert state.has_external_history and not state.needs_handoff
    chat.write_runtime_state(state={}, reset_context=True)
    assert not chat.resume("qwenpaw").has_external_history
