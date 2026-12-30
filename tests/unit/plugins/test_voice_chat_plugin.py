# -*- coding: utf-8 -*-
"""What the Voice Chat plugin decides in the host's process."""

from html import escape
from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest

from .voice_chat_support import load


def test_plugin_registers_the_selected_provider_model():
    plugin = load("plugin").plugin
    ctx = SimpleNamespace(config={}, register_extension=Mock())

    def selection():
        plugin.register(ctx)
        spec = ctx.register_extension.call_args.args[1]
        return spec.provider_id, spec.model

    assert selection() == ("", "")
    ctx.config.update(provider_id="openai", model="gpt-live-1.2")
    assert selection() == ("openai", "gpt-live-1.2")
    ctx.config["provider_id"] = []
    with pytest.raises(ValueError):
        selection()


def test_startup_context_selects_task_and_voice_independently():
    startup = load("plugin").StartupContext(memory=True)
    tasks = [{"role": "user", "content": f"task {i}"} for i in range(100)]
    voice = [
        {"role": "assistant", "content": f"spoken {i}."} for i in range(100)
    ]
    first, start, *body, end, last = startup(
        reversed(tasks),
        voice,
        "prior state",
    )
    assert first["role"] == "developer" and "prior state" in first["content"]
    assert start["content"].startswith("<recent_background_task_conversation>")
    assert end["content"].startswith("</recent_background_task_conversation>")
    assert body == tasks[90:]
    assert last["role"] == "user"
    assert "spoken 89." not in last["content"]
    assert "ASSISTANT: spoken 90." in last["content"]
    assert "ASSISTANT: spoken 99." in last["content"]


def test_desktop_long_history_and_latest_correction():
    startup = load("plugin").CallState().startup
    rows = [
        {
            "role": "user" if i % 2 else "assistant",
            "content": ("开头只读" + f"{i:03}" + "原来的设计需要重新讨论。" * 300)[:1593]
            + "末尾改为仅预览",
        }
        for i in range(1, 101)
    ]
    # Measured against Desktop's readRecentThreadMessages and initialItems.
    items = startup(reversed(rows), [], "")
    assert len(items) == 11  # ten task messages plus the closing instruction
    assert len(items[0]["content"]) == 53
    assert "…earlier continuity truncated…" in items[0]["content"]
    assert [it["content"] for it in items[1:-1]] == [
        row["content"][-1200:] for row in rows[-9:]
    ]
    assert sum((len(it["content"].encode()) + 3) // 4 for it in items) == 8192
    words = "开头只读" + "长" * 1889 + "末尾改为仅预览"
    user = {"role": "user", "content": words}
    _, task, _, spoken = startup([user], [user], "")
    assert task["content"] == words[-1200:]
    assert words[:1200] in spoken["content"]
    assert "末尾改为仅预览" not in spoken["content"]


def test_startup_budget_respects_item_limits_and_utf8_boundaries():
    plugin = load("plugin")
    items = [{"role": "user", "content": str(i)} for i in range(130)]
    assert plugin._initial_items(items) == items[-128:]
    final = {"role": "assistant", "content": "a" * (32768 - 100)}
    memory = {"role": "developer", "content": "前" * 100 + "尾" * 100}
    early, latest = plugin._initial_items([memory, final])
    assert latest == final
    head, tail = early["content"].split("\n…memory summary truncated…\n")
    assert head == "前" * 5 and tail == "尾" * 17
    mixed = {**memory, "content": "前" * 100 + "x" * 100}
    early, _ = plugin._initial_items([mixed, final])
    assert early["content"].endswith("x" * 53)  # 68 bytes less 5 whole 前
    assert plugin._initial_items(
        [memory, {**final, "content": "b" * 32768}]
    ) == [
        {**final, "content": "b" * 32768},
    ]


def test_startup_settings_use_desktop_ranges_and_utf16_lengths():
    policy = load("plugin").StartupContext
    assert (
        policy.from_config(
            {
                "realtime_continuity_max_items": 21,
                "realtime_continuity_max_text_length": 99,
            }
        )
        == policy()
    )
    startup = policy.from_config(
        {
            "realtime_continuity_max_items": 1,
            "realtime_continuity_max_text_length": 100,
        },
    )
    rows = [{"role": "user", "content": "🎤" * 70}] * 5
    _, user, _ = startup(rows, [], "private")
    assert user["content"] == "🎤" * 50
    # The summary can repeat private text, so only a clear yes sends it.
    for value, sent in ((True, True), (False, False), (None, False)):
        startup = policy.from_config(
            {"realtime_memory_summary_enabled": value},
        )
        assert ("private" in str(startup(rows, [], "private"))) == sent
    disabled = policy.from_config({"realtime_continuity_enabled": False})
    assert disabled(rows, rows, "") == []


def test_calls_and_runs_share_no_state():
    ctx = SimpleNamespace(config={}, register_extension=Mock())
    load("plugin").plugin.register(ctx)
    spec = ctx.register_extension.call_args.args[1]
    one, two = spec.state(), spec.state()
    # The same IDs, as two providers may well use them.
    for call in (one, two):
        assert call.start("s").forward
        call.caption("s", "Yes", ["p"], [("p", "Yes")])
    (line,) = one.close().lines
    assert (line.text, line.playing, line.interrupted) == ("Yes", False, True)
    assert not one.playing and list(two.playing) == ["s"]
    (line,) = two.finish("s", "all").lines
    assert (line.text, line.playing, line.interrupted) == ("Yes", False, False)

    first, second = one.replies(False), two.replies(True)
    one.handoff("event", "a")
    first.settle("event")
    assert first.complete("m") == "a"
    assert first.complete("m") is None
    assert second.complete("m") == ""
    two.handoff("event", "b")
    second.settle("event")
    assert second.complete("n") == "b" and first.complete("n") == "a"


def test_a_new_delegation_is_active_before_a_run_takes_it():
    call = load("plugin").CallState()
    run = call.replies(True)
    assert run.complete("a") == ""
    call.handoff("e1", "1")
    run.settle("e1")
    call.handoff("e2", "2")
    # That the run took the first one is reported late.
    run.settle("e1")
    assert run.complete("b") == "2"
    assert run.complete("b") is None
    # An ID can come back in a new event, but an event cannot.
    call.handoff("e3", "2")
    call.handoff("e1", "1")
    assert run.complete("c") == "2"


def test_a_run_ends_only_a_delegation_that_no_later_run_gets():
    call = load("plugin").CallState()
    old = call.replies(False)
    call.handoff("e1", "1")
    old.settle("e1")
    call.handoff("e2", "1")  # the same ID, for a request that is not here
    old.settle("e1")
    old.finish()
    new = call.replies(False)
    new.settle("e2")
    old.finish()  # late, or again
    call.settle("e2")  # a run has it already
    call.replies(True).finish()
    assert new.complete("a") == "1"
    new.finish()
    assert call.replies(True).complete("a") == ""
    # The run was over when its answer to the request arrived.
    late = call.replies(False)
    call.handoff("e3", "3")
    late.finish()
    assert call.replies(True).complete("a") == "3"
    late.settle("e3")
    assert call.replies(True).complete("a") == ""
    # Neither do calls share it, nor does anything outlive one.
    call.handoff("e4", "4")
    assert load("plugin").CallState().replies(True).complete("a") == ""
    call.close()
    assert call.replies(True).complete("a") == ""


def test_a_dropped_delegation_never_reaches_a_later_run():
    call = load("plugin").CallState()
    call.handoff("e1", "1")
    call.settle("e1")
    run = call.replies(True)
    assert run.complete("a") == ""
    run.finish()
    # It ends with the run it arrived in, even if it is dropped afterwards.
    old = call.replies(False)
    call.handoff("e2", "2")
    old.finish()
    typed = call.replies(True)
    call.settle("e2")
    assert typed.complete("a") == ""
    typed.finish()
    # A repeated one with nothing new does not take the first one along.
    call.handoff("e3", "3")
    call.handoff("e4", "3")
    call.handoff("e5", "5")
    for event in ("e4", "e5"):
        call.settle(event)
    run = call.replies(False)
    run.settle("e3")
    assert run.complete("a") == "3"
    call.handoff("e6", "6")
    call.settle("e6")  # as in Codex, the later one has the rest of this run
    assert run.complete("b") == "6"
    run.finish()
    assert call.replies(True).complete("a") == ""


@pytest.mark.parametrize("accepted", [True, False])
@pytest.mark.parametrize("a_ends_first", [True, False])
def test_a_replaced_delegation_never_comes_back(accepted, a_ends_first):
    call = load("plugin").CallState()
    a = call.replies(False)
    call.handoff("e1", "A")
    if accepted:
        a.settle("e1")
    b = call.replies(False)
    call.handoff("e2", "B")
    b.settle("e2")
    a.settle("e1")  # late, or again
    if a_ends_first:
        a.finish()  # it does not clear the later one
    assert b.complete("m") == "B"
    b.finish()
    assert call.replies(True).complete("unrelated") == ""
    a.settle("e1")
    assert call.replies(True).complete("unrelated") == ""


def test_v3_delegation_budget_is_independent_of_the_transcript():
    policy = load("plugin").CallState().transcript
    text = "用户的要求" * 500
    delta = "user: " + text + "\nassistant: <done> & over"
    root = ElementTree.fromstring(policy.render(delta, text))
    assert root.findtext("transcript_delta") == delta
    assert root.findtext("input") == text[:1364] + "…"
    assert policy.render("user: keep", "").count("user: keep") == 1
    assert "<transcript_delta>" not in policy.render("", "already recorded")


@pytest.mark.parametrize("sign", ["&", "<", ">"])
def test_a_shortened_request_never_ends_within_an_entity(sign):
    render = load("plugin").CallState().transcript.render
    entity = escape(sign, quote=False)
    limit = 4096 - len("…".encode())
    for left in range(len(entity) + 1):  # what still fits of the entity
        words = "盘" + "x" * (limit - left - 3)
        body = words + sign * 9 + "end"
        root = ElementTree.fromstring(render("user: " + body, body))
        whole = left == len(entity)
        assert root.findtext("input") == words + sign * whole + "…"
        assert root.findtext("transcript_delta") == "user: " + body
    # At the limit nothing is left out, and one byte more shortens it.
    body = sign + "x" * (4096 - len(entity))
    assert f"<input>{entity}{body[1:]}</input>" in render("", body)
    assert f"<input>{entity}{body[1:-3]}…</input>" in render("", body + "x")
