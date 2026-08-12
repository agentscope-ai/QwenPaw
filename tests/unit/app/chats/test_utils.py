# -*- coding: utf-8 -*-
# pylint: disable=protected-access
from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from agentscope.message import Msg

from qwenpaw.app.chats.utils import (
    _abspath_from_url,
    _is_local_file_url,
    _normalize_msg_timestamp,
    _resolve_content_url,
    agentscope_msg_to_message,
    build_env_context,
    clean_display_text,
    strip_injected_skill_block,
)
from qwenpaw.app.chats.title_generator import _clean_title
from qwenpaw.constant import (
    QWENPAW_MESSAGE_TAG_KEY,
    SCROLL_MEMORY_MESSAGE_TAG,
    SYNTHETIC_USER_MESSAGE_TAGS,
)


# ---------------------------------------------------------------------------
# _is_local_file_url
# ---------------------------------------------------------------------------


def test_is_local_file_url_file_scheme():
    assert _is_local_file_url("file:///tmp/x.txt") is True


def test_is_local_file_url_unix_path():
    assert _is_local_file_url("/home/user/doc.pdf") is True


def test_is_local_file_url_windows_path():
    assert _is_local_file_url("C:\\Users\\doc.pdf") is True


def test_is_local_file_url_rejects_http():
    assert _is_local_file_url("https://example.com/f") is False


def test_is_local_file_url_rejects_data_uri():
    assert _is_local_file_url("data:image/png;base64,abc") is False


def test_is_local_file_url_rejects_empty():
    assert _is_local_file_url("") is False


# ---------------------------------------------------------------------------
# _abspath_from_url
# ---------------------------------------------------------------------------


def test_abspath_from_file_url():
    assert _abspath_from_url("file:///tmp/x.txt") == "/tmp/x.txt"


def test_abspath_from_bare_path():
    assert _abspath_from_url("/tmp/x.txt") == "/tmp/x.txt"


def test_abspath_decodes_percent():
    assert (
        _abspath_from_url("file:///path/my%20file.txt") == "/path/my file.txt"
    )


def test_abspath_removes_windows_drive_uri_prefix():
    assert (
        _abspath_from_url("file:///D:/tmp/screen.png") == "D:/tmp/screen.png"
    )


# ---------------------------------------------------------------------------
# _resolve_content_url
# ---------------------------------------------------------------------------


def test_resolve_local_returns_abspath():
    assert _resolve_content_url("file:///tmp/x.txt") == "/tmp/x.txt"


def test_resolve_remote_passthrough():
    assert (
        _resolve_content_url("https://example.com/f")
        == "https://example.com/f"
    )


# ---------------------------------------------------------------------------
# strip_injected_skill_block
# ---------------------------------------------------------------------------


def test_strip_skill_block_removes_user_skill():
    text = "/hello<skill name='greeter'>expanded content</skill>"
    result = strip_injected_skill_block(text, "user")
    assert "<skill" not in result
    assert "/hello" in result


def test_strip_skill_block_skips_non_user_role():
    text = "some text<skill name='x'>content</skill>"
    assert strip_injected_skill_block(text, "assistant") == text


def test_strip_skill_block_skips_when_no_skill_tag():
    assert strip_injected_skill_block("plain text", "user") == "plain text"


# ---------------------------------------------------------------------------
# clean_display_text — headline hidden in the HTTP history path too
# ---------------------------------------------------------------------------


def test_clean_display_text_strips_headline_comment():
    text = "done\n<!-- ⟦ milestone here ⟧ -->"
    assert clean_display_text(text, "assistant") == "done"


def test_clean_display_text_strips_lookalike_brackets():
    # Qwen substitutes U+301A/U+301B for the intended U+27E6/U+27E7.
    assert clean_display_text("ok\n〚 lookalike 〛", "assistant") == "ok"


def test_clean_display_text_keeps_plain_text():
    assert clean_display_text("hello world", "user") == "hello world"


def test_clean_display_text_strips_both_skill_and_headline():
    text = "/run<skill name='x'>body</skill>\n<!-- ⟦ h ⟧ -->"
    out = clean_display_text(text, "user")
    assert "<skill" not in out and "⟦" not in out and "/run" in out


def test_msg_to_message_hides_headline_in_history_path():
    """Regression: the GET /chats/{id} path now strips the ⟦…⟧ headline, so it
    no longer reappears after navigating away from the chat and back."""
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[{"type": "text", "text": "all set\n<!-- ⟦ shipped ⟧ -->"}],
    )
    [message] = agentscope_msg_to_message(msg)
    rendered = "".join(c.text for c in message.content)
    assert "⟦" not in rendered and "shipped" not in rendered
    assert "all set" in rendered


def test_msg_to_message_omits_runtime_hints_from_history():
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            {
                "type": "hint",
                "hint": (
                    "<system-reminder>private runtime state"
                    "</system-reminder>"
                ),
                "source": '{"label": "System"}',
            },
            {"type": "text", "text": "visible answer"},
        ],
    )

    [message] = agentscope_msg_to_message(msg)
    rendered = "".join(c.text for c in message.content)
    assert rendered == "visible answer"
    assert "system-reminder" not in rendered


def test_msg_to_message_omits_tagged_scroll_memory_placeholder():
    placeholder = Msg(
        name="memory",
        role="user",
        content=[
            {
                "type": "text",
                "text": "<system-info>private model context</system-info>",
            },
        ],
        metadata={
            QWENPAW_MESSAGE_TAG_KEY: SCROLL_MEMORY_MESSAGE_TAG,
        },
    )

    assert not agentscope_msg_to_message(placeholder)


def test_msg_to_message_omits_legacy_scroll_memory_placeholder():
    placeholder = Msg(
        name="memory",
        role="user",
        content=[
            {
                "type": "text",
                "text": (
                    "<system-info>\n"
                    "[context compressed] archived map\n"
                    "</system-info>"
                ),
            },
        ],
    )

    assert not agentscope_msg_to_message(placeholder)


def test_msg_to_message_preserves_user_discussion_of_compressed_context():
    user_msg = Msg(
        name="user",
        role="user",
        content=[
            {
                "type": "text",
                "text": (
                    "Why does <system-info> contain " "[context compressed]?"
                ),
            },
        ],
    )

    [message] = agentscope_msg_to_message(user_msg)
    rendered = "".join(c.text for c in message.content)
    assert "[context compressed]" in rendered


def test_msg_to_message_preserves_ordinary_memory_named_message():
    user_msg = Msg(
        name="memory",
        role="user",
        content=[{"type": "text", "text": "remember this preference"}],
    )

    [message] = agentscope_msg_to_message(user_msg)
    rendered = "".join(c.text for c in message.content)
    assert rendered == "remember this preference"


def test_msg_to_message_omits_synthetic_user_stubs():
    """Runtime-injected user-role stubs (auto-continue, loop continuation,
    rubric evaluation) are model-only context. Rendering them as user cards
    made the original instruction appear rewritten after a session switch."""
    for tag in SYNTHETIC_USER_MESSAGE_TAGS:
        stub = Msg(
            name="user",
            role="user",
            content=[
                {"type": "text", "text": "Continue working on the task."},
            ],
            metadata={QWENPAW_MESSAGE_TAG_KEY: tag},
        )
        assert not agentscope_msg_to_message(stub), tag


def test_msg_to_message_omits_visual_compression_placeholders():
    """Visual-compression collapse rewrites history into user-role
    ``visual_history`` messages. They are model-only
    reconstructions, never the user's transcript."""
    collapsed = Msg(
        name="visual_history",
        role="user",
        content=[
            {"type": "text", "text": "[pages 1-3 of prior history]"},
        ],
    )
    assert not agentscope_msg_to_message(collapsed)


def test_msg_to_message_keeps_user_message_with_unknown_tag():
    user_msg = Msg(
        name="user",
        role="user",
        content=[{"type": "text", "text": "real question"}],
        metadata={QWENPAW_MESSAGE_TAG_KEY: "some_future_tag"},
    )

    [message] = agentscope_msg_to_message(user_msg)
    rendered = "".join(c.text for c in message.content)
    assert rendered == "real question"


def test_msg_to_message_keeps_assistant_message_with_synthetic_tag():
    """The synthetic-tag filter is scoped to user-role stubs only."""
    tag = next(iter(SYNTHETIC_USER_MESSAGE_TAGS))
    assistant_msg = Msg(
        name="assistant",
        role="assistant",
        content=[{"type": "text", "text": "still working"}],
        metadata={QWENPAW_MESSAGE_TAG_KEY: tag},
    )

    [message] = agentscope_msg_to_message(assistant_msg)
    rendered = "".join(c.text for c in message.content)
    assert rendered == "still working"


def test_history_batch_hides_scroll_internals_but_keeps_transcript():
    """A reloaded compacted session exposes only real conversation turns."""
    messages = [
        Msg(
            name="memory",
            role="user",
            content=[
                {
                    "type": "text",
                    "text": (
                        "<system-info>\n"
                        "[context compressed] private continuation state\n"
                        "</system-info>"
                    ),
                },
            ],
            metadata={
                QWENPAW_MESSAGE_TAG_KEY: SCROLL_MEMORY_MESSAGE_TAG,
            },
        ),
        Msg(
            name="user",
            role="user",
            content=[{"type": "text", "text": "keep this request visible"}],
        ),
        Msg(
            name="assistant",
            role="assistant",
            content=[
                {
                    "type": "text",
                    "text": (
                        "keep this answer visible\n"
                        "⟦ private retrieval headline ⟧"
                    ),
                },
            ],
        ),
    ]

    rendered_messages = agentscope_msg_to_message(messages)
    rendered_text = "\n".join(
        content.text
        for message in rendered_messages
        for content in message.content
    )

    assert len(rendered_messages) == 2
    assert "keep this request visible" in rendered_text
    assert "keep this answer visible" in rendered_text
    assert "system-info" not in rendered_text
    assert "private continuation state" not in rendered_text
    assert "private retrieval headline" not in rendered_text


# ---------------------------------------------------------------------------
# message timestamp normalization
# ---------------------------------------------------------------------------


def test_normalize_msg_timestamp_naive_process_utc_to_shanghai():
    """Docker/UTC process: naive wall clock is UTC (#6301)."""
    shanghai = ZoneInfo("Asia/Shanghai")
    with patch(
        "qwenpaw.app.chats.utils._process_local_tz",
        return_value=ZoneInfo("UTC"),
    ):
        assert (
            _normalize_msg_timestamp("2026-08-10 12:52:57.000000", shanghai)
            == "2026-08-10T20:52:57+08:00"
        )


def test_normalize_msg_timestamp_naive_process_shanghai_no_drift():
    """Desktop Asia/Shanghai: naive wall clock stays on the same face."""
    shanghai = ZoneInfo("Asia/Shanghai")
    with patch(
        "qwenpaw.app.chats.utils._process_local_tz",
        return_value=shanghai,
    ):
        assert (
            _normalize_msg_timestamp("2026-08-10 12:52:57.000000", shanghai)
            == "2026-08-10T12:52:57+08:00"
        )


def test_normalize_msg_timestamp_aware_keeps_instant():
    shanghai = ZoneInfo("Asia/Shanghai")
    assert (
        _normalize_msg_timestamp("2026-08-10T04:52:57+00:00", shanghai)
        == "2026-08-10T12:52:57+08:00"
    )


def test_normalize_msg_timestamp_invalid_passthrough():
    shanghai = ZoneInfo("Asia/Shanghai")
    assert _normalize_msg_timestamp("not-a-date", shanghai) == "not-a-date"


def test_agentscope_msg_to_message_timestamp_uses_process_local_tz():
    """End-to-end through agentscope_msg_to_message (Shanghai process)."""
    msg = Msg(
        name="user",
        role="user",
        content=[{"type": "text", "text": "hi"}],
        created_at="2026-08-10T12:52:57.000000",
    )
    shanghai = ZoneInfo("Asia/Shanghai")
    with (
        patch(
            "qwenpaw.app.chats.utils.load_config",
            return_value=SimpleNamespace(user_timezone="Asia/Shanghai"),
        ),
        patch(
            "qwenpaw.app.chats.utils._process_local_tz",
            return_value=shanghai,
        ),
    ):
        [message] = agentscope_msg_to_message(msg)

    assert message.metadata["timestamp"] == "2026-08-10T12:52:57+08:00"
    # Wall-clock must not drift into the future relative to the source.
    converted = datetime.fromisoformat(message.metadata["timestamp"])
    assert converted.hour == 12
    assert converted.tzinfo is not None


def _simulate_host_in(monkeypatch, chats_utils, zone_name):
    """Make the consistency check see a host running in *zone_name*."""
    zone = ZoneInfo(zone_name)
    offset = zone.utcoffset(datetime.now()) or timedelta(0)
    monkeypatch.setattr(
        chats_utils,
        "detect_system_timezone",
        lambda: zone_name,
    )
    monkeypatch.setattr(
        chats_utils,
        "_fixed_local_tz",
        lambda: timezone(offset),
    )
    chats_utils._process_local_tz.cache_clear()


def test_process_local_tz_carries_dst_rule(monkeypatch):
    """Regression #8046: the process zone must answer for the timestamp's
    own date, not freeze the offset in effect right now."""
    import qwenpaw.app.chats.utils as chats_utils

    _simulate_host_in(monkeypatch, chats_utils, "America/New_York")
    try:
        tz = chats_utils._process_local_tz()
        assert tz.utcoffset(datetime(2026, 7, 15, 12)) != tz.utcoffset(
            datetime(2026, 1, 15, 12),
        )
    finally:
        chats_utils._process_local_tz.cache_clear()


def test_process_local_tz_falls_back_when_zone_unresolvable(monkeypatch):
    """An unresolvable IANA name must not raise — fall back to a tzinfo.

    ``detect_system_timezone()`` never actually returns such a name
    (``normalize_tz`` validates every candidate and bottoms out at
    ``"UTC"``), so this pins the defensive branch only.
    """
    import qwenpaw.app.chats.utils as chats_utils

    chats_utils._process_local_tz.cache_clear()
    monkeypatch.setattr(
        chats_utils,
        "detect_system_timezone",
        lambda: "Mars/Phobos",
    )
    try:
        assert chats_utils._process_local_tz() is not None
    finally:
        chats_utils._process_local_tz.cache_clear()


def test_process_local_tz_rejects_zone_that_contradicts_the_clock(monkeypatch):
    """Regression #8046 (Windows fallback): a zone that disagrees with the
    process's own offset must be rejected, not trusted.

    ``detect_system_timezone()`` cannot report failure — an unmapped
    Windows registry name silently yields ``"UTC"`` — so trusting it
    stamps naive timestamps with the wrong offset (here +00:00 instead of
    +08:00).  The check must keep the previous fixed offset instead.
    """
    import qwenpaw.app.chats.utils as chats_utils

    # Windows host whose registry name is unmapped: the process clock is
    # +08:00 while detect_system_timezone() silently says "UTC".
    _simulate_host_in(monkeypatch, chats_utils, "Asia/Shanghai")
    monkeypatch.setattr(chats_utils, "detect_system_timezone", lambda: "UTC")
    try:
        tz = chats_utils._process_local_tz()
        # The bogus "UTC" zone does not explain the process offset, so the
        # previous fixed offset is kept instead of stamping +00:00.
        assert tz.utcoffset(datetime(2026, 1, 15, 9)) == timedelta(hours=8)
        assert tz.utcoffset(datetime(2026, 7, 15, 9)) == timedelta(hours=8)
    finally:
        chats_utils._process_local_tz.cache_clear()


def test_process_local_tz_accepts_zone_that_matches_the_clock(monkeypatch):
    """A zone that does explain the current offset is kept (DST rules)."""
    import qwenpaw.app.chats.utils as chats_utils

    _simulate_host_in(monkeypatch, chats_utils, "Asia/Shanghai")
    try:
        tz = chats_utils._process_local_tz()
        assert tz.key == "Asia/Shanghai"
    finally:
        chats_utils._process_local_tz.cache_clear()


def test_normalize_msg_timestamp_other_dst_half_year():
    """Regression #8046: a naive timestamp from the other DST half-year
    keeps its instant — 09:00 EST (-05:00) == 22:00 +08:00."""
    shanghai = ZoneInfo("Asia/Shanghai")
    with patch(
        "qwenpaw.app.chats.utils._process_local_tz",
        return_value=ZoneInfo("America/New_York"),
    ):
        assert (
            _normalize_msg_timestamp("2026-01-15T09:00:00", shanghai)
            == "2026-01-15T22:00:00+08:00"
        )


def test_normalize_msg_timestamp_keeps_offset_when_zone_contradicts_clock(
    monkeypatch,
):
    """The Windows fallback must not shift a naive timestamp by the whole
    UTC offset: with the process at +08:00 and ``detect_system_timezone()``
    wrongly returning ``"UTC"``, 09:00 local stays 09:00 +08:00."""
    import qwenpaw.app.chats.utils as chats_utils

    # Same unmapped-Windows-name scenario, driven through the real
    # normalization path.
    _simulate_host_in(monkeypatch, chats_utils, "Asia/Shanghai")
    monkeypatch.setattr(chats_utils, "detect_system_timezone", lambda: "UTC")
    try:
        assert (
            _normalize_msg_timestamp(
                "2026-01-15T09:00:00",
                ZoneInfo("Asia/Shanghai"),
            )
            == "2026-01-15T09:00:00+08:00"
        )
    finally:
        chats_utils._process_local_tz.cache_clear()


@pytest.mark.skipif(sys.platform == "win32", reason="tzset() is POSIX-only")
def test_process_local_tz_dst_rule_via_tz_env(monkeypatch):
    """Mirror the issue repro: with ``TZ=America/New_York`` the process
    zone reports EST in January and EDT in July."""
    import qwenpaw.app.chats.utils as chats_utils

    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    chats_utils._process_local_tz.cache_clear()
    try:
        tz = chats_utils._process_local_tz()
        assert tz.utcoffset(datetime(2026, 1, 15, 12)) == timedelta(hours=-5)
        assert tz.utcoffset(datetime(2026, 7, 15, 12)) == timedelta(hours=-4)
    finally:
        chats_utils._process_local_tz.cache_clear()
        monkeypatch.delenv("TZ", raising=False)
        time.tzset()


# ---------------------------------------------------------------------------
# _clean_title
# ---------------------------------------------------------------------------


def test_agentscope_msg_to_message_exposes_finished_at():
    """Issue #6826: the API must expose the real reply-end time so the
    frontend can display it instead of the created_at alias."""
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[{"type": "text", "text": "done"}],
        created_at="2026-08-10T12:52:57.000000",
        finished_at="2026-08-10T12:54:03.000000",
    )
    shanghai = ZoneInfo("Asia/Shanghai")
    with (
        patch(
            "qwenpaw.app.chats.utils.load_config",
            return_value=SimpleNamespace(user_timezone="Asia/Shanghai"),
        ),
        patch(
            "qwenpaw.app.chats.utils._process_local_tz",
            return_value=shanghai,
        ),
    ):
        [message] = agentscope_msg_to_message(msg)

    assert message.metadata["finished_at"] == "2026-08-10T12:54:03+08:00"
    # timestamp (created_at alias) keeps its existing behaviour.
    assert message.metadata["timestamp"] == "2026-08-10T12:52:57+08:00"


def test_agentscope_msg_to_message_finished_at_none_when_absent():
    """Legacy sessions without the stamp fall back to timestamp."""
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[{"type": "text", "text": "legacy"}],
        created_at="2026-08-10T12:52:57.000000",
    )
    shanghai = ZoneInfo("Asia/Shanghai")
    with (
        patch(
            "qwenpaw.app.chats.utils.load_config",
            return_value=SimpleNamespace(user_timezone="Asia/Shanghai"),
        ),
        patch(
            "qwenpaw.app.chats.utils._process_local_tz",
            return_value=shanghai,
        ),
    ):
        [message] = agentscope_msg_to_message(msg)

    assert message.metadata["finished_at"] is None


def test_clean_title_strips_quotes_and_punctuation():
    assert _clean_title('"Hello World,"') == "Hello World"


def test_clean_title_takes_first_line():
    assert _clean_title("Line one\nLine two") == "Line one"


def test_clean_title_empty_returns_empty():
    assert _clean_title("") == ""
    assert _clean_title("   ") == ""


def test_clean_title_keeps_long_title():
    long_title = "x" * 200
    result = _clean_title(long_title)
    assert result == long_title


def test_history_keeps_user_literal_headlines():
    text = "⟦A ∧ B⟧\n<!-- ⟦ quoted ⟧ -->\n〚unfinished"
    [message] = agentscope_msg_to_message(
        Msg(
            name="user",
            role="user",
            content=[{"type": "text", "text": text}],
        ),
    )
    assert message.content[0].text == text


# ---------------------------------------------------------------------------
# build_env_context() prefix cache stability
# ---------------------------------------------------------------------------


class TestBuildEnvContextOrdering:
    """build_env_context() must emit reusable fields before dynamic ones.

    Tool schemas and env_context are the largest prefix segments in the LLM
    request. Stable content (About, GitHub, Docs) and values that stay the
    same across turns (OS, shell, directories, agent identity) must appear
    before per-session request fields (channel, user, session_id) and the
    current date, so KV cache misses stay confined to the trailing tokens.
    """

    def _line_index(self, ctx: str, needle: str) -> int:
        for i, line in enumerate(ctx.split("\n")):
            if needle in line:
                return i
        raise AssertionError(f"{needle!r} not found in:\n{ctx}")

    def test_stable_fields_precede_request_fields(self):
        """Identity and environment lines appear before per-session lines."""
        ctx = build_env_context(
            session_id="test-session-123",
            user_id="user-42",
            user_name="Alice",
            channel="console",
            working_dir="/home/alice/project",
        )
        stable = ["About:", "GitHub:", "Docs:", "OS:"]
        dynamic = ["Channel:", "User Name:", "User ID:", "Session ID:"]
        assert max(self._line_index(ctx, f) for f in stable) < min(
            self._line_index(ctx, f) for f in dynamic
        )

    def test_dynamic_fields_preserved(self):
        """All provided per-session fields appear in the output."""
        ctx = build_env_context(
            session_id="abc-123",
            user_id="uid-99",
            user_name="Alice",
            channel="console",
            working_dir="/home/alice/project",
        )
        assert "Session ID: abc-123" in ctx
        assert "User ID: uid-99" in ctx
        assert "User Name: Alice" in ctx
        assert "Channel: console" in ctx
        assert "Working directory: /home/alice/project" in ctx

    def test_current_date_is_last(self):
        """The date changes over time, so it must sit at the very end."""
        ctx = build_env_context(
            session_id="test-session",
            working_dir="/tmp",
        )
        inner = ctx.split("\n")[1:-1]  # strip the ==== boundary lines
        assert inner[-1].startswith("- Current date:")

    def test_agent_identity_precedes_session_fields(self):
        """Agent identity is stable per agent and precedes session values."""
        ctx = build_env_context(agent_id="agent-1", session_id="s-1")
        assert self._line_index(ctx, "Agent Identity:") < self._line_index(
            ctx,
            "Session ID:",
        )
