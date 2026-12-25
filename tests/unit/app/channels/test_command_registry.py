# -*- coding: utf-8 -*-
"""Unit tests for qwenpaw.app.channels.command_registry."""

from __future__ import annotations

# pylint: disable=protected-access,redefined-outer-name,unused-argument,use-implicit-booleaness-not-comparison,unused-import  # noqa: E501

import pytest

from qwenpaw.app.channels.command_registry import (
    CommandRegistry,
    session_command_request,
)
from qwenpaw.app.channels.session_feedback import admission_feedback
from qwenpaw.channel_protocol.models import InboundEvent
from qwenpaw.channel_protocol.normalization import normalize_inbound_event
from qwenpaw.runtime.session_commands import (
    parse_session_command,
    queue_control,
    session_command,
)
from qwenpaw.runtime.session_input import InputReceipt, SessionInput
from qwenpaw.schemas import AgentRequest, FileContent, Message, TextContent


@pytest.mark.parametrize(
    ("text", "rich", "expected"),
    [
        ("hello", False, None),
        ("/stopwatch", False, None),
        (" /STOP ", False, {"action": "stop"}),
        ("/stop all", False, {"action": "stop_all"}),
        ("/cancel all", False, {"action": "cancel_all"}),
        ("/queue", False, {"action": "list"}),
        ("/queue", True, {"action": "follow_up", "text": ""}),
        ("/queue  a\n  b ", False, {"action": "follow_up", "text": "a\n  b"}),
        ("/steer", True, {"action": "steer", "text": ""}),
        ("/sendnow now", False, {"action": "interrupt", "text": "now"}),
        ("/cancel #a1", False, {"action": "cancel", "label": "A1"}),
        ("/sendnow #007", False, {"action": "promote", "label": "7"}),
        ("/sendnow 2026", False, {"action": "interrupt", "text": "2026"}),
        ("/stop session=im", False, {"action": "invalid"}),
        ("/steer", False, {"action": "invalid"}),
        ("/sendnow #1 extra", False, {"action": "invalid"}),
        ("/stop all", True, {"action": "invalid"}),
        ("/cancel #1", True, {"action": "invalid"}),
    ],
)
def test_parse_session_command(text, rich, expected):
    assert parse_session_command(text, rich) == expected


def test_queue_labels_are_unambiguous_across_generations():
    envelope = SessionInput.from_request("chat", AgentRequest(channel="im"))
    receipt = InputReceipt.for_input(envelope)
    receipt.disposition = "followup_queued"
    receipt.status = "pending"
    for number, label in (
        (1, "#1"),
        (999, "#999"),
        (1000, "#A1"),
        (1098, "#A99"),
        (1099, "#B1"),
        (3573, "#Z99"),
        (3574, "#AA1"),
    ):
        receipt.queue_number = number
        text = admission_feedback(envelope, receipt, "en")
        assert f"/sendnow {label} " in text and f"/cancel {label} " in text
        assert queue_control(("sendnow", label)) == ("promote", number)
        assert queue_control(("cancel", label.lower())) == ("cancel", number)

    for label in (
        "#1000",
        "#A0",
        "#A01",
        "#A100",
        "#A",
        "#A１",
        "#1A1",
        "#A1 now",
        "#" + "A" * 18 + "1",
    ):
        for command in ("cancel", "sendnow"):
            assert queue_control((command, label)) == ("invalid", None)
    assert queue_control(("sendnow", "A1")) is None
    assert queue_control(("sendnow", "1000")) is None


@pytest.mark.parametrize(
    ("language", "view"),
    [
        ("zh-CN", "查看队列"),
        ("en", "View queue"),
        ("ja", "一覧"),
        ("ru", "Показать очередь"),
        ("pt_BR", "Ver fila"),
        ("id", "Lihat antrean"),
        ("vi", "Xem hàng đợi"),
        ("unknown", "View queue"),
    ],
)
def test_queue_confirmation_uses_agent_language_and_private_preview(
    language,
    view,
):
    request = AgentRequest(
        channel="dingtalk",
        input=[
            Message(
                content=[
                    TextContent(text="Build\n" + "x" * 40 + "private tail"),
                    FileContent(file_url="file:///report.csv"),
                ],
            ),
        ],
        channel_meta={"is_group": False},
    )
    private = SessionInput.from_request("chat", request)
    receipt = InputReceipt(
        input_id=private.input_id,
        session_id=private.session_id,
        disposition="followup_queued",
        queue_number=17,
    )
    text = admission_feedback(private, receipt, language)
    assert text
    assert "Build " in text and "…" in text and "private tail" not in text
    assert "× 1" in text and "report.csv" not in text
    _, commands = text.split("\n\n")
    assert "\n" not in commands
    listing, send, cancel, stop, stop_all = commands.split(" | ")
    assert listing == f"/queue {view}"
    assert send.startswith("/sendnow #17 ") and cancel.startswith(
        "/cancel #17 ",
    )
    assert stop.startswith("/stop ") and not stop.startswith("/stop all ")
    assert stop_all.startswith("/stop all ")

    request.channel_meta = {}
    unknown = SessionInput.from_request("chat", request)
    assert "Build" not in admission_feedback(unknown, receipt, language)
    receipt.disposition = "steer_accepted"
    assert admission_feedback(unknown, receipt, language) is None
    unknown.intent = "steer"
    ack = admission_feedback(unknown, receipt, language)
    assert ack and "Build" not in ack and "/queue" not in ack


@pytest.mark.parametrize("kind", ["dm", "group", "unknown"])
def test_driver_queue_preview_requires_explicit_dm(kind):
    event = InboundEvent(
        event_id="event",
        channel_key="sample",
        instance_id="instance",
        generation=1,
        conversation={"id": "room", "type": kind},
        sender_id="alice",
        acl_sender_id="alice",
        sender_name="Alice",
        content_parts=({"type": "text", "text": "secret"},),
        event_kind="message",
        metadata={
            "session_id": "room",
            "user_id": "alice",
            "debounce_key": "alice",
            "is_group": False,
        },
    )
    payload = normalize_inbound_event(event)
    request = AgentRequest(
        channel=event.channel_key,
        input=[Message(content=payload["content_parts"])],
        channel_meta=payload["meta"],
    )
    envelope = SessionInput.from_request("chat", request)
    receipt = InputReceipt(
        input_id=envelope.input_id,
        session_id=envelope.session_id,
        disposition="followup_queued",
        queue_number=1,
    )
    text = admission_feedback(envelope, receipt, "en")
    assert text and ("secret" in text) == (kind == "dm")


@pytest.fixture
def registry() -> CommandRegistry:
    return CommandRegistry()


@pytest.mark.parametrize(
    ("text", "error", "expected_text"),
    [
        ("/steer", None, []),
        ("/queue", None, []),
        ("/QUEUE\n  Keep\n  indentation  ", None, ["Keep\n  indentation  "]),
        ("/stop", "unexpected_stop_arguments", ["/stop"]),
    ],
)
def test_command_with_an_attachment_preserves_message_and_route(
    text,
    error,
    expected_text,
):
    attachment = FileContent(file_url="file:///report.csv")
    message = Message(
        id="original",
        content=[attachment, TextContent(text=text)],
    )
    request = AgentRequest(
        input=[message],
        acl_sender_id="author",
        channel_meta={"thread_id": "thread", "message_id": "event"},
    )
    parsed, target, reason = session_command_request(
        request,
        session_command(text),
    )
    assert target is None
    assert reason == error
    assert parsed.input[0].id == "original"
    assert parsed.input[0].content == [
        attachment,
        *(TextContent(text=value) for value in expected_text),
    ]
    assert parsed.acl_sender_id == "author"
    assert parsed.channel_meta == request.channel_meta
    assert request.input[0].content[-1].text == text


@pytest.mark.parametrize("body", ["session=", "session=a b", "other=a"])
def test_stop_rejects_invalid_target(body):
    text = f"/stop {body}"
    request = AgentRequest(input=[Message(content=[TextContent(text=text)])])
    assert session_command_request(request, session_command(text)) == (
        request,
        None,
        "unexpected_stop_arguments",
    )


def test_plugin_cannot_claim_session_command_as_an_alias():
    from qwenpaw.runtime.slash_command_registry import (
        CommandSpec,
        SlashCommandRegistry,
    )

    spec = CommandSpec(
        name="plugin",
        aliases=("STEER",),
        handler=None,
        owner_plugin_id="example",
    )
    with pytest.raises(ValueError, match="built-in session command"):
        SlashCommandRegistry().register(spec)


# ---------------------------------------------------------------------------
# Initialization & defaults
# ---------------------------------------------------------------------------


class TestCommandRegistryDefaults:
    def test_default_priority_levels(self, registry: CommandRegistry):
        assert registry.get_priority_name(0) == "critical"
        assert registry.get_priority_name(10) == "high"
        assert registry.get_priority_name(20) == "normal"
        assert registry.get_priority_name(30) == "low"

    def test_priority_name_for_custom_level(self, registry: CommandRegistry):
        assert registry.get_priority_name(5) == "custom-5"

    def test_get_all_priority_names_sorted(self, registry: CommandRegistry):
        names = registry.get_all_priority_names()
        assert names == ["critical", "high", "normal", "low"]

    def test_stop_registered_critical(self, registry: CommandRegistry):
        assert registry.get_priority_level("/stop") == 0

    def test_daemon_commands_registered_high(self, registry: CommandRegistry):
        for cmd in (
            "/daemon status",
            "/daemon restart",
            "/daemon reload-config",
            "/daemon version",
            "/daemon logs",
            "/daemon approve",
        ):
            assert registry.get_priority_level(cmd) == 10

    def test_daemon_short_aliases_registered_high(
        self,
        registry: CommandRegistry,
    ):
        for cmd in (
            "/status",
            "/restart",
            "/reload-config",
            "/reload_config",
            "/version",
            "/logs",
            "/approve",
            "/deny",
        ):
            assert registry.get_priority_level(cmd) == 10, cmd


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


class TestRegisterCommand:
    def test_register_with_priority_name(self, registry: CommandRegistry):
        registry.register_command("/foo", priority="critical")
        assert registry.get_priority_level("/foo") == 0

    def test_register_with_priority_level(self, registry: CommandRegistry):
        registry.register_command("/bar", priority_level=5)
        assert registry.get_priority_level("/bar") == 5

    def test_register_unknown_priority_name_raises(
        self,
        registry: CommandRegistry,
    ):
        with pytest.raises(ValueError):
            registry.register_command("/foo", priority="nonexistent")

    def test_register_no_priority_raises(self, registry: CommandRegistry):
        with pytest.raises(ValueError):
            registry.register_command("/foo")

    def test_priority_level_overrides_priority_name(
        self,
        registry: CommandRegistry,
    ):
        registry.register_command("/foo", priority="high", priority_level=15)
        assert registry.get_priority_level("/foo") == 15

    def test_register_is_case_insensitive(self, registry: CommandRegistry):
        registry.register_command("/FooBar", priority_level=5)
        assert registry.get_priority_level("/FOOBAR") == 5
        assert registry.get_priority_level("/foobar") == 5

    def test_register_overwrites_previous(self, registry: CommandRegistry):
        registry.register_command("/foo", priority_level=5)
        registry.register_command("/foo", priority_level=10)
        assert registry.get_priority_level("/foo") == 10


# ---------------------------------------------------------------------------
# Lookup conflict resolution
# ---------------------------------------------------------------------------


class TestLookupAndConflictResolution:
    def test_unknown_command_returns_default(self, registry: CommandRegistry):
        assert registry.get_priority_level("/unknown-command") == 20

    def test_non_slash_command_returns_default(
        self,
        registry: CommandRegistry,
    ):
        assert registry.get_priority_level("hello world") == 20

    def test_empty_query_returns_default(self, registry: CommandRegistry):
        assert registry.get_priority_level("") == 20

    def test_none_query_returns_default(self, registry: CommandRegistry):
        assert registry.get_priority_level(None) == 20  # noqa

    def test_non_string_query_returns_default(
        self,
        registry: CommandRegistry,
    ):
        assert registry.get_priority_level(123) == 20  # type: ignore[arg-type]

    def test_longest_prefix_wins(self, registry: CommandRegistry):
        # /daemon is not registered, but /daemon status is.
        # Register a shorter overlapping prefix.
        registry.register_command("/daemon", priority_level=20)
        # Longer prefix should still win
        assert registry.get_priority_level("/daemon status") == 10
        # Shorter prefix for plain /daemon
        assert registry.get_priority_level("/daemon") == 20

    def test_stop_with_args_remains_critical(
        self,
        registry: CommandRegistry,
    ):
        assert registry.get_priority_level("/stop now please") == 0
        assert registry.get_priority_level("/stop all") == 0
        assert registry.get_priority_level("/STOP\r\nall") == 0
        assert registry.get_priority_level("/queue") == 10

    def test_prefix_word_boundary_no_false_match(
        self,
        registry: CommandRegistry,
    ):
        # /stopx is NOT /stop — should fall back to default
        assert registry.get_priority_level("/stopx") == 20

    def test_case_insensitive_lookup(self, registry: CommandRegistry):
        assert registry.get_priority_level("/STOP") == 0
        assert registry.get_priority_level("/Daemon STATUS") == 10

    def test_whitespace_tolerant(self, registry: CommandRegistry):
        # Leading/trailing whitespace is stripped
        assert registry.get_priority_level("  /stop  ") == 0
        # Boundary whitespace (space between command and args) is matched
        assert registry.get_priority_level("/daemon status info") == 10


# ---------------------------------------------------------------------------
# is_control_command
# ---------------------------------------------------------------------------


class TestIsControlCommand:
    def test_known_control_command(self, registry: CommandRegistry):
        assert registry.is_control_command("/stop")

    def test_known_control_with_args(self, registry: CommandRegistry):
        assert registry.is_control_command("/daemon status now")

    def test_unknown_command_returns_false(self, registry: CommandRegistry):
        assert not registry.is_control_command("/unknown-xyz")

    def test_non_slash_returns_false(self, registry: CommandRegistry):
        assert not registry.is_control_command("hello")

    def test_empty_returns_false(self, registry: CommandRegistry):
        assert not registry.is_control_command("")
        assert not registry.is_control_command(None)  # type: ignore[arg-type]

    def test_no_word_boundary_false(self, registry: CommandRegistry):
        assert not registry.is_control_command("/stopx")

    def test_tab_delimiter_recognized(self, registry: CommandRegistry):
        assert registry.is_control_command("/stop\tnow")


# ---------------------------------------------------------------------------
# Unregister
# ---------------------------------------------------------------------------


class TestUnregisterCommand:
    def test_unregister_known_command(self, registry: CommandRegistry):
        assert registry.unregister_command("/stop")
        assert registry.get_priority_level("/stop") == 20
        assert not registry.is_registered("/stop")

    def test_unregister_unknown_returns_false(
        self,
        registry: CommandRegistry,
    ):
        assert not registry.unregister_command("/never-registered")

    def test_unregister_case_insensitive(self, registry: CommandRegistry):
        registry.register_command("/Foo", priority_level=5)
        assert registry.unregister_command("/FOO")
        assert not registry.is_registered("/foo")

    def test_is_registered_case_insensitive(self, registry: CommandRegistry):
        registry.register_command("/Foo", priority_level=5)
        assert registry.is_registered("/foo")
        assert registry.is_registered("/FOO")


# ---------------------------------------------------------------------------
# get_registered_commands
# ---------------------------------------------------------------------------


class TestGetRegisteredCommands:
    def test_returns_copy(self, registry: CommandRegistry):
        cmds = registry.get_registered_commands()
        cmds["/injected"] = 99
        assert not registry.is_registered("/injected")

    def test_includes_registered(self, registry: CommandRegistry):
        registry.register_command("/foo", priority_level=7)
        cmds = registry.get_registered_commands()
        assert cmds["/foo"] == 7
        assert "/stop" in cmds
